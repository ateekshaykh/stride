"""What the headless browser downloaded: how it is summarised, stored and served."""
import json
from types import SimpleNamespace

import pytest

import browser_metrics
from tests.helpers import full_result

URL = 'https://example.com/'


def request(url=URL, kind='script', start=1000.0, took=50.4, body=900, headers=100, status=200):
    return SimpleNamespace(url=url, resource_type=kind, timing={'startTime': start, 'responseEnd': took},
                           sizes=lambda: {'responseBodySize': body, 'responseHeadersSize': headers},
                           response=lambda: SimpleNamespace(status=status))


def test_requests_are_timed_from_the_first_and_totalled_by_type():
    summary = browser_metrics._summarise_requests(
        [request(kind='image', start=1200.0, body=5000), request(kind='document', start=1000.0),
         request(kind='fetch', start=1300.0), request(kind='websocket', start=1400.0)], failed=2)
    assert [r['start'] for r in summary['requests']] == [0, 200, 300, 400]
    assert [r['type'] for r in summary['requests']] == ['document', 'image', 'data', 'other']
    assert summary['byType'][0] == {'type': 'image', 'count': 1, 'bytes': 5100}  # heaviest first
    assert (summary['totalRequests'], summary['totalBytes'], summary['failedRequests']) == (4, 8100, 2)
    assert summary['requests'][0]['duration'] == 50


def test_the_list_is_capped_but_the_totals_count_everything():
    many = [request(url=f'https://example.com/{"x" * 400}{i}', start=1000.0 + i) for i in range(250)]
    summary = browser_metrics._summarise_requests(many, failed=0)
    assert len(summary['requests']) == 200 and summary['totalRequests'] == 250 and summary['totalBytes'] == 250_000
    assert len(summary['requests'][0]['url']) == 300


def test_inline_data_and_unmeasurable_requests_are_left_out():
    def gone():
        raise RuntimeError('the page closed')

    broken = request()
    broken.sizes = gone
    assert browser_metrics._summarise_requests([request(url='data:image/png;base64,AAAA'), broken], failed=0) is None


@pytest.mark.browser
def test_a_real_browser_request_can_be_measured():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        pages = {'/': ('text/html', '<script src="/app.js"></script>'), '/app.js': ('text/javascript', 'var a = 1;')}

        def serve(route):
            kind, body = pages.get(route.request.url.split('test.invalid')[1], ('text/plain', ''))
            route.fulfill(content_type=kind, body=body)

        page.route('**/*', serve)
        finished = []
        page.on('requestfinished', lambda r: finished.append(r))
        page.goto('http://test.invalid/', wait_until='networkidle')
        summary = browser_metrics._summarise_requests(finished, failed=0)
        browser.close()
    assert {'document', 'script'} <= {t['type'] for t in summary['byType']} and summary['totalBytes'] > 0


NETWORK = {'totalRequests': 1, 'totalBytes': 10, 'failedRequests': 0, 'byType': [{'type': 'script', 'count': 1, 'bytes': 10}],
           'requests': [{'url': 'https://example.com/a.js', 'type': 'script', 'status': 200, 'start': 0, 'duration': 5, 'bytes': 10}]}


def test_an_analysis_keeps_its_requests_and_the_dashboard_can_read_them(client, app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website',
                        lambda url, allow_partial=False, progress=None: {**full_result(), 'network': NETWORK})
    job = app_ctx._new_job('analyze', URL)
    app_ctx._run_analyze_job(job.id, URL)
    served = client.get('/network', query_string={'url': URL}).get_json()
    assert served['requests'] == NETWORK['requests'] and served['analyzedAt']
    assert json.loads(app_ctx.Website.query.one().network_json) == NETWORK


def test_network_is_empty_for_a_url_with_none_recorded_and_needs_a_url(client, app_ctx):
    app_ctx.db.session.add(app_ctx.Website(url=URL, load_time=1, ttfb=1, page_weight=1, total_weight=1, request_count=1))
    app_ctx.db.session.commit()
    assert client.get('/network', query_string={'url': URL}).get_json() is None
    assert client.get('/network').status_code == 400
