"""Real-browser tests of the page's JavaScript and an automated accessibility audit.

The app is served for real (against the throwaway test database); only the analysis API
(/analyze, /compare, /jobs/...) is stubbed per test, so these run offline and never start
a real analysis. They need a Playwright Chromium install: `pytest -m browser`.
"""
import json
import threading

import pytest
from axe_playwright_python.sync_playwright import Axe
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server

pytestmark = pytest.mark.browser


@pytest.fixture(scope='module')
def base_url(appmod):
    server = make_server('127.0.0.1', 0, appmod.app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_port}'
    server.shutdown()


@pytest.fixture(scope='module')
def browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def page(browser, base_url):
    context = browser.new_context()
    page = context.new_page()
    page.errors = []
    page.on('pageerror', lambda error: page.errors.append(str(error)))
    page.goto(base_url)
    # Colors fade over 150ms; axe sampling mid-fade reads blended colors and reports false contrast failures.
    page.add_style_tag(content='*, *::before, *::after { transition: none !important; animation: none !important; }')
    yield page
    context.close()
    assert page.errors == [], 'the page raised JavaScript errors'


def stub_json(page, pattern, body, status=200):
    page.route(pattern, lambda route: route.fulfill(
        status=status, content_type='application/json', body=json.dumps(body)))


def check(status, label='A check', detail='Some detail'):
    return {'status': status, 'label': label, 'detail': detail}


FULL_RESULT = {
    'loadTime': 1.2, 'ttfb': 0.3, 'pageWeight': 20000, 'totalWeight': 150000, 'requestCount': 12,
    'headers': {'cacheControl': 'max-age=60', 'contentEncoding': 'gzip'},
    'slowResources': [{'url': 'https://example.com/slow.js', 'loadTime': 2.5}],
    'coreWebVitals': {'lcp': 1800, 'cls': 0.02, 'inp': 90, 'renderedWordCount': 300},
    'pagespeed': None,
    'seo': {'score': 82, 'checks': [check('fail', 'Title'), check('warn', 'Meta'), check('pass', 'Canonical')]},
    'geo': {'score': 64, 'checks': [check('pass', 'Schema')]},
    'recommendations': [{'priority': 1, 'issue': 'Compress images', 'impact': 'Faster loads', 'fix': 'Use WebP'}],
}


def run_analysis(page, result=FULL_RESULT):
    stub_json(page, '**/analyze', {'jobId': 1, 'status': 'queued'}, 202)
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'done', 'result': result})
    page.fill('#param', 'https://example.com')
    page.click('#myForm button[type=submit]')
    page.wait_for_selector('#result .result-summary')


# ---- markdown renderer

def render(page, text):
    return page.evaluate('text => renderMarkdown(text)', text)


def test_markdown_escapes_html(page):
    html = render(page, '<img src=x onerror=alert(1)> **ok**')
    assert '<img' not in html and '&lt;img' in html and '<strong>ok</strong>' in html


def test_markdown_keeps_only_http_links(page):
    html = render(page, '[bad](javascript:alert(1)) [good](https://example.com/a)')
    assert 'href="javascript' not in html
    assert '<a href="https://example.com/a" target="_blank" rel="noopener noreferrer">good</a>' in html


def test_markdown_lists_headings_and_paragraphs(page):
    html = render(page, '# Title\n\n- one\n- two\n\n1. first\n2. second\n\nplain *text*')
    assert html == ('<h4>Title</h4><ul><li>one</li><li>two</li></ul>'
                    '<ol><li>first</li><li>second</li></ol><p>plain <em>text</em></p>')


# ---- history chart

def chart_labels(page, rows):
    return page.evaluate("""rows => [...renderHistoryChart(rows).querySelectorAll('text')]
        .filter(t => t.getAttribute('y') > 185).map(t => t.textContent)""", rows)


def test_chart_labels_use_times_when_all_runs_share_a_day(page):
    rows = [{'analyzedAt': f'2026-03-04T0{h}:30:00', 'seoScore': 50 + h} for h in range(1, 4)]
    labels = chart_labels(page, rows)
    assert len(labels) == 3 and all(':' in label for label in labels)


def test_chart_labels_are_never_repeated_back_to_back(page):
    rows = [{'analyzedAt': f'2026-03-0{d}T12:00:00', 'seoScore': 60} for d in (1, 1, 1, 2, 2, 2, 3)]
    labels = chart_labels(page, rows)
    assert all(a != b for a, b in zip(labels, labels[1:]))


def test_chart_breaks_the_line_where_a_score_is_missing(page):
    rows = [{'analyzedAt': f'2026-03-0{d}T12:00:00', 'seoScore': 70 if d != 2 else None} for d in (1, 2, 3)]
    path = page.evaluate("rows => renderHistoryChart(rows).querySelector('path').getAttribute('d')", rows)
    assert path.count('M') == 2 and 'L' not in path


# ---- analyze flow and polling

def test_analysis_renders_summary_stats_and_checks(page):
    run_analysis(page)
    text = page.inner_text('#result')
    assert '82' in text and 'Compress images' in text and 'slow.js' in text
    assert page.locator('#result details.check-group-fail').get_attribute('open') is not None
    assert page.locator('#result details.check-group-pass').first.get_attribute('open') is None


def test_analysis_explains_missing_chromium(page):
    result = {**FULL_RESULT, 'coreWebVitals': {'lcp': None, 'cls': None, 'inp': None,
                                               'unavailableReason': 'Run "playwright install chromium"'}}
    run_analysis(page, result)
    assert 'playwright install chromium' in page.inner_text('#result')


