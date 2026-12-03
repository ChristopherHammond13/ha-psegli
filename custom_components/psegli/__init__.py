"""PSEG Long Island integration for Home Assistant."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    DOMAIN,
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_COOKIE,
    CONF_MFA_METHOD,
    CONF_OFF_PEAK_RATE,
    CONF_ON_PEAK_RATE,
    DEFAULT_OFF_PEAK_RATE,
    DEFAULT_ON_PEAK_RATE,
    DAILY_SERVICE_CHARGE,
)
from .exceptions import InvalidAuth, PSEGConnectionError
from .psegli import PSEGLIClient
from .statistics import async_import_usage, date_windows, directional_points
from .auto_login import get_fresh_cookies, complete_mfa_login, check_addon_health, MFA_REQUIRED

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Set up the PSEG Long Island component."""
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up PSEG Long Island from a config entry."""
    hass.data.setdefault(DOMAIN, {})

    # Get credentials from config entry
    username = entry.data.get(CONF_USERNAME)
    password = entry.data.get(CONF_PASSWORD)
    cookie = entry.data.get(CONF_COOKIE, "")

    if not username or not password:
        _LOGGER.error("No username/password provided")
        return False

    # Validate a stored cookie before deciding whether a login is needed. PSEG
    # can return an HTTP-200 expired-session page, so PSEGLIClient also checks
    # for the Dashboard anti-forgery token. Clearing an invalid cookie routes
    # setup through the existing add-on login/MFA flow instead of aborting the
    # config entry before its refresh services are registered.
    if cookie:
        try:
            await PSEGLIClient(cookie).test_connection()
        except PSEGConnectionError as err:
            _LOGGER.warning(
                "Unable to validate stored PSEG cookie during setup; "
                "preserving it for a scheduled retry: %s",
                err,
            )
        except InvalidAuth as err:
            _LOGGER.warning("Stored PSEG cookie is invalid; requesting a fresh cookie: %s", err)
            cookie = ""

    # If no cookie available, try to get one from the addon
    mfa_pending = False
    if not cookie:
        _LOGGER.debug("No cookie available, attempting to get fresh cookies from addon...")
        try:
            mfa_method = entry.data.get(CONF_MFA_METHOD, "sms")
            cookies = await get_fresh_cookies(username, password, mfa_method=mfa_method)

            if cookies and cookies != MFA_REQUIRED:
                cookie_string = cookies
                cookie = cookie_string
                _LOGGER.debug("Successfully obtained fresh cookies from addon")
                hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, CONF_COOKIE: cookie_string},
                )
            elif cookies == MFA_REQUIRED:
                mfa_pending = True
                channel = "phone" if mfa_method == "sms" else "email"
                _LOGGER.warning("PSEG requires MFA - check %s for code, then call enter_mfa_code service", channel)
                await hass.async_create_task(
                    hass.services.async_call(
                        "persistent_notification",
                        "create",
                        {
                            "title": "PSEG Integration: MFA Required",
                            "message": f"PSEG sent a verification code to your {channel}. Check your {channel}, then go to Developer Tools > Services and call 'PSEG Long Island: Enter MFA Code' with the code.",
                            "notification_id": "psegli_mfa_required",
                        },
                    )
                )
            else:
                _LOGGER.warning("Addon failed to provide cookies during initial setup")
        except Exception as e:
            _LOGGER.error("Error attempting to get cookies from addon: %s", e)

    # Fail only if we have no cookie and MFA isn't pending
    if not cookie and not mfa_pending:
        _LOGGER.error("No cookie available and addon failed to provide one. Start the addon and try again, or configure a cookie manually.")
        await hass.async_create_task(
            hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": "PSEG Integration: Cookie Required",
                    "message": "No authentication cookie available. Ensure the PSEG addon is running, then try again. Or go to Settings > Integrations > PSEG Long Island > Configure to provide a cookie manually.",
                    "notification_id": "psegli_cookie_required",
                },
            )
        )
        return False

    client = PSEGLIClient(cookie or "")
    hass.data[DOMAIN][entry.entry_id] = client

    coordinator = PSEGCoordinator(hass, entry, client)
    entry.runtime_data = coordinator
    hass.data[DOMAIN]["coordinator"] = coordinator

    entry.async_on_unload(entry.add_update_listener(async_update_options))

    # Register manual service for backfilling
    async def async_update_statistics_manual(call: Any) -> None:
        """Serialize data fetches and committed cumulative imports."""
        if not hass.is_running:
            _LOGGER.info("Deferring PSEG statistics until Home Assistant is running")
            return
        call_data = getattr(call, "data", {}) if hasattr(call, "data") else (call if isinstance(call, dict) else {})
        raw_days = call_data.get("days_back", 0)
        exports_only = call_data.get("exports_only", False)
        if isinstance(raw_days, bool) or not isinstance(raw_days, int) or not 0 <= raw_days <= 365:
            raise ValueError("days_back must be an integer from 0 through 365")
        if not isinstance(exports_only, bool):
            raise ValueError("exports_only must be a boolean")

        off_peak_rate = float(call_data.get(CONF_OFF_PEAK_RATE, entry.data.get(CONF_OFF_PEAK_RATE, DEFAULT_OFF_PEAK_RATE)))
        on_peak_rate = float(call_data.get(CONF_ON_PEAK_RATE, entry.data.get(CONF_ON_PEAK_RATE, DEFAULT_ON_PEAK_RATE)))
        rates = {"off_peak": off_peak_rate, "on_peak": on_peak_rate, "daily_service_charge": DAILY_SERVICE_CHARGE}

        if raw_days == 0:
            if not hass.data[DOMAIN].get("initial_backfill_done"):
                effective_days = 120
            else:
                effective_days = 7
        else:
            effective_days = raw_days

        lock = hass.data[DOMAIN].setdefault("statistics_lock", asyncio.Lock())
        async with lock:
            current_client = hass.data[DOMAIN].get(entry.entry_id)
            if not current_client:
                _LOGGER.error("PSEG client not found for entry %s", entry.entry_id)
                return
            end = datetime.now()
            start = end - timedelta(days=effective_days)
            counts: dict[str, int] = {}
            for window_start, window_end in date_windows(start, end):
                historical_data = await current_client.get_usage_data(
                    start_date=window_start, end_date=window_end
                )
                chart = historical_data.get("chart_data", {})
                if not directional_points(chart, exports_only=exports_only):
                    _LOGGER.info("No matching PSEG data for %s through %s", window_start, window_end)
                    continue
                async with asyncio.timeout(120):
                    imported = await async_import_usage(hass, chart, exports_only=exports_only, rates=rates)
                for statistic_id, count in imported.items():
                    counts[statistic_id] = counts.get(statistic_id, 0) + count

                for series_data in chart.values():
                    latest_ts = series_data.get("latest_timestamp")
                    if latest_ts:
                        try:
                            dt = datetime.fromisoformat(latest_ts)
                            current_latest = hass.data[DOMAIN].get("latest_meter_read")
                            if not current_latest or dt > current_latest:
                                hass.data[DOMAIN]["latest_meter_read"] = dt
                        except Exception:
                            pass

            if counts:
                if not hass.data[DOMAIN].get("initial_backfill_done"):
                    hass.data[DOMAIN]["initial_backfill_done"] = True

                new_cookie = current_client.get_cookie_string()
                if new_cookie and new_cookie != entry.data.get(CONF_COOKIE):
                    _LOGGER.debug("Persisting rotated session cookie to config entry")
                    hass.config_entries.async_update_entry(
                        entry,
                        data={**entry.data, CONF_COOKIE: new_cookie},
                    )

                hass.bus.async_fire(f"{DOMAIN}_statistics_updated", counts)
            _LOGGER.info("PSEG statistics committed (days_back=%d, effective=%d): %s", raw_days, effective_days, counts)

    hass.services.async_register(
        DOMAIN,
        "update_statistics",
        async_update_statistics_manual
    )

    async def async_refresh_cookie(call: Any) -> None:
        """Manually refresh the PSEG authentication cookie."""
        nonlocal mfa_pending
        mfa_pending = False
        _LOGGER.debug("Cookie refresh service called")

        try:
            username = entry.data.get(CONF_USERNAME)
            password = entry.data.get(CONF_PASSWORD)

            if not username or not password:
                _LOGGER.error("No credentials available for cookie refresh")
                return

            _LOGGER.debug("Attempting to refresh cookie via addon...")

            if not await check_addon_health():
                _LOGGER.error("Addon not available or unhealthy, cannot refresh cookie")
                return

            mfa_method = entry.data.get(CONF_MFA_METHOD, "sms")
            cookies = await get_fresh_cookies(username, password, mfa_method=mfa_method)

            if cookies == MFA_REQUIRED:
                mfa_pending = True
                channel = "phone" if mfa_method == "sms" else "email"
                _LOGGER.warning("PSEG requires MFA - check %s for code, then call enter_mfa_code service", channel)
                await hass.async_create_task(
                    hass.services.async_call(
                        "persistent_notification",
                        "create",
                        {
                            "title": "PSEG Integration: MFA Required",
                            "message": f"PSEG sent a verification code to your {channel}. Check your {channel}, then go to Developer Tools > Services and call 'PSEG Long Island: Enter MFA Code' with the code.",
                            "notification_id": "psegli_mfa_required",
                        },
                    )
                )
            elif cookies:
                mfa_pending = False
                cookie_string = cookies
                current_client = hass.data[DOMAIN][entry.entry_id]
                current_client.update_cookie(cookie_string)

                if hasattr(entry, 'runtime_data') and entry.runtime_data:
                    coordinator = entry.runtime_data
                    if hasattr(coordinator, 'client'):
                        coordinator.client.update_cookie(cookie_string)

                hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, CONF_COOKIE: cookie_string},
                )

                await hass.services.async_call(
                    "persistent_notification",
                    "dismiss",
                    {"notification_id": "psegli_cookie_required"},
                )
                await hass.services.async_call(
                    "persistent_notification",
                    "dismiss",
                    {"notification_id": "psegli_auth_failed"},
                )

                _LOGGER.info("Cookie refreshed successfully via manual service call")
                await current_client.test_connection()
                _LOGGER.debug("Cookie validation successful after manual refresh")

                _LOGGER.debug("Triggering statistics update after manual cookie refresh...")
                try:
                    await async_update_statistics_manual(type('Call', (), {'data': {'days_back': 30}})())
                    _LOGGER.debug("Statistics update completed successfully after manual cookie refresh")
                except Exception as stats_err:
                    _LOGGER.error("Statistics update failed after manual cookie refresh: %s", stats_err)

            else:
                _LOGGER.error("Addon failed to provide fresh cookies during manual refresh")

        except Exception as e:
            _LOGGER.error("Failed to refresh cookie: %s", e)

    hass.services.async_register(
        DOMAIN,
        "refresh_cookie",
        async_refresh_cookie
    )

    async def async_enter_mfa_code(call: Any) -> None:
        """Complete MFA by entering the verification code from email or SMS."""
        nonlocal mfa_pending
        code = call.data.get("code", "").strip()
        if not code:
            _LOGGER.error("No MFA code provided")
            return
        if not await check_addon_health():
            _LOGGER.error("Addon not available or unhealthy, cannot complete MFA")
            return
        cookies = await complete_mfa_login(code)
        if cookies:
            mfa_pending = False
            hass.config_entries.async_update_entry(
                entry,
                data={**entry.data, CONF_COOKIE: cookies},
            )
            current_client = hass.data[DOMAIN][entry.entry_id]
            current_client.update_cookie(cookies)
            if hasattr(entry, "runtime_data") and entry.runtime_data:
                coord = entry.runtime_data
                if hasattr(coord, "client"):
                    coord.client.update_cookie(cookies)
            for notif_id in ("psegli_mfa_required", "psegli_mfa_failed", "psegli_cookie_required", "psegli_auth_failed"):
                await hass.services.async_call(
                    "persistent_notification",
                    "dismiss",
                    {"notification_id": notif_id},
                )
            _LOGGER.info("MFA completed successfully, cookie updated")
            try:
                await async_update_statistics_manual(type("Call", (), {"data": {"days_back": 30}})())
            except Exception as stats_err:
                _LOGGER.error("Statistics update failed after MFA: %s", stats_err)
        else:
            _LOGGER.error("MFA failed - code may be invalid or session expired")
            await hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "title": "PSEG Integration: MFA Failed",
                    "message": "MFA verification failed. The code may be invalid or expired. Try refresh_cookie again, then enter the new code.",
                    "notification_id": "psegli_mfa_failed",
                },
            )

    hass.services.async_register(
        DOMAIN,
        "enter_mfa_code",
        async_enter_mfa_code
    )

    # Keep the short-lived PSEG session active every five minutes. Statistics
    # still import only at XX:00 and XX:30.
    async def async_scheduled_cookie_refresh(update_statistics: bool = False) -> None:
        """Keep the cookie active and refresh it only when invalid."""
        nonlocal mfa_pending
        _LOGGER.debug("Scheduled cookie refresh triggered")

        if mfa_pending:
            _LOGGER.debug("MFA already pending; skipping automatic login retry")
            return

        try:
            username = entry.data.get(CONF_USERNAME)
            password = entry.data.get(CONF_PASSWORD)
            cookie = entry.data.get(CONF_COOKIE, "")

            if not username or not password:
                _LOGGER.warning("No credentials available for scheduled cookie refresh")
                return

            if cookie and entry.entry_id in hass.data.get(DOMAIN, {}):
                current_client = hass.data[DOMAIN][entry.entry_id]
                try:
                    await current_client.test_connection()
                    _LOGGER.debug("Cookie still valid, skipping cookie refresh (no MFA needed)")
                    if update_statistics:
                        try:
                            await async_update_statistics_manual(type("Call", (), {"data": {"days_back": 0}})())
                            _LOGGER.debug("Statistics updated (cookie still valid)")
                        except Exception as stats_err:
                            _LOGGER.warning("Statistics update failed: %s", stats_err)
                    return
                except PSEGConnectionError as err:
                    _LOGGER.warning(
                        "PSEG connection check failed; preserving the cookie and "
                        "retrying at the next scheduled check: %s",
                        err,
                    )
                    return
                except InvalidAuth:
                    _LOGGER.debug("Cookie expired, proceeding with refresh")

            if not await check_addon_health():
                _LOGGER.warning("Addon not available or unhealthy, skipping scheduled cookie refresh")
                return

            mfa_method = entry.data.get(CONF_MFA_METHOD, "sms")
            cookies = await get_fresh_cookies(username, password, mfa_method=mfa_method)

            if cookies == MFA_REQUIRED:
                mfa_pending = True
                channel = "phone" if mfa_method == "sms" else "email"
                _LOGGER.warning("PSEG requires MFA - check %s, then call enter_mfa_code service", channel)
                await hass.async_create_task(
                    hass.services.async_call(
                        "persistent_notification",
                        "create",
                        {
                            "title": "PSEG Integration: MFA Required",
                            "message": f"PSEG sent a verification code to your {channel}. Check your {channel}, then go to Developer Tools > Services and call 'PSEG Long Island: Enter MFA Code' with the code.",
                            "notification_id": "psegli_mfa_required",
                        },
                    )
                )
            elif cookies:
                mfa_pending = False
                cookie_string = cookies
                current_client = hass.data[DOMAIN][entry.entry_id]
                current_client.update_cookie(cookie_string)

                if hasattr(entry, 'runtime_data') and entry.runtime_data:
                    coordinator = entry.runtime_data
                    if hasattr(coordinator, 'client'):
                        coordinator.client.update_cookie(cookie_string)

                hass.config_entries.async_update_entry(
                    entry,
                    data={**entry.data, CONF_COOKIE: cookie_string},
                )

                _LOGGER.debug("Scheduled cookie refresh completed successfully")
                await current_client.test_connection()

                try:
                    await async_update_statistics_manual(type('Call', (), {'data': {'days_back': 0}})())
                except Exception as stats_err:
                    _LOGGER.error("Statistics update failed even with fresh cookies: %s", stats_err)

            else:
                _LOGGER.warning("Addon failed to provide fresh cookies during scheduled refresh")

        except Exception as e:
            _LOGGER.error("Failed to refresh cookie during scheduled refresh: %s", e)

    async def refresh_cookies_scheduled():
        """Keep the cookie alive every five minutes and import twice hourly."""
        while True:
            now = datetime.now()
            next_minute = ((now.minute // 5) + 1) * 5
            if next_minute >= 60:
                next_refresh = (now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
            else:
                next_refresh = now.replace(minute=next_minute, second=0, microsecond=0)

            wait_seconds = (next_refresh - now).total_seconds()
            _LOGGER.debug("Next scheduled cookie refresh at %s (in %.0f seconds)", 
                         next_refresh.strftime("%H:%M"), wait_seconds)

            await asyncio.sleep(wait_seconds)

            await async_scheduled_cookie_refresh(
                update_statistics=next_refresh.minute in (0, 30)
            )

    # Use entry background task for clean shutdown
    entry.async_create_background_task(hass, refresh_cookies_scheduled(), "psegli_session_maintenance")

    # Forward setup to sensor platform
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Trigger initial update if cookie is valid and not waiting for MFA
    if cookie and not mfa_pending:
        hass.async_create_task(
            async_update_statistics_manual(type("Call", (), {"data": {"days_back": 30}})())
        )

    return True


class PSEGCoordinator(DataUpdateCoordinator):
    """Handle fetching PSEG data and updating statistics (like Opower)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: PSEGLIClient):
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name="PSEG",
            update_interval=None,
        )
        self.entry = entry
        self.client = client

    async def _async_update_data(self):
        """Fetch data from PSEG and update statistics."""
        try:
            await self.hass.services.async_call(
                DOMAIN,
                "update_statistics",
                {"days_back": 0},
                blocking=True
            )
            return {"status": "success"}
        except InvalidAuth as e:
            _LOGGER.error("Authentication failed during coordinator update: %s", e)
            await self.hass.async_create_task(
                self.hass.services.async_call(
                    "persistent_notification",
                    "create",
                    {
                        "title": "PSEG Integration: Authentication Failed",
                        "message": f"Your PSEG cookie has expired. Cookie refresh will be attempted at the next scheduled time.\n\nError: {e}",
                        "notification_id": "psegli_auth_failed",
                    },
                )
            )
            raise UpdateFailed(f"Authentication failed: {e}")
        except Exception as e:
            _LOGGER.error("Failed to update PSEG data: %s", e)
            raise UpdateFailed(f"Failed to update PSEG data: {e}")


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update options for PSEG Long Island."""
    _LOGGER.debug("Options updated for entry %s", entry.entry_id)
    current_client = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    new_cookie = entry.data.get(CONF_COOKIE, "")
    if current_client and new_cookie and new_cookie != current_client.cookie:
        _LOGGER.info("Applying new cookie from updated config entry")
        current_client.update_cookie(new_cookie)
        if hasattr(entry, "runtime_data") and entry.runtime_data:
            coordinator = entry.runtime_data
            if hasattr(coordinator, "client"):
                coordinator.client.update_cookie(new_cookie)
        for notif_id in ("psegli_mfa_required", "psegli_auth_failed", "psegli_cookie_required"):
            await hass.services.async_call(
                "persistent_notification",
                "dismiss",
                {"notification_id": notif_id},
            )
        await hass.services.async_call(
            DOMAIN,
            "update_statistics",
            {"days_back": 30},
            blocking=False,
        )


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if entry.runtime_data:
        await entry.runtime_data.async_shutdown()

    if DOMAIN in hass.data:
        if entry.entry_id in hass.data[DOMAIN]:
            del hass.data[DOMAIN][entry.entry_id]
        if "coordinator" in hass.data[DOMAIN]:
            del hass.data[DOMAIN]["coordinator"]
        other_instances = [e for e in hass.config_entries.async_entries(DOMAIN) if e.entry_id != entry.entry_id]
        if not other_instances:
            hass.services.async_remove(DOMAIN, "update_statistics")
            hass.services.async_remove(DOMAIN, "refresh_cookie")
            hass.services.async_remove(DOMAIN, "enter_mfa_code")
            hass.data.pop(DOMAIN, None)

    return unload_ok
