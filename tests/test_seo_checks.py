import pytest
from bs4 import BeautifulSoup

import geo_checks
import seo_checks
from seo_checks import FAIL, PASS, WARN

URL = 'https://shop.example/products/'


def soup(html):
    return BeautifulSoup(html, 'html.parser')


def status(check):
    return check['status']


@pytest.fixture
def site(monkeypatch):
    """Serves fake text for URLs fetched by the checks; anything else is a 404 (None)."""
    pages = {}

    def fetch(url):
        return pages.get(url)

    monkeypatch.setattr(seo_checks, '_fetch_text', fetch)
    monkeypatch.setattr(geo_checks, '_fetch_text', fetch)  # geo imported the name directly
    return pages


# ---- HTTPS

def test_https():
    assert status(seo_checks._check_https('https://a.example/')) == PASS
    assert status(seo_checks._check_https('http://a.example/')) == FAIL


# ---- title

@pytest.mark.parametrize('length,expected', [
    (0, FAIL), (1, WARN), (29, WARN), (30, PASS), (45, PASS), (60, PASS), (61, WARN), (116, WARN),
])
def test_title_length_boundaries(length, expected):
    html = f'<title>{"x" * length}</title>' if length else '<title>   </title>'
    assert status(seo_checks._check_title(soup(html))) == expected


def test_missing_title_tag():
    check = seo_checks._check_title(soup('<body>no head</body>'))
    assert status(check) == FAIL and 'Missing' in check['detail']


def test_title_detail_reports_length_and_target():
    check = seo_checks._check_title(soup('<title>Short</title>'))
    assert '5 characters' in check['detail'] and '30-60' in check['detail']


# ---- meta description

@pytest.mark.parametrize('length,expected', [(0, FAIL), (69, WARN), (70, PASS), (160, PASS), (161, WARN)])
def test_meta_description_length_boundaries(length, expected):
    html = f'<meta name="description" content="{"y" * length}">'
    assert status(seo_checks._check_meta_description(soup(html))) == expected


def test_meta_description_missing_tag():
    assert status(seo_checks._check_meta_description(soup('<head></head>'))) == FAIL


# ---- canonical

@pytest.mark.parametrize('href,expected', [
    ('https://shop.example/products/', PASS),
    ('https://shop.example/products', PASS),       # trailing slash difference is ignored
    ('/products/', PASS),                          # relative canonical resolves against the page
    ('https://other.example/products/', WARN),
    ('', WARN),
])
def test_canonical(href, expected):
    check = seo_checks._check_canonical(soup(f'<link rel="canonical" href="{href}">'), URL)
    assert status(check) == expected


def test_canonical_to_other_url_names_it():
    check = seo_checks._check_canonical(soup('<link rel="canonical" href="https://other.example/x">'), URL)
    assert 'https://other.example/x' in check['detail']


def test_canonical_missing():
    assert status(seo_checks._check_canonical(soup('<head></head>'), URL)) == WARN


# ---- headings

@pytest.mark.parametrize('html,expected,fragment', [
    ('<p>none</p>', FAIL, 'No <h1>'),
    ('<h1>a</h1><h1>b</h1>', WARN, '2 <h1>'),
    ('<h1>a</h1><h3>skipped</h3>', WARN, 'h1 to h3'),
    ('<h1>a</h1><h2>b</h2><h4>c</h4>', WARN, 'h2 to h4'),
    ('<h1>a</h1><h2>b</h2><h3>c</h3><h2>d</h2>', PASS, 'no skipped'),
    ('<h1>only</h1>', PASS, 'Single'),
])
def test_headings(html, expected, fragment):
    check = seo_checks._check_headings(soup(html))
    assert status(check) == expected and fragment in check['detail']


def test_heading_levels_may_go_back_up_without_warning():
    assert status(seo_checks._check_headings(soup('<h1>a</h1><h2>b</h2><h3>c</h3><h2>d</h2>'))) == PASS


# ---- images

def images(total, missing, empty_alt=0):
    tags = ['<img src="a.png">'] * missing
    tags += ['<img src="b.png" alt="">'] * empty_alt      # decorative: an empty alt is intentional
    tags += ['<img src="c.png" alt="described">'] * (total - missing - empty_alt)
    return soup(''.join(tags))