def test_analysis_error_is_shown_and_the_button_recovers(page):
    stub_json(page, '**/analyze', {'jobId': 1, 'status': 'queued'}, 202)
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'error', 'error': 'That site is unreachable'})
    page.fill('#param', 'https://example.com')
    page.click('#myForm button[type=submit]')
    page.wait_for_selector('#result >> text=unreachable')
    assert page.locator('#myForm button[type=submit]').is_enabled()


def test_polling_shows_progress_then_finishes(page):
    answers = iter([
        {'jobId': 1, 'status': 'running', 'stage': 'Fetching the page'},
        {'jobId': 1, 'status': 'running', 'stage': 'Writing recommendations'},
        {'jobId': 1, 'status': 'done', 'result': {'ok': True}},
    ])
    page.route('**/jobs/1', lambda route: route.fulfill(
        content_type='application/json', body=json.dumps(next(answers))))
    seen = page.evaluate("""async () => {
        const stages = [];
        const result = await pollJob(1, { intervalMs: 10, onProgress: s => stages.push(s) });
        return { stages, result };
    }""")
    assert seen == {'stages': ['Fetching the page', 'Writing recommendations'], 'result': {'ok': True}}


def test_polling_gives_up_only_when_progress_stalls(page):
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'running', 'stage': 'Stuck'})
    message = page.evaluate("""async () => {
        try { await pollJob(1, { intervalMs: 10, stallMs: 150 }); } catch (e) { return e.message; }
    }""")
    assert 'stopped making progress' in message


def test_polling_keeps_going_while_the_stage_keeps_changing(page):
    counter = {'n': 0}

    def respond(route):
        counter['n'] += 1
        body = ({'jobId': 1, 'status': 'done', 'result': 'finished'} if counter['n'] > 12
                else {'jobId': 1, 'status': 'running', 'stage': f'Step {counter["n"]}'})
        route.fulfill(content_type='application/json', body=json.dumps(body))

    page.route('**/jobs/1', respond)
    # 12 polls at ~30ms is longer than stallMs, but the stage changes every poll.
    assert page.evaluate('() => pollJob(1, { intervalMs: 30, stallMs: 200 })') == 'finished'


# ---- compare

def run_compare(page, results, summary=None):
    stub_json(page, '**/compare', {'jobId': 2, 'status': 'queued'}, 202)
    stub_json(page, '**/jobs/2', {'jobId': 2, 'status': 'done', 'result': {'results': results, 'summary': summary}})
    page.click('#tab-compare')
    page.fill('#compareUrls', 'https://a.example, https://b.example')
    page.click('#compareForm button[type=submit]')
    page.wait_for_selector('#compareResult .compare-grid')


def entry(url, seo, geo, **extra):
    return {'url': url, 'result': {'seo': {'score': seo}, 'geo': {'score': geo}, 'pagespeed': None, **extra}}


def test_compare_marks_winners_and_failed_sites(page):
    run_compare(page, [entry('https://a.example', 90, 40), entry('https://b.example', 70, 80),
                       {'url': 'https://c.example', 'error': 'unreachable'}],
                summary='**A** wins on SEO')
    assert page.locator('.compare-card').count() == 3
    assert page.locator('.compare-card-failed').count() == 1
    assert 'unreachable' in page.inner_text('.compare-card-failed')
    assert '<strong>A</strong>' in page.inner_html('.compare-summary')


def test_compare_notes_partial_sites_and_a_lone_survivor(page):
    run_compare(page, [entry('https://a.example', 90, 40, partial={'message': 'blocked'}),
                       {'url': 'https://b.example', 'error': 'unreachable'}])
    assert 'blocked our scanner' in page.inner_text('#compareResult')
    assert 'nothing to compare' in page.inner_text('#compareResult')


def test_compare_escapes_hostile_urls(page):
    run_compare(page, [{'url': '<img src=x onerror=window.pwned=1>', 'error': '<b>bad</b>'},
                       entry('https://b.example', 70, 80)])
    assert page.evaluate('window.pwned') is None
    assert page.locator('#compareResult b').count() == 0


# ---- tabs

def test_tabs_support_arrow_key_navigation(page):
    page.focus('#tab-analyze')
    page.keyboard.press('ArrowRight')
    assert page.get_attribute('#tab-ask', 'aria-selected') == 'true'
    assert page.is_visible('#panel-ask') and not page.is_visible('#panel-analyze')


# ---- accessibility (axe-core: WCAG 2.x A/AA)

def violations(page):
    options = {'runOnly': {'type': 'tag', 'values': ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}}
    results = Axe().run(page, options=options)
    return [f'{v["id"]}: {v["help"]} -> {[n["target"] for n in v["nodes"]][:3]}'
            for v in results.response['violations']]


@pytest.mark.parametrize('tab', ['analyze', 'ask', 'compare', 'dashboard'])
def test_each_tab_has_no_axe_violations(page, tab):
    page.click(f'#tab-{tab}')
    assert violations(page) == []


def test_results_have_no_axe_violations(page):
    run_analysis(page)
    assert violations(page) == []


def test_compare_results_have_no_axe_violations(page):
    run_compare(page, [entry('https://a.example', 90, 40), {'url': 'https://b.example', 'error': 'unreachable'}],
                summary='- one\n- two')
    assert violations(page) == []


def test_dark_mode_has_no_axe_violations(page):
    page.emulate_media(color_scheme='dark')
    run_analysis(page)
    assert violations(page) == []
