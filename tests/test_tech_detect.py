"""Technology detection: what a page appears to be built with, from clues anyone can see."""
import pytest
from bs4 import BeautifulSoup

import tech_detect


def detect(html='<html><head></head><body></body></html>', headers=None):
    return tech_detect.detect_technologies(BeautifulSoup(html, 'html.parser'), html.encode(), headers or {})


def names(found):
    return [t['name'] for t in found]


def head(*tags):
    return f'<html><head>{"".join(tags)}</head><body></body></html>'


def generator(text):
    return head(f'<meta name="generator" content="{text}">')


@pytest.mark.parametrize('html,expected', [
    (generator('WordPress 6.5.2'), 'WordPress'), (generator('Drupal 10 (https://www.drupal.org)'), 'Drupal'),
    (generator('Joomla! - Open Source Content Management'), 'Joomla'), (generator('Ghost 5.8'), 'Ghost'),
    (generator('WooCommerce 8.1'), 'WooCommerce'), (generator('PrestaShop'), 'PrestaShop'),
    (generator('Wix.com Website Builder'), 'Wix'), (generator('Squarespace 7.1'), 'Squarespace'),
    (generator('Webflow'), 'Webflow'), (generator('Framer a1b2c3'), 'Framer'), (generator('Hugo 0.120'), 'Hugo'),
    (generator('Jekyll v4.3'), 'Jekyll'), (generator('Gatsby 5.12'), 'Gatsby'), (generator('Astro v4.0'), 'Astro'),
])
def test_the_generator_tag_names_the_platform(html, expected):
    assert names(detect(html)) == [expected]


@pytest.mark.parametrize('html,expected', [
    (head('<link rel="stylesheet" href="/wp-content/themes/x/style.css">'), 'WordPress'),
    (head('<link rel="https://api.w.org/" href="https://x.test/wp-json/">'), 'WordPress'),
    (head('<script src="https://cdn.shopify.com/s/files/1/a.js"></script>'), 'Shopify'),
    (head('<script src="https://static.parastorage.com/x.js"></script>'), 'Wix'),
    (head('<link href="https://static1.squarespace.com/a.css">'), 'Squarespace'),
    ('<html data-wf-page="1" data-wf-site="2"><body></body></html>', 'Webflow'),
    (head('<script src="/_next/static/chunks/main.js"></script>'), 'Next.js'),
    (head('<script src="/_nuxt/entry.js"></script>'), 'Nuxt'),
    ('<html><body><app-root ng-version="17.0.1"></app-root></body></html>', 'Angular'),
    ('<html><body><div data-v-1a2b3c4d>x</div></body></html>', 'Vue'),
    ('<html><body><div data-reactroot>x</div></body></html>', 'React'),
    (head('<script async src="https://www.googletagmanager.com/gtm.js?id=GTM-X"></script>'), 'Google Tag Manager'),
    (head('<script async src="https://www.googletagmanager.com/gtag/js?id=G-X"></script>'), 'Google Analytics'),
    ('<html><body><astro-island>x</astro-island></body></html>', 'Astro'),
    (head('<link href="/static/version1700/frontend/Magento/luma/en_US/a.css">'), 'Magento'),
])
def test_page_source_clues_name_the_technology(html, expected):
    assert expected in names(detect(html))


@pytest.mark.parametrize('headers,expected', [
    ({'Server': 'cloudflare'}, 'Cloudflare'), ({'CF-Ray': '8a1b'}, 'Cloudflare'), ({'Server': 'Vercel'}, 'Vercel'),
    ({'x-vercel-id': 'fra1::abc'}, 'Vercel'), ({'Server': 'Netlify'}, 'Netlify'), ({'X-Amz-Cf-Id': 'abc'}, 'Amazon CloudFront'),
    ({'Via': '1.1 abc.cloudfront.net (CloudFront)'}, 'Amazon CloudFront'), ({'Server': 'GitHub.com'}, 'GitHub Pages'),
    ({'Server': 'nginx/1.25.3'}, 'nginx'), ({'Server': 'Apache/2.4.58 (Ubuntu)'}, 'Apache'), ({'Server': 'LiteSpeed'}, 'LiteSpeed'),
    ({'Server': 'Microsoft-IIS/10.0'}, 'Microsoft IIS'), ({'X-Powered-By': 'PHP/8.2.12'}, 'PHP'),
    ({'X-Powered-By': 'ASP.NET'}, 'ASP.NET'), ({'X-AspNet-Version': '4.0.30319'}, 'ASP.NET'), ({'X-Powered-By': 'Express'}, 'Express'),
    ({'X-Powered-By': 'Next.js'}, 'Next.js'), ({'X-Generator': 'Drupal 10'}, 'Drupal'),
])
def test_response_headers_name_the_hosting_server_and_language(headers, expected):
    assert expected in names(detect(headers=headers))


