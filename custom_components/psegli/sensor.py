"""Sensor platform for PSEG Long Island."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    DOMAIN,
    CONF_OFF_PEAK_RATE,
    CONF_ON_PEAK_RATE,
    DEFAULT_OFF_PEAK_RATE,
    DEFAULT_ON_PEAK_RATE,
)

_LOGGER = logging.getLogger(__name__)

STAT_OFF_PEAK = "psegli:off_peak_usage"
STAT_ON_PEAK = "psegli:on_peak_usage"
STAT_OFF_PEAK_COST = "psegli:off_peak_cost"
STAT_ON_PEAK_COST = "psegli:on_peak_cost"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up PSEG Long Island sensor platform."""
    device_info = DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name="PSEG Long Island",
        manufacturer="PSEG Long Island",
        model="MySmartEnergy",
    )

    sensors = [
        PSEGOffPeakUsageSensor(hass, entry, device_info),
        PSEGOnPeakUsageSensor(hass, entry, device_info),
        PSEGTotalUsageSensor(hass, entry, device_info),
        PSEGLatestMeterReadSensor(hass, entry, device_info),
        PSEGOffPeakCostSensor(hass, entry, device_info),
        PSEGOnPeakCostSensor(hass, entry, device_info),
        PSEGTotalCostSensor(hass, entry, device_info),
    ]

    async_add_entities(sensors)


class PSEGBaseSensor(SensorEntity):
    """Base sensor for PSEG Long Island."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the sensor."""
        self.hass = hass
        self.entry = entry
        self._attr_device_info = device_info

    async def async_added_to_hass(self) -> None:
        """Register event listener for statistics updates."""
        await super().async_added_to_hass()

        @callback
        def _handle_statistics_updated(event: Any) -> None:
            self.async_schedule_update_ha_state(True)

        self.async_on_remove(
            self.hass.bus.async_listen(
                f"{DOMAIN}_statistics_updated", _handle_statistics_updated
            )
        )


class PSEGOffPeakUsageSensor(PSEGBaseSensor):
    """Sensor for off-peak cumulative energy usage."""

    _attr_name = "Off-Peak Usage"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device_info: DeviceInfo) -> None:
        super().__init__(hass, entry, device_info)
        self._attr_unique_id = f"{entry.entry_id}_off_peak_usage"

    async def async_update(self) -> None:
        """Update sensor state from recorder or latest summary."""
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import get_last_statistics

            recorder = get_instance(self.hass)
            stats = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, STAT_OFF_PEAK, True, {"sum"}
            )
            if stats and STAT_OFF_PEAK in stats and stats[STAT_OFF_PEAK]:
                last_stat = stats[STAT_OFF_PEAK][0]
                if "sum" in last_stat and last_stat["sum"] is not None:
                    self._attr_native_value = round(float(last_stat["sum"]), 3)
                    return
        except Exception as err:
            _LOGGER.debug("Could not read off-peak statistics from recorder: %s", err)

        summary = self.hass.data.get(DOMAIN, {}).get("latest_summary", {})
        if STAT_OFF_PEAK in summary:
            self._attr_native_value = round(float(summary[STAT_OFF_PEAK]), 3)


class PSEGOnPeakUsageSensor(PSEGBaseSensor):
    """Sensor for on-peak cumulative energy usage."""

    _attr_name = "On-Peak Usage"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device_info: DeviceInfo) -> None:
        super().__init__(hass, entry, device_info)
        self._attr_unique_id = f"{entry.entry_id}_on_peak_usage"

    async def async_update(self) -> None:
        """Update sensor state from recorder or latest summary."""
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import get_last_statistics

            recorder = get_instance(self.hass)
            stats = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, STAT_ON_PEAK, True, {"sum"}
            )
            if stats and STAT_ON_PEAK in stats and stats[STAT_ON_PEAK]:
                last_stat = stats[STAT_ON_PEAK][0]
                if "sum" in last_stat and last_stat["sum"] is not None:
                    self._attr_native_value = round(float(last_stat["sum"]), 3)
                    return
        except Exception as err:
            _LOGGER.debug("Could not read on-peak statistics from recorder: %s", err)

        summary = self.hass.data.get(DOMAIN, {}).get("latest_summary", {})
        if STAT_ON_PEAK in summary:
            self._attr_native_value = round(float(summary[STAT_ON_PEAK]), 3)


