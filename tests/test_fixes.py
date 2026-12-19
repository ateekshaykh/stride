"""Copy-ready fixes: the snippets offered for checks that did not pass."""
import json
import re

import pytest
from bs4 import BeautifulSoup

import fixes
import geo_checks
import seo_checks

URL = 'https://www.example.com/blog/post'
PAGE = """<html lang="en"><head><title>Hi</title>
<meta property="og:site_name" content="Example Co"><meta property="og:image" content="/img/logo.png">
</head><body><nav><a href="/">Home</a> <a href="/pricing">Pricing</a> <a href="/pricing#faq">Pricing again</a>
<a href="https://other.test/x">Elsewhere</a> <a href="/about">About us</a></nav>
<article><h1>How we speed up pages</h1>
<p>We measure real browsers and fix the slowest resources first, which is how most sites get faster in a week.</p></article>
</body></html>"""


def soup_of(html=PAGE):
    return BeautifulSoup(html, 'html.parser')


def snippet(check_id, status='fail', detail='', html=PAGE):
    return fixes.snippet_for({'id': check_id, 'status': status, 'detail': detail}, soup_of(html), URL)


def test_a_passing_check_gets_no_snippet():
    for check_id in ('title', 'meta_description', 'structured_data', 'llms_txt', 'robots'):
        assert snippet(check_id, 'pass') is None


def test_checks_without_a_generated_fix_get_none():
    for check_id in ('headings', 'image_alt', 'links', 'https', 'author', 'dates', 'js_rendering'):
        assert snippet(check_id) is None


def test_title_is_built_from_the_page_and_kept_within_the_limits():
    code = snippet('title', 'warn')['code']
    title = re.fullmatch(r'<title>(.*)</title>', code).group(1)
    assert title.startswith('Hi') and 'Example Co' in title  # too short a title gets the site name added
    long_title = '<title>' + 'word ' * 40 + '</title>'
    cut = re.fullmatch(r'<title>(.*)</title>', snippet('title', 'warn', html=long_title)['code']).group(1)
    assert len(cut) <= 60 and not cut.endswith(' ')


def test_a_missing_title_falls_back_to_the_heading():
    html = '<body><h1>Plans &amp; pricing for teams of every size</h1></body>'
    assert '<title>Plans &amp; pricing for teams of every size</title>' in snippet('title', html=html)['code']


def test_meta_description_comes_from_the_first_real_paragraph_and_is_escaped():
    html = ('<body><p>Hi</p><p>We say "quotes" &amp; <b>tags</b> in a sentence that is long enough to count as a '
            'summary.</p></body>')
    code = snippet('meta_description', html=html)['code']
    assert code.startswith('<meta name="description" content="') and '"quotes"' not in code
    assert '&quot;quotes&quot; &amp; tags' in code


def test_meta_description_is_cut_at_a_word_boundary():
    html = '<body><p>' + 'wordy ' * 80 + '</p></body>'
    content = re.search(r'content="(.*)"', snippet('meta_description', html=html)['code']).group(1)
    assert len(content) <= 155 and content.endswith('wordy')


def test_no_text_means_no_description_suggestion():
    assert snippet('meta_description', html='<body><img src="x"></body>') is None


def test_canonical_is_offered_only_when_it_is_missing_not_when_it_points_elsewhere():
    assert snippet('canonical', 'warn', 'No canonical link found.')['code'] == f'<link rel="canonical" href="{URL}">'
    assert snippet('canonical', 'warn', 'Points to a different URL: https://x.test/') is None


def test_viewport_snippet_is_the_standard_tag():
    assert snippet('viewport')['code'] == '<meta name="viewport" content="width=device-width, initial-scale=1">'


def test_robots_and_sitemap_snippets_use_the_sites_own_origin():
    robots = snippet('robots', 'warn')['code']
    assert 'Sitemap: https://www.example.com/sitemap.xml' in robots and 'Allow: /' in robots
    sitemap = snippet('sitemap', 'warn')
    assert sitemap['language'] == 'xml' and f'<loc>{URL}</loc>' in sitemap['code']


def test_the_sitemap_escapes_the_address():
    tag = fixes.snippet_for({'id': 'sitemap', 'status': 'warn', 'detail': ''}, soup_of(), 'https://a.test/?x=1&y=<2>')
    assert '<loc>https://a.test/?x=1&amp;y=&lt;2&gt;</loc>' in tag['code']


def test_ai_crawler_rules_name_exactly_the_blocked_crawlers():
    tag = snippet('ai_crawlers', detail='Blocked by robots.txt: GPTBot, ClaudeBot.')
    assert 'User-agent: GPTBot\nAllow: /' in tag['code'] and 'User-agent: ClaudeBot\nAllow: /' in tag['code']
    assert 'PerplexityBot' not in tag['code']
    assert snippet('ai_crawlers', detail='something unexpected') is None


def test_ai_crawler_rules_ignore_the_training_crawler_note_that_follows():
    detail = 'Blocked by robots.txt: PerplexityBot, Bingbot. Training crawlers blocked (a choice, not scored): GPTBot.'
    code = snippet('ai_crawlers', detail=detail)['code']
    assert 'User-agent: PerplexityBot' in code and 'User-agent: Bingbot' in code and 'GPTBot' not in code