def test_a_plain_page_with_no_clues_lists_nothing_and_unrelated_text_does_not_match():
    assert detect() == []
    prose = head('<title>How I moved from WordPress to Shopify</title>') + '<p>cloudflare nginx react vue</p>'
    assert detect(prose, {'Server': 'something-else'}) == []                     # the words alone are not clues


def test_each_match_says_which_clue_found_it_and_versions_are_never_reported():
    found = detect(generator('WordPress 6.5.2'), {'Server': 'nginx/1.25.3', 'X-Powered-By': 'PHP/8.2.12'})
    assert {t['name']: t['evidence'] for t in found} == {'WordPress': 'generator tag', 'nginx': 'Server header', 'PHP': 'X-Powered-By header'}
    assert '6.5' not in str(found) and '1.25' not in str(found) and '8.2' not in str(found)


def test_results_are_grouped_by_category_then_name_and_capped():
    html = generator('WordPress 6') + '<script src="https://cdn.shopify.com/a.js"></script><script src="/_next/static/a.js"></script>'
    found = detect(html, {'Server': 'cloudflare', 'X-Powered-By': 'PHP'})
    assert [(t['category'], t['name']) for t in found] == [
        ('CMS', 'WordPress'), ('E-commerce', 'Shopify'), ('JavaScript framework', 'Next.js'), ('Hosting / CDN', 'Cloudflare'),
        ('Language', 'PHP')]


def test_the_list_is_capped(monkeypatch):
    monkeypatch.setattr(tech_detect, 'MAX_RESULTS', 2)
    found = detect(generator('WordPress 6'), {'Server': 'cloudflare', 'X-Powered-By': 'PHP'})
    assert [t['name'] for t in found] == ['WordPress', 'Cloudflare']             # the first two in category order


def test_headers_are_matched_case_insensitively_and_missing_ones_are_fine():
    assert names(detect(headers={'SERVER': 'CLOUDFLARE'})) == ['Cloudflare']
    assert detect(headers=None) == [] and detect(headers={'Server': None}) == []


def test_odd_input_does_not_crash_it():
    soup = BeautifulSoup('<html></html>', 'html.parser')
    assert tech_detect.detect_technologies(soup, None, None) == []
    assert tech_detect.detect_technologies(soup, b'\xff\xfe\x00bad bytes /wp-content/', {}) == [
        {'name': 'WordPress', 'category': 'CMS', 'evidence': 'wp-content paths'}]
    assert tech_detect.detect_technologies(soup, 'x' * 2_000_000 + '/wp-content/', {}) == []     # beyond the size cap, so ignored


def test_woocommerce_is_listed_with_wordpress_when_both_show():
    html = head('<link href="/wp-content/plugins/woocommerce/a.css">')
    assert names(detect(html)) == ['WordPress', 'WooCommerce']


# ---- how it is used

def test_copy_ready_head_fixes_say_where_they_go_on_a_recognized_platform():
    import fixes
    checks = [{'id': 'viewport', 'status': 'fail', 'label': 'v', 'detail': ''},
              {'id': 'robots', 'status': 'warn', 'label': 'r', 'detail': ''}]
    soup = BeautifulSoup('<html><body><p>Hello and welcome to a small page about what this example site is for.</p></body></html>', 'html.parser')
    fixes.attach_snippets(checks, soup, 'https://x.test/', ['nginx', 'WordPress'])
    assert checks[0]['snippet']['where'].startswith('Inside <head>. In WordPress, set the title') and 'SEO plugin' in checks[0]['snippet']['where']
    assert checks[1]['snippet']['where'].startswith('Save as https://x.test/robots.txt') and 'WordPress' not in checks[1]['snippet']['where']
    plain = [{'id': 'viewport', 'status': 'fail', 'label': 'v', 'detail': ''}]
    fixes.attach_snippets(plain, soup, 'https://x.test/', ['nginx', 'Cloudflare'])    # no platform tip for these
    assert plain[0]['snippet']['where'] == 'Inside <head>'
    fixes.attach_snippets(plain, soup, 'https://x.test/')                             # and none when nothing was detected
    assert plain[0]['snippet']['where'] == 'Inside <head>'


@pytest.mark.parametrize('platform', ['WordPress', 'Shopify', 'Wix', 'Squarespace', 'Webflow', 'Next.js'])
def test_every_platform_tip_is_a_short_plain_sentence_for_a_platform_the_detector_knows(platform):
    import fixes
    assert platform in {rule['name'] for rule in tech_detect.RULES}
    tip = fixes.HEAD_TIPS[platform]
    assert tip.startswith(f'In {platform}') and 20 < len(tip) < 260 and tip.endswith('.')


