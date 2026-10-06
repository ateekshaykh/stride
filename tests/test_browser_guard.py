from types import SimpleNamespace

import pytest

import browser_metrics


class FakeRoute:
    def __init__(self, url):
        self.request = SimpleNamespace(url=url)
        self.action = None

    def abort(self):
        self.action = 'abort'

    def continue_(self):
        self.action = 'continue'


@pytest.mark.parametrize('url,action', [
    ('https://example.com/page', 'continue'),
    ('http://example.com/img.png', 'continue'),
    ('http://127.0.0.1:8000/', 'abort'),
    ('http://localhost/admin', 'abort'),
    ('http://169.254.169.254/latest/meta-data/', 'abort'),
    ('http://10.0.0.5/', 'abort'),
    ('https://no-such-host-xyz-123.invalid/', 'abort'),
    ('data:text/plain;base64,aGk=', 'continue'),   # no network involved
    ('blob:https://example.com/abc', 'continue'),
])
def test_request_filter(url, action):
    route = FakeRoute(url)
    browser_metrics._block_non_public_requests(route)
    assert route.action == action


@pytest.mark.browser
def test_browser_never_reaches_an_internal_server(internal_server):
    from playwright.sync_api import Error as PlaywrightError
    try:
        browser_metrics.measure_core_web_vitals(f'http://127.0.0.1:{internal_server.port}/')
    except PlaywrightError as exc:
        if 'Executable doesn' in str(exc):
            pytest.skip('Chromium is not installed (run: playwright install chromium)')
    except Exception:
        pass  # the navigation is aborted, which surfaces as an error; what matters is below
    assert internal_server.hits == []


def test_missing_chromium_raises_an_actionable_error(monkeypatch):
    class FakeChromium:
        def launch(self):
            raise browser_metrics.PlaywrightError("BrowserType.launch: Executable doesn't exist at /x")

    class FakePlaywright:
        def __enter__(self):
            return SimpleNamespace(chromium=FakeChromium())

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(browser_metrics, 'sync_playwright', lambda: FakePlaywright())
    with pytest.raises(browser_metrics.BrowserNotInstalledError, match='playwright install chromium'):
        browser_metrics.measure_core_web_vitals('https://example.com')