def test_llms_txt_lists_the_sites_own_pages_once_each():
    code = snippet('llms_txt', 'warn')['code']
    assert code.startswith('# Example Co\n\n> We measure real browsers')
    assert '- [Pricing](https://www.example.com/pricing)' in code
    assert code.count('/pricing') == 1 and 'other.test' not in code
    assert code.endswith('\n') and snippet('llms_txt', 'warn')['where'].endswith('/llms.txt')


def test_structured_data_is_valid_json_ld_with_an_article_when_the_page_is_one():
    code = snippet('structured_data')['code']
    blocks = re.findall(r'<script type="application/ld\+json">\n(.*?)\n</script>', code, re.S)
    documents = [json.loads(block) for block in blocks]
    assert [d['@type'] for d in documents] == ['Organization', 'Article']
    organization, article = documents
    assert organization['name'] == 'Example Co' and organization['url'] == 'https://www.example.com'
    assert organization['logo'] == 'https://www.example.com/img/logo.png'
    assert article['headline'] == 'How we speed up pages' and article['mainEntityOfPage'] == URL


def test_structured_data_on_a_plain_page_is_just_the_organization():
    code = snippet('structured_data', html='<body><p>Short.</p></body>')['code']
    documents = [json.loads(b) for b in re.findall(r'ld\+json">\n(.*?)\n</script>', code, re.S)]
    assert [d['@type'] for d in documents] == ['Organization']


def test_a_hostile_page_cannot_break_out_of_the_script_tag_or_a_title():
    html = ('<head><title></title><meta property="og:site_name" content="</script><script>alert(1)</script>"></head>'
            '<body><h1>&lt;/title&gt;&lt;script&gt;alert(1)&lt;/script&gt;</h1></body>')
    code = snippet('structured_data', html=html)['code']
    assert code.count('</script>') == 1  # only the closing tag the snippet itself wrote
    title = snippet('title', html=html)['code']
    assert '<script>' not in title and title.count('</title>') == 1


def test_attach_snippets_adds_them_only_where_there_is_one_and_survives_a_bug(monkeypatch):
    checks = [{'id': 'viewport', 'label': 'v', 'status': 'fail', 'detail': ''},
              {'id': 'title', 'label': 't', 'status': 'pass', 'detail': ''}]
    fixes.attach_snippets(checks, soup_of(), URL)
    assert 'snippet' in checks[0] and 'snippet' not in checks[1]

    def boom(*args):
        raise RuntimeError('bug')
    monkeypatch.setattr(fixes, 'snippet_for', boom)
    other = [{'id': 'viewport', 'label': 'v', 'status': 'fail', 'detail': ''}]
    assert fixes.attach_snippets(other, soup_of(), URL) == other and 'snippet' not in other[0]


@pytest.mark.parametrize('runner', ['seo', 'geo'])
def test_the_real_checks_produce_ids_the_generator_understands(runner, monkeypatch):
    """If a check id or detail wording changes, this fails instead of silently dropping its fix."""
    monkeypatch.setattr(seo_checks, '_fetch_text', lambda url: None)
    monkeypatch.setattr(geo_checks, '_fetch_text', lambda url: None)
    monkeypatch.setattr(seo_checks, '_check_links', lambda soup, url: seo_checks._check('links', 'Link health', 'pass', 'x'))
    bare = BeautifulSoup('<html><body><p>Hello and welcome to a small page that explains what this example site is all about.</p></body></html>', 'html.parser')
    result = seo_checks.run_seo_checks(bare, URL) if runner == 'seo' else geo_checks.run_geo_checks(bare, URL, {}, 10)
    fixes.attach_snippets(result['checks'], bare, URL)
    offered = {c['id'] for c in result['checks'] if 'snippet' in c}
    expected = {'seo': {'title', 'meta_description', 'canonical', 'viewport', 'robots', 'sitemap'},
                'geo': {'llms_txt', 'structured_data'}}[runner]
    assert expected <= offered, expected - offered


def json_ld_types(page_type, html):
    fix = fixes.snippet_for({'id': 'structured_data', 'status': 'fail', 'detail': ''}, soup_of(html), URL, page_type)
    documents = [json.loads(b) for b in re.findall(r'ld\+json">\n(.*?)\n</script>', fix['code'], re.S)]
    return [d['@type'] for d in documents], fix['where']


CARDS = '<body><h1>Acme Kettle</h1><article><p>A card.</p></article></body>'


@pytest.mark.parametrize(('page_type', 'types'), [
    (None, ['Organization', 'Article']), ('article', ['Organization', 'Article']),
    ('documentation', ['Organization', 'Article']), ('homepage', ['Organization']), ('listing', ['Organization']),
    ('product', ['Organization', 'Product']), ('local_business', ['LocalBusiness']),
])
def test_structured_data_suits_the_kind_of_page(page_type, types):
    assert json_ld_types(page_type, CARDS)[0] == types


def test_an_article_is_suggested_for_one_without_the_tags_and_a_business_is_told_what_to_add():
    assert json_ld_types('article', '<body><p>Short.</p></body>')[0] == ['Organization', 'Article']
    assert 'opening hours' in json_ld_types('local_business', CARDS)[1]
    assert json_ld_types('local_business', CARDS)[1].startswith('Inside <head>')   # platform tips still apply