class PSEGTotalUsageSensor(PSEGBaseSensor):
    """Sensor for total cumulative energy usage (off-peak + on-peak)."""

    _attr_name = "Total Energy Usage"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device_info: DeviceInfo) -> None:
        super().__init__(hass, entry, device_info)
        self._attr_unique_id = f"{entry.entry_id}_total_usage"

    async def async_update(self) -> None:
        """Update sensor state from recorder or latest summary."""
        off_peak = None
        on_peak = None
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import get_last_statistics

            recorder = get_instance(self.hass)
            off_stats = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, STAT_OFF_PEAK, True, {"sum"}
            )
            on_stats = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, STAT_ON_PEAK, True, {"sum"}
            )
            if off_stats and STAT_OFF_PEAK in off_stats and off_stats[STAT_OFF_PEAK]:
                off_peak = off_stats[STAT_OFF_PEAK][0].get("sum")
            if on_stats and STAT_ON_PEAK in on_stats and on_stats[STAT_ON_PEAK]:
                on_peak = on_stats[STAT_ON_PEAK][0].get("sum")
        except Exception as err:
            _LOGGER.debug("Could not read cumulative usage from recorder: %s", err)

        summary = self.hass.data.get(DOMAIN, {}).get("latest_summary", {})
        if off_peak is None and STAT_OFF_PEAK in summary:
            off_peak = summary[STAT_OFF_PEAK]
        if on_peak is None and STAT_ON_PEAK in summary:
            on_peak = summary[STAT_ON_PEAK]

        if off_peak is not None and on_peak is not None:
            self._attr_native_value = round(float(off_peak) + float(on_peak), 3)
        elif off_peak is not None:
            self._attr_native_value = round(float(off_peak), 3)
        elif on_peak is not None:
            self._attr_native_value = round(float(on_peak), 3)


class PSEGLatestMeterReadSensor(PSEGBaseSensor):
    """Sensor for timestamp of latest meter read."""

    _attr_name = "Latest Meter Read"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device_info: DeviceInfo) -> None:
        super().__init__(hass, entry, device_info)
        self._attr_unique_id = f"{entry.entry_id}_latest_meter_read"

    async def async_update(self) -> None:
        """Update latest meter read timestamp from recorder or latest summary."""
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import get_last_statistics

            recorder = get_instance(self.hass)
            stats = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, {STAT_OFF_PEAK, STAT_ON_PEAK}, True, {"start"}
            )
            timestamps = []
            if stats:
                for stat_list in stats.values():
                    if stat_list and "start" in stat_list[0] and stat_list[0]["start"] is not None:
                        val = stat_list[0]["start"]
                        if isinstance(val, (int, float)):
                            timestamps.append(datetime.fromtimestamp(val, tz=timezone.utc))
                        elif isinstance(val, datetime):
                            timestamps.append(val if val.tzinfo else val.replace(tzinfo=timezone.utc))
            if timestamps:
                self._attr_native_value = max(timestamps)
                return
        except Exception as err:
            _LOGGER.debug("Could not read latest meter timestamp from recorder: %s", err)

        latest_time = self.hass.data.get(DOMAIN, {}).get("latest_meter_read")
        if isinstance(latest_time, datetime):
            self._attr_native_value = latest_time if latest_time.tzinfo else latest_time.replace(tzinfo=timezone.utc)