@pytest.mark.parametrize('total,missing,expected', [
    (0, 0, PASS),
    (10, 0, PASS),
    (10, 2, WARN),      # exactly 80% coverage
    (10, 3, FAIL),      # 70% coverage
    (144, 72, FAIL),
])
def test_image_alt_coverage(total, missing, expected):
    assert status(seo_checks._check_image_alts(images(total, missing))) == expected


def test_empty_alt_counts_as_present():
    assert status(seo_checks._check_image_alts(images(5, 0, empty_alt=3))) == PASS


def test_image_alt_detail():
    assert '7/10' in seo_checks._check_image_alts(images(10, 3))['detail']


# ---- viewport

@pytest.mark.parametrize('content,expected', [
    ('width=device-width, initial-scale=1', PASS), ('width=1024', FAIL), ('', FAIL),
])
def test_viewport(content, expected):
    html = f'<meta name="viewport" content="{content}">'
    assert status(seo_checks._check_viewport(soup(html))) == expected


def test_viewport_missing():
    assert status(seo_checks._check_viewport(soup('<head></head>'))) == FAIL


# ---- robots.txt and sitemap

@pytest.mark.parametrize('robots,blocks', [
    ('User-agent: *\nDisallow: /', True),
    ('User-agent: *\nDisallow:/', True),
    ('user-agent: *\ndisallow: /   # block everything', True),
    ('User-agent: *\nDisallow: /private/', False),
    ('User-agent: *\nDisallow:', False),
    ('User-agent: Googlebot\nDisallow: /', False),               # a rule for one bot is not a site-wide block
    ('User-agent: Googlebot\nDisallow: /\n\nUser-agent: *\nAllow: /', False),
    ('User-agent: Googlebot\nUser-agent: *\nDisallow: /', True),    # the wildcard shares the group's rules
    ('User-agent: *\nUser-agent: Googlebot\nDisallow: /', True),    # ...whichever order the agents are listed
    ('User-agent: *\nAllow: /\n\nUser-agent: Googlebot\nDisallow: /', False),
    ('User-agent: Googlebot\nDisallow: /private\nUser-agent: *\nAllow: /', False),
    ('', False),
])
def test_blocks_all_crawlers(robots, blocks):
    assert seo_checks._blocks_all_crawlers(robots) is blocks


SITEMAP = '<?xml version="1.0"?><urlset><url><loc>https://shop.example/</loc></url></urlset>'


def test_robots_missing_and_no_sitemap(site):
    robots, sitemap = seo_checks._check_robots_and_sitemap(URL)
    assert (status(robots), status(sitemap)) == (WARN, WARN)


def test_robots_present_with_default_sitemap(site):
    site['https://shop.example/robots.txt'] = 'User-agent: *\nDisallow: /cart/'
    site['https://shop.example/sitemap.xml'] = SITEMAP
    robots, sitemap = seo_checks._check_robots_and_sitemap(URL)
    assert (status(robots), status(sitemap)) == (PASS, PASS)
    assert 'https://shop.example/sitemap.xml' in sitemap['detail']


def test_robots_disallowing_everything_fails(site):
    site['https://shop.example/robots.txt'] = 'User-agent: *\nDisallow: /'
    assert status(seo_checks._check_robots_and_sitemap(URL)[0]) == FAIL


def test_sitemap_declared_in_robots_is_used(site):
    site['https://shop.example/robots.txt'] = 'User-agent: *\nAllow: /\nSitemap: https://cdn.example/maps/main.xml'
    site['https://cdn.example/maps/main.xml'] = '<sitemapindex></sitemapindex>'
    sitemap = seo_checks._check_robots_and_sitemap(URL)[1]
    assert status(sitemap) == PASS and 'cdn.example/maps/main.xml' in sitemap['detail']


def test_sitemap_that_is_not_xml_is_rejected(site):
    site['https://shop.example/sitemap.xml'] = '<html>Not found, but with a 200 status</html>'
    assert status(seo_checks._check_robots_and_sitemap(URL)[1]) == WARN


@pytest.mark.parametrize('code,text,expected', [(200, 'ok', 'ok'), (404, 'nope', None), (500, 'err', None)])
def test_fetch_text_only_accepts_200(monkeypatch, code, text, expected):
    from types import SimpleNamespace
    monkeypatch.setattr(seo_checks.requests, 'get', lambda *a, **k: SimpleNamespace(status_code=code, text=text))
    assert seo_checks._fetch_text('https://x.test/') == expected


