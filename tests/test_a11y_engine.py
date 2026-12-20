"""The real axe-core engine in a real browser, on small pages with known problems (offline: no site is visited)."""
import pytest
from playwright.sync_api import sync_playwright

import a11y_checks
import browser_metrics

pytestmark = pytest.mark.browser

BAD = ('<html lang="en"><head><title>t</title></head><body><img src="x.png"><a href="/a"></a><button></button>'
       '<input type="text"><p style="color:#bbb;background:#fff">low contrast text here</p></body></html>')
GOOD = ('<html lang="en"><head><title>Good page</title></head><body><main><h1>Hello</h1><p>Plain readable text.</p>'
        '<a href="/a">A real link</a></main></body></html>')


@pytest.fixture(scope='module')
def browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


def audit(browser, html):
    page = browser.new_page()
    try:
        page.set_content(html)
        return a11y_checks.run_a11y_checks(browser_metrics._run_accessibility_audit(page))
    finally:
        page.close()


def test_a_page_with_known_problems_is_found_out(browser):
    result = audit(browser, BAD)
    failing = {c['id'] for c in result['checks'] if c['status'] == 'fail'}
    assert {'a11y_image-alt', 'a11y_button-name', 'a11y_label', 'a11y_link-name', 'a11y_color-contrast'} <= failing
    assert result['score'] < 60
    alt = next(c for c in result['checks'] if c['id'] == 'a11y_image-alt')
    assert 'Impact: critical' in alt['detail'] and 'img' in alt['detail'] and 'dequeuniversity.com' in alt['detail']


def test_a_clean_page_scores_100_with_every_rule_passing(browser):
    result = audit(browser, GOOD)
    assert result['score'] == 100 and all(c['status'] == 'pass' for c in result['checks']) and len(result['checks']) > 5


def test_a_rule_that_one_element_passes_and_another_breaks_is_listed_once(browser):
    result = audit(browser, GOOD.replace('<p>', '<img src="a.png" alt="A chart"><img src="b.png"><p>'))
    assert [c['status'] for c in result['checks'] if c['id'] == 'a11y_image-alt'] == ['fail']
    assert len({c['id'] for c in result['checks']}) == len(result['checks'])