class PSEGOffPeakCostSensor(PSEGBaseSensor):
    """Sensor for off-peak cumulative energy cost."""

    _attr_name = "Off-Peak Cost"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "USD"

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device_info: DeviceInfo) -> None:
        super().__init__(hass, entry, device_info)
        self._attr_unique_id = f"{entry.entry_id}_off_peak_cost"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return entity specific state attributes."""
        return {
            "rate_usd_per_kwh": float(self.entry.data.get(CONF_OFF_PEAK_RATE, DEFAULT_OFF_PEAK_RATE))
        }

    async def async_update(self) -> None:
        """Update sensor state from recorder or latest summary."""
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import get_last_statistics

            recorder = get_instance(self.hass)
            stats = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, STAT_OFF_PEAK_COST, True, {"sum"}
            )
            if stats and STAT_OFF_PEAK_COST in stats and stats[STAT_OFF_PEAK_COST]:
                last_stat = stats[STAT_OFF_PEAK_COST][0]
                if "sum" in last_stat and last_stat["sum"] is not None:
                    self._attr_native_value = round(float(last_stat["sum"]), 2)
                    return
        except Exception as err:
            _LOGGER.debug("Could not read off-peak cost from recorder: %s", err)

        summary = self.hass.data.get(DOMAIN, {}).get("latest_summary", {})
        if STAT_OFF_PEAK_COST in summary:
            self._attr_native_value = round(float(summary[STAT_OFF_PEAK_COST]), 2)


class PSEGOnPeakCostSensor(PSEGBaseSensor):
    """Sensor for on-peak cumulative energy cost."""

    _attr_name = "On-Peak Cost"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "USD"

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device_info: DeviceInfo) -> None:
        super().__init__(hass, entry, device_info)
        self._attr_unique_id = f"{entry.entry_id}_on_peak_cost"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return entity specific state attributes."""
        return {
            "rate_usd_per_kwh": float(self.entry.data.get(CONF_ON_PEAK_RATE, DEFAULT_ON_PEAK_RATE))
        }

    async def async_update(self) -> None:
        """Update sensor state from recorder or latest summary."""
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import get_last_statistics

            recorder = get_instance(self.hass)
            stats = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, STAT_ON_PEAK_COST, True, {"sum"}
            )
            if stats and STAT_ON_PEAK_COST in stats and stats[STAT_ON_PEAK_COST]:
                last_stat = stats[STAT_ON_PEAK_COST][0]
                if "sum" in last_stat and last_stat["sum"] is not None:
                    self._attr_native_value = round(float(last_stat["sum"]), 2)
                    return
        except Exception as err:
            _LOGGER.debug("Could not read on-peak cost from recorder: %s", err)

        summary = self.hass.data.get(DOMAIN, {}).get("latest_summary", {})
        if STAT_ON_PEAK_COST in summary:
            self._attr_native_value = round(float(summary[STAT_ON_PEAK_COST]), 2)


class PSEGTotalCostSensor(PSEGBaseSensor):
    """Sensor for total cumulative energy cost (off-peak + on-peak)."""

    _attr_name = "Total Energy Cost"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "USD"

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device_info: DeviceInfo) -> None:
        super().__init__(hass, entry, device_info)
        self._attr_unique_id = f"{entry.entry_id}_total_cost"

    async def async_update(self) -> None:
        """Update sensor state from recorder or latest summary."""
        off_peak = None
        on_peak = None
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import get_last_statistics

            recorder = get_instance(self.hass)
            off_stats = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, STAT_OFF_PEAK_COST, True, {"sum"}
            )
            on_stats = await recorder.async_add_executor_job(
                get_last_statistics, self.hass, 1, STAT_ON_PEAK_COST, True, {"sum"}
            )
            if off_stats and STAT_OFF_PEAK_COST in off_stats and off_stats[STAT_OFF_PEAK_COST]:
                off_peak = off_stats[STAT_OFF_PEAK_COST][0].get("sum")
            if on_stats and STAT_ON_PEAK_COST in on_stats and on_stats[STAT_ON_PEAK_COST]:
                on_peak = on_stats[STAT_ON_PEAK_COST][0].get("sum")
        except Exception as err:
            _LOGGER.debug("Could not read cumulative cost from recorder: %s", err)

        summary = self.hass.data.get(DOMAIN, {}).get("latest_summary", {})
        if off_peak is None and STAT_OFF_PEAK_COST in summary:
            off_peak = summary[STAT_OFF_PEAK_COST]
        if on_peak is None and STAT_ON_PEAK_COST in summary:
            on_peak = summary[STAT_ON_PEAK_COST]

        if off_peak is not None and on_peak is not None:
            self._attr_native_value = round(float(off_peak) + float(on_peak), 2)
        elif off_peak is not None:
            self._attr_native_value = round(float(off_peak), 2)
        elif on_peak is not None:
            self._attr_native_value = round(float(on_peak), 2)