def test_the_recommendation_prompt_and_payload_carry_the_technology():
    import json
    from types import SimpleNamespace

    import agent
    for phrase in ('"technology"', 'can be wrong', 'in that technology', 'Never name a', 'Never recommend switching technology'):
        assert phrase in agent.RECOMMENDATION_SYSTEM_PROMPT
    seen = {}
    reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps({'recommendations': []}), tool_calls=None))])

    def create(**kw):
        seen.update(kw)
        return reply
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    analysis = {'ttfb': 0.3, 'loadTime': 1.2, 'pageWeight': 1, 'totalWeight': 5, 'requestCount': 4, 'coreWebVitals': {}, 'pagespeed': None,
                'slowResources': [], 'seo': {'score': 1, 'checks': []}, 'geo': {'score': 1, 'checks': []},
                'technology': [{'name': 'WordPress', 'category': 'CMS', 'evidence': 'generator tag'}]}
    original = (agent._get_client, agent._spend_allowed)
    agent._get_client, agent._spend_allowed = (lambda: client), (lambda: True)
    try:
        agent.generate_recommendations('https://x.test/', analysis)
    finally:
        agent._get_client, agent._spend_allowed = original
    sent = json.loads(seen['messages'][1]['content'])
    assert sent['technology'] == [{'name': 'WordPress', 'category': 'CMS'}]          # the clue text is not sent on
    analysis.pop('technology')
    agent._get_client, agent._spend_allowed = (lambda: client), (lambda: True)
    try:
        agent.generate_recommendations('https://x.test/', analysis)
    finally:
        agent._get_client, agent._spend_allowed = original
    assert json.loads(seen['messages'][1]['content'])['technology'] == []             # older results simply have none


def test_the_analyzer_returns_the_technology_and_tailors_the_fixes_with_it(app_ctx, monkeypatch):
    import performance_analyzer as pa
    html = b'<html><head><meta name="generator" content="WordPress 6.5"></head><body><p>' + b'word ' * 30 + b'</p></body></html>'
    monkeypatch.setattr(pa, 'measure_core_web_vitals', lambda url: {'lcp': 1, 'cls': 0, 'inp': 1, 'renderedWordCount': 30, 'accessibility': None})
    monkeypatch.setattr(pa, '_pagespeed_or_error', lambda url: None)
    monkeypatch.setattr(pa, 'run_seo_checks', lambda soup, url: {'score': 1, 'checks': [
        {'id': 'viewport', 'label': 'Mobile viewport', 'status': 'fail', 'detail': 'Missing'}]})
    monkeypatch.setattr(pa, 'run_geo_checks', lambda *a: {'score': 1, 'checks': []})
    response = type('R', (), {'status_code': 200, 'url': 'https://x.test/', 'headers': {'Server': 'cloudflare'},
                              'raise_for_status': lambda self: None})()
    monkeypatch.setattr(pa, '_timed_get', lambda url: (response, html, 0.1, 0.2))
    monkeypatch.setattr(pa, '_blocked_reason', lambda response, soup: None)
    monkeypatch.setattr(pa, '_resource_urls', lambda soup, url: [])
    result = pa._analyze_directly('https://x.test/')
    assert [(t['name'], t['evidence']) for t in result['technology']] == [('WordPress', 'generator tag'), ('Cloudflare', 'Server header')]
    assert 'SEO plugin' in result['seo']['checks'][0]['snippet']['where']


def test_a_detector_failure_never_costs_the_analysis(app_ctx, monkeypatch):
    import performance_analyzer as pa
    monkeypatch.setattr(pa, 'detect_technologies', lambda *a: (_ for _ in ()).throw(RuntimeError('bug')))
    monkeypatch.setattr(pa, 'measure_core_web_vitals', lambda url: {'lcp': 1, 'cls': 0, 'inp': 1, 'renderedWordCount': 3, 'accessibility': None})
    monkeypatch.setattr(pa, '_pagespeed_or_error', lambda url: None)
    monkeypatch.setattr(pa, 'run_seo_checks', lambda soup, url: {'score': 1, 'checks': []})
    monkeypatch.setattr(pa, 'run_geo_checks', lambda *a: {'score': 1, 'checks': []})
    response = type('R', (), {'status_code': 200, 'url': 'https://x.test/', 'headers': {}, 'raise_for_status': lambda self: None})()
    monkeypatch.setattr(pa, '_timed_get', lambda url: (response, b'<html><body>hi</body></html>', 0.1, 0.2))
    monkeypatch.setattr(pa, '_blocked_reason', lambda response, soup: None)
    monkeypatch.setattr(pa, '_resource_urls', lambda soup, url: [])
    assert pa._analyze_directly('https://x.test/')['technology'] == []
