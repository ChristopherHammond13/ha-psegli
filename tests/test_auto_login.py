"""Regression tests for the Playwright auto-login addon."""
import asyncio
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

ADDON_PATH = Path(__file__).resolve().parents[1] / "addons" / "psegli-automation" / "auto_login.py"

playwright_pkg = types.ModuleType("playwright")
playwright_async = types.ModuleType("playwright.async_api")
playwright_async.async_playwright = MagicMock()
playwright_async.Browser = object
playwright_async.Page = object
playwright_async.BrowserContext = object

with patch.dict(
    sys.modules,
    {"playwright": playwright_pkg, "playwright.async_api": playwright_async},
):
    spec = importlib.util.spec_from_file_location("_psegli_addon_auto_login", ADDON_PATH)
    auto_login = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(auto_login)


class FakeMouse:
    def __init__(self):
        self.wheel = AsyncMock()


class FakeLink:
    def __init__(self, href):
        self._href = href

    async def get_attribute(self, name):
        return self._href if name == "href" else None


class FakeElement:
    def __init__(self, *, visible=True, maxlen=None):
        self._visible = visible
        self._maxlen = maxlen
        self.click = AsyncMock()
        self.fill = AsyncMock()
        self.press = AsyncMock()

    async def get_attribute(self, name):
        if name == "maxlength":
            return self._maxlen
        return None

    async def is_visible(self):
        return self._visible


class FakeFrame:
    def __init__(self, selectors_map=None, verify_btn=None):
        self.selectors_map = selectors_map or {}
        self.verify_btn = verify_btn
        self.tried_selectors = []

    async def wait_for_selector(self, selector, state=None, timeout=None):
        self.tried_selectors.append(selector)
        if selector in self.selectors_map:
            return self.selectors_map[selector]
        raise TimeoutError(f"Selector {selector} not found")

    async def query_selector(self, selector):
        return self.verify_btn


class FakePage:
    def __init__(self, url="https://myaccount.psegliny.com/dashboards", link_href=None, networkidle_raises=False):
        self.url = url
        self.link_href = link_href
        self.networkidle_raises = networkidle_raises
        self.mouse = FakeMouse()
        self.request = MagicMock()
        self.request.get = AsyncMock(side_effect=AssertionError("page.request.get must not be called"))
        self.goto_calls = []
        self.main_frame = FakeFrame()
        self.frames = [self.main_frame]

    async def query_selector(self, selector):
        if "RedirectMDMWidget" in selector and self.link_href:
            return FakeLink(self.link_href)
        return None

    async def goto(self, url, referer=None, wait_until=None, timeout=None):
        self.goto_calls.append({"url": url, "referer": referer, "wait_until": wait_until})
        if "RedirectMDMWidget" in url or "mysmartenergy.psegliny.com" in url:
            self.url = "https://mysmartenergy.psegliny.com/Dashboard"

    async def wait_for_url(self, predicate, timeout=None):
        if not predicate(self.url):
            raise TimeoutError(f"URL {self.url} did not match")

    async def wait_for_load_state(self, state, timeout=None):
        if state == "networkidle" and self.networkidle_raises:
            raise TimeoutError("Timeout 10000ms exceeded.")


class FakeContext:
    def __init__(self, cookies):
        self._cookies = cookies
        self.cookie_calls = []

    async def cookies(self, urls=None):
        self.cookie_calls.append(urls)
        if urls:
            # Simulate Chromium returning only cookies matching the requested URL
            return [
                c for c in self._cookies
                if c["domain"].lstrip(".") in ("mysmartenergy.psegliny.com", "psegliny.com")
            ]
        return list(self._cookies)


