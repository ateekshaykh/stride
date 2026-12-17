"""The landing page: self-contained (the Content-Security-Policy allows only this site), honest about numbers, and its
files all exist."""
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = 'correct horse battery'


@pytest.fixture
def landing(client, app_ctx):
    app_ctx.create_user('alice@example.com', PASSWORD)  # once an account exists, visitors get the landing page
    response = client.get('/')
    assert response.status_code == 200
    return response


def references(html):
    """Every address the page asks the browser to load: src and href attributes (not links to other pages)."""
    return re.findall(r'<(?:script|link|img|source)\b[^>]*?\b(?:src|href)="([^"]+)"', html)


def test_everything_the_page_loads_comes_from_this_site(landing):
    html = landing.get_data(as_text=True)
    found = references(html)
    assert found, 'expected the page to load its stylesheet and script'
    assert all(not urlsplit(address).netloc and not address.startswith('//') for address in found), found


def test_there_is_no_inline_script_and_every_script_is_a_file(landing):
    html = landing.get_data(as_text=True)
    scripts = re.findall(r'<script\b([^>]*)>(.*?)</script>', html, re.S)
    assert scripts and all('src=' in attributes and not body.strip() for attributes, body in scripts)
    assert 'onclick=' not in html and 'onerror=' not in html and 'javascript:' not in html


def test_the_stylesheet_and_scripts_load_nothing_from_elsewhere():
    for path in (ROOT / 'static' / 'css').glob('*.css'):
        css = path.read_text(encoding='utf-8')
        assert not re.search(r'url\(\s*[\'"]?(?:https?:)?//', css), path.name
        assert '@import' not in css, path.name
    for path in (ROOT / 'static' / 'js').glob('landing*.js'):
        assert not re.search(r'https?://', path.read_text(encoding='utf-8')), path.name


def test_every_file_the_page_and_stylesheet_use_is_served(client, landing):
    html = landing.get_data(as_text=True)
    for address in references(html):
        if address.startswith('/static/'):
            assert client.get(address).status_code == 200, address
    css = client.get('/static/css/theme.css').get_data(as_text=True)  # the fonts are declared once, for every page
    fonts = re.findall(r"url\('\.\./(fonts/[^']+)'\)", css)
    assert len(fonts) == 3
    for font in fonts:
        response = client.get(f'/static/{font}')
        assert response.status_code == 200 and len(response.data) > 5000, font
        assert response.data[:4] == b'wOF2', font  # a real woff2 file, not an error page


def test_the_fonts_ship_with_their_licences():
    folder = ROOT / 'static' / 'fonts'
    for name in ('schibsted-grotesk', 'ibm-plex-mono'):
        licence = (folder / f'LICENSE-{name}.txt').read_text(encoding='utf-8')
        assert 'SIL Open Font License' in licence, name


def test_the_page_has_one_h1_a_title_a_description_and_a_skip_link(landing):
    html = landing.get_data(as_text=True)
    assert html.count('<h1') == 1
    assert re.search(r'<title>[^<]{10,}</title>', html)
    assert re.search(r'<meta name="description" content="[^"]{50,}"', html)
    assert 'property="og:title"' in html and 'class="skip"' in html


def test_the_page_only_adds_the_script_flag_when_it_can_back_out():
    boot = (ROOT / 'static' / 'js' / 'landing-boot.js').read_text(encoding='utf-8')
    assert "'noModule'" in boot and 'setTimeout' in boot and 'dataset.landing' in boot


def check_ids(filename):
    return set(re.findall(r"check\('([a-z_]+)'", (ROOT / filename).read_text(encoding='utf-8')))


def test_the_check_counts_the_page_states_match_the_code(landing):
    seo, geo = check_ids('seo_checks.py'), check_ids('geo_checks.py')
    assert (len(seo), len(geo)) == (10, 10)
    html = landing.get_data(as_text=True)
    assert f'{len(seo) + len(geo)} checks for speed, SEO and AI search' in html
    assert f'{len(seo) + len(geo)} checks, three outcomes' in html
    assert 'Ten classic SEO checks and ten for AI search' in html


def test_the_check_names_shown_on_the_page_are_real_ones(landing):
    labels = set()
    for filename in ('seo_checks.py', 'geo_checks.py'):
        labels |= set(re.findall(r"check\('[a-z_]+',\s*'([^']+)'", (ROOT / filename).read_text(encoding='utf-8')))
    html = landing.get_data(as_text=True)
    shown = set(re.findall(r'<span class="chip (?:pass|warn|fail)"><i></i>([^<]+)</span>', html.replace('&amp;', '&')))
    assert len(shown) >= 12 and shown <= labels, shown - labels


def test_the_demo_uses_the_progress_messages_the_analyzer_really_shows():
    source = (ROOT / 'performance_analyzer.py').read_text(encoding='utf-8') + (ROOT / 'jobs.py').read_text(encoding='utf-8')
    script = (ROOT / 'static' / 'js' / 'landing.js').read_text(encoding='utf-8')
    for message in ('Fetching the page', 'Measuring Core Web Vitals in a headless browser',
                    'Running SEO and AI-readiness checks, including link health',
                    'Waiting for Google PageSpeed Insights', 'Writing recommendations'):
        assert message in source and message in script, message