def test_fetch_text_returns_none_on_network_errors(monkeypatch):
    def failing(*a, **k):
        raise seo_checks.requests.ConnectionError('down')
    monkeypatch.setattr(seo_checks.requests, 'get', failing)
    assert seo_checks._fetch_text('https://x.test/') is None


# ---- link collection (the per-link verdict is tested in test_seo_links.py)

@pytest.fixture
def link_verdicts(monkeypatch):
    checked = []
    broken = set()

    def verdict(url):
        checked.append(url)
        return url in broken

    monkeypatch.setattr(seo_checks, '_link_is_broken', verdict)
    return checked, broken


def test_no_links(link_verdicts):
    check = seo_checks._check_links(soup('<p>nothing</p>'), URL)
    assert status(check) == PASS and 'No links' in check['detail']


def test_link_collection_skips_non_web_links_and_resolves_relative_ones(link_verdicts):
    checked, _ = link_verdicts
    html = ('<a href="#top">x</a><a href="mailto:a@b.c">x</a><a href="tel:123">x</a>'
            '<a href="javascript:void(0)">x</a><a href="">x</a><a>no href</a>'
            '<a href="/about">a</a><a href="item?id=2">b</a><a href="https://other.example/p">c</a>'
            '<a href="/about">duplicate</a><a href="ftp://files.example/x">ftp</a>')
    seo_checks._check_links(soup(html), URL)
    assert checked == ['https://shop.example/about', 'https://shop.example/products/item?id=2',
                       'https://other.example/p']


def test_only_the_first_25_links_are_checked(link_verdicts):
    checked, _ = link_verdicts
    html = ''.join(f'<a href="/p{i}">x</a>' for i in range(40))
    check = seo_checks._check_links(soup(html), URL)
    assert len(checked) == 25
    assert '25 of 40 links checked' in check['detail']


def test_broken_links_fail_and_at_most_five_are_listed(link_verdicts):
    _, broken = link_verdicts
    html = ''.join(f'<a href="/p{i}">x</a>' for i in range(10))
    broken.update(f'https://shop.example/p{i}' for i in range(8))
    check = seo_checks._check_links(soup(html), URL)
    assert status(check) == FAIL
    assert '8 broken' in check['detail']
    assert check['detail'].count('https://shop.example/p') == 5


def test_all_links_healthy(link_verdicts):
    check = seo_checks._check_links(soup('<a href="/a">a</a>'), URL)
    assert status(check) == PASS and 'none broken' in check['detail']


# ---- the whole run

GOOD_PAGE = ('<html><head><title>' + 'T' * 40 + '</title><meta name="description" content="' + 'd' * 100 + '">'
             '<link rel="canonical" href="https://shop.example/products/">'
             '<meta name="viewport" content="width=device-width"></head>'
             '<body><h1>Hello</h1><img src="a.png" alt="a"></body></html>')


def test_perfect_page_scores_100(site, link_verdicts):
    site['https://shop.example/robots.txt'] = 'User-agent: *\nAllow: /'
    site['https://shop.example/sitemap.xml'] = SITEMAP
    result = seo_checks.run_seo_checks(soup(GOOD_PAGE), URL)
    assert result['score'] == 100
    assert [c['id'] for c in result['checks']] == [
        'https', 'title', 'meta_description', 'canonical', 'headings', 'image_alt', 'viewport',
        'robots', 'sitemap', 'links']


def test_score_weights_pass_warn_fail(site, link_verdicts):
    # No robots.txt and no sitemap are warnings; everything else here passes.
    result = seo_checks.run_seo_checks(soup(GOOD_PAGE), URL)
    # 8 passes + 2 warnings of 10 checks = (8 + 1) / 10
    assert result['score'] == 90


def test_empty_page_scores_low(site, link_verdicts):
    result = seo_checks.run_seo_checks(soup('<html></html>'), 'http://shop.example/')
    statuses = {c['id']: c['status'] for c in result['checks']}
    assert statuses['https'] == FAIL and statuses['title'] == FAIL and statuses['headings'] == FAIL
    assert result['score'] < 40