class AutoLoginTests(unittest.TestCase):
    def _make_client(self, *, page, cookies):
        client = auto_login.PSEGAutoLogin(email="user@example.com", password="secret")
        client.page = page
        client.context = FakeContext(cookies)
        client.exceptional_dashboard_data = {
            "url": "https://myaccount.psegliny.com/dashboards/exceptionaldashboard",
            "method": "POST",
            "headers": {"referer": "https://myaccount.psegliny.com/dashboards"},
            "post_data": None,
        }
        return client

    def test_navigates_via_page_goto_and_captures_host_only_cookies(self):
        page = FakePage(url="https://myaccount.psegliny.com/dashboards")
        cookies = [
            {"name": "__RequestVerificationToken", "value": "myaccount_token", "domain": "myaccount.psegliny.com"},
            {"name": "MM_SID", "value": "mse_session_123", "domain": "mysmartenergy.psegliny.com"},
            {"name": "__RequestVerificationToken", "value": "mse_token_456", "domain": "mysmartenergy.psegliny.com"},
        ]
        client = self._make_client(page=page, cookies=cookies)

        with patch.object(auto_login.asyncio, "sleep", new=AsyncMock()):
            asyncio.run(client._navigate_to_mysmartenergy_and_collect_cookies())

        page.request.get.assert_not_called()
        self.assertEqual(len(page.goto_calls), 1)
        self.assertEqual(page.goto_calls[0]["url"], client.mysmartenergy_redirect)
        self.assertEqual(page.goto_calls[0]["referer"], "https://myaccount.psegliny.com/dashboards")
        self.assertEqual(client.context.cookie_calls, [[client.final_dashboard]])
        self.assertEqual(
            client.format_cookies_for_api(),
            "MM_SID=mse_session_123; __RequestVerificationToken=mse_token_456",
        )

    def test_uses_in_dom_redirect_link_when_present(self):
        page = FakePage(
            url="https://myaccount.psegliny.com/dashboards",
            link_href="/LI/Header/RedirectMDMWidget?acct=42",
        )
        cookies = [
            {"name": "MM_SID", "value": "sid_ok", "domain": "mysmartenergy.psegliny.com"},
            {"name": "__RequestVerificationToken", "value": "tok_ok", "domain": "mysmartenergy.psegliny.com"},
        ]
        client = self._make_client(page=page, cookies=cookies)

        with patch.object(auto_login.asyncio, "sleep", new=AsyncMock()):
            asyncio.run(client._navigate_to_mysmartenergy_and_collect_cookies())

        self.assertEqual(
            page.goto_calls[0]["url"],
            "https://myaccount.psegliny.com/LI/Header/RedirectMDMWidget?acct=42",
        )

    def test_networkidle_timeout_after_reaching_dashboard_still_returns_cookies(self):
        page = FakePage(url="https://myaccount.psegliny.com/dashboards", networkidle_raises=True)
        cookies = [
            {"name": "MM_SID", "value": "sid_idle", "domain": "mysmartenergy.psegliny.com"},
            {"name": "__RequestVerificationToken", "value": "tok_idle", "domain": "mysmartenergy.psegliny.com"},
        ]
        client = self._make_client(page=page, cookies=cookies)

        with patch.object(auto_login.asyncio, "sleep", new=AsyncMock()):
            asyncio.run(client._navigate_to_mysmartenergy_and_collect_cookies())

        self.assertEqual(
            client.format_cookies_for_api(),
            "MM_SID=sid_idle; __RequestVerificationToken=tok_idle",
        )

    def test_continue_after_mfa_uses_okta_passcode_selector_first_and_succeeds(self):
        mfa_input = FakeElement(maxlen="6")
        verify_btn = FakeElement()
        page = FakePage(url="https://myaccount.psegliny.com/dashboards", networkidle_raises=True)
        page.main_frame = FakeFrame(
            selectors_map={'input[name="credentials.passcode"]': mfa_input},
            verify_btn=verify_btn,
        )
        page.frames = [page.main_frame]
        cookies = [
            {"name": "MM_SID", "value": "mfa_sid", "domain": "mysmartenergy.psegliny.com"},
            {"name": "__RequestVerificationToken", "value": "mfa_tok", "domain": "mysmartenergy.psegliny.com"},
        ]
        client = self._make_client(page=page, cookies=cookies)

        with patch.object(auto_login.asyncio, "sleep", new=AsyncMock()):
            result = asyncio.run(client.continue_after_mfa("123456"))

        self.assertEqual(page.main_frame.tried_selectors, ['input[name="credentials.passcode"]'])
        mfa_input.fill.assert_awaited_once_with("123456")
        verify_btn.click.assert_awaited_once()
        page.request.get.assert_not_called()
        self.assertEqual(result, "MM_SID=mfa_sid; __RequestVerificationToken=mfa_tok")


if __name__ == "__main__":
    unittest.main()