def test_example_content_is_labelled_as_such(landing):
    html = landing.get_data(as_text=True)
    assert 'Sample data, not a real site' in html
    assert 'illustrative examples' in html and 'No real site was analyzed' in html


def test_the_page_makes_no_unmeasured_performance_claims(landing):
    """No invented statistics, customers or testimonials: the only numbers are the real check counts and sample data."""
    html = landing.get_data(as_text=True).lower()
    for phrase in ('trusted by', 'customers', 'testimonial', '% faster', 'x faster', 'rated', 'stars'):
        assert phrase not in html, phrase


# ---- the AI features are only promised when the server can deliver them

AI_PHRASES = ('AI-written recommendations', 'Prioritized fixes', 'Ask your own data', 'Ask AI',
              'written summary', 'prioritized list', 'Writing recommendations', 'class="panel reco"')


def test_without_an_openai_key_the_page_does_not_promise_ai_features(landing):
    html = landing.get_data(as_text=True)
    for phrase in AI_PHRASES:
        assert phrase not in html, phrase


def test_with_an_openai_key_the_page_shows_the_ai_features(client, app_ctx, monkeypatch):
    app_ctx.create_user('alice@example.com', PASSWORD)
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
    html = client.get('/').get_data(as_text=True)
    for phrase in ('AI-written recommendations', 'Ask your own data', 'Ask AI', 'written summary', 'class="panel reco"'):
        assert phrase in html, phrase


def test_the_product_screenshot_is_served_and_labelled_as_sample_data(client, landing):
    html = landing.get_data(as_text=True)
    assert 'img/product-screenshot.png' in html
    assert 'sample data for example.com' in html and 'No real site was analyzed' in html
    image = client.get('/static/img/product-screenshot.png')
    assert image.status_code == 200 and image.data[:8] == b'\x89PNG\r\n\x1a\n' and len(image.data) > 10_000
    assert re.search(r'<img [^>]*\balt="[^"]{20,}"', html)


# ---- the newer features are on the page, and promised only where the server can deliver them

def test_the_page_describes_the_accessibility_audit_budgets_competitors_and_digests(landing):
    html = landing.get_data(as_text=True)
    for phrase in ('Accessibility audit', 'axe-core', 'Performance budgets', 'Watch your competitors',
                   'A digest of what moved', 'accessibility and AI-search'):
        assert phrase in html, phrase
    assert html.count('class="score-card"') == 4 and '<span>Accessibility</span>' in html  # the demo has the fourth meter too


def test_the_page_says_an_accessibility_score_is_not_proof(landing):
    html = landing.get_data(as_text=True)
    assert 'not proof that a page is accessible' in html
    assert 'Does a high accessibility score mean the page is accessible?' in html


def test_the_ai_visibility_card_and_its_limit_need_an_openai_key(client, app_ctx, monkeypatch):
    app_ctx.create_user('alice@example.com', PASSWORD)
    without = client.get('/').get_data(as_text=True)
    assert 'Does an AI assistant name you?' not in without and 'AI visibility' not in without
    assert 'We do not measure whether AI assistants cite you today' in without
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
    with_key = client.get('/').get_data(as_text=True)
    assert 'Does an AI assistant name you?' in with_key and 'Named in 2 of 3 answers' in with_key
    assert 'We do not measure whether AI assistants cite you today' not in with_key  # it would now be untrue
    assert 'read the trend' in with_key


def test_digests_are_only_promised_by_email_when_the_server_can_send_email(client, app_ctx, monkeypatch):
    app_ctx.create_user('alice@example.com', PASSWORD)
    monkeypatch.setenv('SMTP_HOST', '')
    assert 'by email' not in client.get('/').get_data(as_text=True)
    monkeypatch.setenv('SMTP_HOST', 'smtp.test')
    assert 'by email, or in a Slack or Discord channel' in client.get('/').get_data(as_text=True)


def test_the_digest_and_budget_examples_use_the_apps_own_wording(landing):
    html = landing.get_data(as_text=True)
    assert 'Over budget: Largest Contentful Paint is 3400 ms (at most 2500 ms)' in html
    assert 'Your weekly website report: 2 sites, 1 need attention' in html
    assert 'Accessibility 94' in html


def test_the_screenshot_was_taken_after_the_accessibility_ring_existed(landing):
    """The picture is retaken by scripts/capture_landing_screenshot.py; its sample must carry what newer reports show."""
    script = (ROOT / 'scripts' / 'capture_landing_screenshot.py').read_text(encoding='utf-8')
    assert "'a11y'" in script and "'technology'" in script
    assert 'Accessibility 94' in landing.get_data(as_text=True)  # the alt text names the ring the picture shows
