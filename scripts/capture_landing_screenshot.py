"""Regenerates static/img/product-screenshot.png, the picture of the real analyzer on the landing page.

    python scripts/capture_landing_screenshot.py

It serves the app against a throwaway database, opens the real analyzer page in headless Chromium and fills
it with a made-up result (the analysis API is stubbed, so nothing is fetched, no key is needed and no real
site is shown). Run it again after changing how the analyzer looks, or the landing page shows a stale picture.
Needs the Playwright Chromium build: python -m playwright install chromium
"""
import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / 'static' / 'img' / 'product-screenshot.png'
SAMPLE_URL = 'https://example.com'

# Set up before the app is imported: it reads these at import time, and nothing here may use a real database
# or spend an API quota.
_tmp = tempfile.mkdtemp(prefix='wpa_screenshot_')
os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.join(_tmp, 'screenshot.db').replace('\\', '/')
os.environ['OPENAI_API_KEY'] = ''
os.environ['PAGESPEED_API_KEY'] = ''
os.environ['APP_SECRET_KEY'] = ''
os.environ['REQUIRE_LOGIN'] = ''  # empty beats a .env value: the open single-user mode shows the analyzer at /
os.environ['OPEN_SIGNUP'] = ''
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)


def check(status, label, detail):
    return {'status': status, 'label': label, 'detail': detail}


SAMPLE_RESULT = {
    'loadTime': 1.2, 'ttfb': 0.3, 'pageWeight': 84000, 'totalWeight': 1_480_000, 'requestCount': 38,
    'headers': {'cacheControl': 'max-age=3600', 'contentEncoding': 'gzip'},
    'slowResources': [{'url': 'https://example.com/assets/app.js', 'loadTime': 0.9},
                      {'url': 'https://example.com/assets/hero.jpg', 'loadTime': 0.7}],
    'coreWebVitals': {'lcp': 1800, 'cls': 0.02, 'inp': 90, 'renderedWordCount': 640},
    'pagespeed': {'performanceScore': 91, 'fieldMetrics': {}},
    'seo': {'score': 82, 'checks': [
        check('pass', 'Title tag', 'The title is 54 characters.'),
        check('warn', 'Meta description', 'The description is 181 characters; search engines cut it near 160.'),
        check('pass', 'Mobile viewport', 'A viewport meta tag is present.'),
        check('pass', 'HTTPS', 'The page is served over HTTPS.'),
    ]},
    'geo': {'score': 64, 'checks': [
        check('fail', 'AI crawler access', 'robots.txt blocks GPTBot and ClaudeBot.'),
        check('warn', 'Structured data', 'No JSON-LD found on the page.'),
        check('pass', 'Server-rendered content', 'The main content is in the HTML before any script runs.'),
    ]},
    'a11y': {'score': 94, 'checks': [
        check('fail', 'Images must have alternative text', '3 elements break this rule (serious). Example: img.hero'),
        check('warn', 'Text must have enough color contrast', '5 elements break this rule (moderate). Example: p.note'),
        check('pass', 'Form fields must have labels', 'No problems found.'),
        check('pass', 'The page must have a language', 'No problems found.'),
    ]},
    'technology': [{'name': 'nginx', 'category': 'Web server'}, {'name': 'Cloudflare', 'category': 'CDN / hosting'}],
    'recommendations': [],
}


def main():
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server

    import app as appmod
    import schema

    schema.prepare_database()
    server = make_server('127.0.0.1', 0, appmod.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{server.server_port}'
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)

    def stub(page, pattern, body, status=200):
        page.route(pattern, lambda route: route.fulfill(
            status=status, content_type='application/json', body=json.dumps(body)))

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={'width': 1200, 'height': 1000}, device_scale_factor=1)
            stub(page, '**/analyze', {'jobId': 1, 'status': 'queued'}, 202)
            stub(page, '**/jobs/1', {'jobId': 1, 'status': 'done', 'result': SAMPLE_RESULT})
            page.goto(base)
            # Colors fade over 150ms; wait them out so the picture shows the settled state.
            page.add_style_tag(content='*, *::before, *::after { transition: none !important; animation: none !important; }')
            page.fill('#param', SAMPLE_URL)
            page.click('#myForm button[type=submit]')
            page.wait_for_selector('#result .result-summary')
            page.mouse.move(0, 0)
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUTPUT), type='png')
            browser.close()
    finally:
        server.shutdown()
        shutil.rmtree(_tmp, ignore_errors=True)
    print(f'Wrote {OUTPUT} ({OUTPUT.stat().st_size:,} bytes)')


if __name__ == '__main__':
    main()
