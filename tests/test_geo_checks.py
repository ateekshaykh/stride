import itertools
import json
from datetime import UTC, datetime, timedelta

import pytest
from bs4 import BeautifulSoup

import geo_checks
from geo_checks import FAIL, PASS, WARN

URL = 'https://news.example/story'
ORIGIN = 'https://news.example'


def soup(html):
    return BeautifulSoup(html, 'html.parser')


def status(check):
    return check['status']


def words(n, word='word'):
    return ' '.join([word] * n)


def days_ago(n):
    return (datetime.now(UTC) - timedelta(days=n)).isoformat()


def ld(data):
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


@pytest.fixture
def site(monkeypatch):
    pages = {}
    monkeypatch.setattr(geo_checks, '_fetch_text', lambda url: pages.get(url))
    return pages


# ---- llms.txt

def test_llms_txt_found(site):
    site[f'{ORIGIN}/llms.txt'] = '# Site\n> Guidance for models'
    assert status(geo_checks._check_llms_txt(URL)) == PASS


@pytest.mark.parametrize('body', [None, '<!DOCTYPE html><html>Not found</html>', '  <html><body>soft 404</body>'])
def test_llms_txt_missing_or_a_soft_404_page(site, body):
    if body is not None:
        site[f'{ORIGIN}/llms.txt'] = body
    assert status(geo_checks._check_llms_txt(URL)) == WARN


# ---- AI crawler access

ALL_BOTS = geo_checks.AI_CRAWLERS


def block(*bots):
    return ''.join(f'User-agent: {bot}\nDisallow: /\n\n' for bot in bots)


def test_no_robots_means_unrestricted(site):
    assert status(geo_checks._check_ai_crawlers(URL)) == PASS


def test_crawlers_allowed(site):
    site[f'{ORIGIN}/robots.txt'] = 'User-agent: *\nDisallow: /admin/'
    check = geo_checks._check_ai_crawlers(URL)
    assert status(check) == PASS and 'allowed' in check['detail'] and 'Training' not in check['detail']


def test_all_ai_crawlers_blocked_fails(site):
    site[f'{ORIGIN}/robots.txt'] = block(*ALL_BOTS)
    check = geo_checks._check_ai_crawlers(URL)
    assert status(check) == FAIL
    assert all(bot in check['detail'] for bot in ALL_BOTS)


def test_some_ai_search_crawlers_blocked_warns_and_names_them(site):
    site[f'{ORIGIN}/robots.txt'] = block('PerplexityBot', 'Bingbot')
    check = geo_checks._check_ai_crawlers(URL)
    assert status(check) == WARN
    assert 'PerplexityBot' in check['detail'] and 'Bingbot' in check['detail'] and 'OAI-SearchBot' not in check['detail']


def test_a_blocked_user_triggered_crawler_warns(site):
    site[f'{ORIGIN}/robots.txt'] = block('ChatGPT-User')
    check = geo_checks._check_ai_crawlers(URL)
    assert status(check) == WARN and 'ChatGPT-User' in check['detail']


def test_every_search_crawler_blocked_fails_even_if_the_rest_are_allowed(site):
    site[f'{ORIGIN}/robots.txt'] = block(*geo_checks.AI_BOT_TIERS['search'])
    check = geo_checks._check_ai_crawlers(URL)
    assert status(check) == FAIL and 'GPTBot' not in check['detail']


def test_blocking_only_training_crawlers_is_a_choice_not_a_problem(site):
    site[f'{ORIGIN}/robots.txt'] = block(*geo_checks.AI_BOT_TIERS['training'])
    check = geo_checks._check_ai_crawlers(URL)
    assert status(check) == PASS
    assert 'a choice, not scored' in check['detail'] and 'GPTBot' in check['detail'] and 'ClaudeBot' in check['detail']
    assert 'Blocked by robots.txt' not in check['detail']


def test_the_crawler_tiers_cover_27_distinct_bots_and_do_not_overlap():
    tiers = geo_checks.AI_BOT_TIERS
    assert set(tiers) == {'search', 'user', 'training'}
    assert len(geo_checks.AI_CRAWLERS) == len(set(geo_checks.AI_CRAWLERS)) == 27
    assert {'OAI-SearchBot', 'Claude-SearchBot', 'PerplexityBot'} <= set(tiers['search'])
    assert {'GPTBot', 'ClaudeBot', 'CCBot', 'Google-Extended'} <= set(tiers['training'])


def test_wildcard_block_covers_every_ai_crawler(site):
    site[f'{ORIGIN}/robots.txt'] = 'User-agent: *\nDisallow: /'
    assert status(geo_checks._check_ai_crawlers(URL)) == FAIL


# ---- JSON-LD

def test_json_ld_plain_graph_and_list_shapes():
    html = (ld({'@type': 'Article'})
            + ld({'@graph': [{'@type': 'Organization'}, {'@type': 'WebSite'}]})
            + ld([{'@type': 'Product'}, {'@type': 'FAQPage'}]))
    nodes, invalid = geo_checks._json_ld_nodes(soup(html))
    types = sorted(t for node in nodes for t in geo_checks._node_types(node))
    assert invalid == 0
    assert types == ['Article', 'FAQPage', 'Organization', 'Product', 'WebSite']


def test_invalid_json_ld_is_counted_not_fatal():
    html = '<script type="application/ld+json">{ not json </script>' + ld({'@type': 'Article'})
    nodes, invalid = geo_checks._json_ld_nodes(soup(html))
    assert invalid == 1 and len(nodes) == 1


def test_node_types_accepts_string_or_list():
    assert geo_checks._node_types({'@type': 'Article'}) == ['Article']
    assert geo_checks._node_types({'@type': ['Article', 'NewsArticle', 5]}) == ['Article', 'NewsArticle']
    assert geo_checks._node_types({}) == []


def test_structured_data_found_types_are_listed_sorted():
    nodes = [{'@type': 'Product'}, {'@type': ['Article', 'Thing']}]
    check = geo_checks._check_structured_data(nodes, 0)
    assert status(check) == PASS and check['detail'] == 'Found: Article, Product.'


def test_structured_data_without_a_target_type_warns():
    assert status(geo_checks._check_structured_data([{'@type': 'WebSite'}], 0)) == WARN


@pytest.mark.parametrize('invalid,fragment', [(0, 'No JSON-LD'), (2, '2 JSON-LD block(s)')])
def test_no_structured_data_fails(invalid, fragment):
    check = geo_checks._check_structured_data([], invalid)
    assert status(check) == FAIL and fragment in check['detail']


# ---- direct answer

def test_direct_answer_pass_for_a_20_to_60_word_paragraph():
    assert status(geo_checks._check_direct_answer(soup(f'<main><p>{words(35)}</p></main>'))) == PASS


@pytest.mark.parametrize('count', [10, 19, 61, 200])
def test_direct_answer_warns_when_paragraphs_are_too_short_or_long(count):
    assert status(geo_checks._check_direct_answer(soup(f'<p>{words(count)}</p>'))) == WARN


def test_direct_answer_fails_without_substantial_paragraphs():
    assert status(geo_checks._check_direct_answer(soup(f'<p>{words(9)}</p><p>short</p>'))) == FAIL
    assert status(geo_checks._check_direct_answer(soup('<div>no paragraphs</div>'))) == FAIL


def test_direct_answer_only_considers_the_first_three_substantial_paragraphs():
    html = ''.join(f'<p>{words(80)}</p>' for _ in range(3)) + f'<p>{words(30)}</p>'
    assert status(geo_checks._check_direct_answer(soup(html))) == WARN


def test_direct_answer_prefers_the_main_content_area():
    html = f'<body><p>{words(30)}</p><main><p>{words(80)}</p></main></body>'
    assert status(geo_checks._check_direct_answer(soup(html))) == WARN


# ---- Q&A structure

@pytest.mark.parametrize('headings,expected', [
    (['What is a widget?', 'How does it work'], PASS),
    (['Why buy?', 'Pricing'], WARN),
    (['Is it safe', 'Can I return it', 'Where to buy'], PASS),
    (['Overview', 'Features'], WARN),
    (['Whatever'], WARN),                      # starts with "what" but not as a whole word
])
def test_qa_structure(headings, expected):
    html = ''.join(f'<h2>{h}</h2>' for h in headings)
    assert status(geo_checks._check_qa_structure(soup(html))) == expected


def test_qa_structure_ignores_h1_and_counts_h2_to_h4():
    html = '<h1>What is this?</h1><h3>Why?</h3><h4>How?</h4>'
    check = geo_checks._check_qa_structure(soup(html))
    assert status(check) == PASS and '2 question-style' in check['detail']


def fold_out(question, answer='Yes.'):
    return f'<details><summary>{question}</summary><p>{answer}</p></details>'


@pytest.mark.parametrize('html', [
    fold_out('Is it free?') + fold_out('Can I cancel?'),
    '<dl><dt>Is it free?</dt><dd>Yes.</dd><dt>Can I cancel?</dt><dd>Any time.</dd></dl>',
    '<h2>Is it free?</h2>' + fold_out('Can I cancel?'),
])
def test_qa_structure_counts_questions_in_faq_fold_outs_and_lists(html):
    check = geo_checks._check_qa_structure(soup(html))
    assert status(check) == PASS and check['detail'] == '2 questions in headings and FAQ fold-outs.'


@pytest.mark.parametrize('html', [
    fold_out('More details') + fold_out('Read more'),                                  # asks nothing
    fold_out('Is it free?', '') + fold_out('Can I cancel?', ''),                       # nothing inside
    '<dl><dt>Is it free?</dt><dt>Can I cancel?</dt></dl>',                             # no definitions
    '<nav>' + fold_out('Need help?') + fold_out('Why us?') + '</nav>',                 # a menu
    fold_out('Is it free?') + fold_out('Is it free?'),                                 # the same one twice
    '<h3>Is it free?</h3>' + fold_out('Is it free?'),                                  # and again as a heading
    '<details><summary><b>01</b><h3>Is it free?</h3></summary><p>Yes.</p></details>',  # a heading inside a fold-out
])
def test_qa_structure_needs_two_different_questions_with_answers(html):
    assert status(geo_checks._check_qa_structure(soup(html))) == WARN


# ---- author

@pytest.mark.parametrize('html', [
    '<meta name="author" content="Jane Doe">',
    '<a rel="author" href="/jane">Jane</a>',
    '<span itemprop="author">Jane</span>',
    '<div class="post-byline">By Jane</div>',
    '<p class="Author-name">Jane</p>',
])
def test_author_signals(html):
    assert status(geo_checks._check_author(soup(html), [])) == PASS


def test_author_from_json_ld():
    assert status(geo_checks._check_author(soup('<p>x</p>'), [{'author': {'name': 'Jane'}}])) == PASS


@pytest.mark.parametrize('html', ['<p>no byline</p>', '<meta name="author" content="  ">'])
def test_no_author_warns(html):
    assert status(geo_checks._check_author(soup(html), [{'headline': 'x'}])) == WARN


# ---- dates

@pytest.mark.parametrize('value', [
    '2024-03-05', '2024-03-05T10:20:30Z', '2024-03-05T10:20:30+02:00', '2024-03-05T10:20:30',
    'Tue, 05 Mar 2024 10:20:30 GMT', ' 2024-03-05 ',
])
def test_parse_date_accepts_common_formats(value):
    parsed = geo_checks._parse_date(value)
    assert parsed is not None and parsed.tzinfo is not None and parsed.year == 2024


@pytest.mark.parametrize('value', [None, '', '   ', 'yesterday', 'not-a-date', '2024-13-45'])
def test_parse_date_rejects_garbage(value):
    assert geo_checks._parse_date(value) is None


def test_naive_dates_are_treated_as_utc():
    assert geo_checks._parse_date('2024-03-05T10:20:30').utcoffset() == timedelta(0)


def test_page_dates_from_meta_time_tags_and_json_ld():
    html = (f'<meta property="article:published_time" content="{days_ago(10)}">'
            f'<meta itemprop="dateModified" content="{days_ago(5)}">'
            f'<meta name="date" content="{days_ago(3)}">'
            f'<time datetime="{days_ago(2)}">recently</time>'
            '<meta name="description" content="2024-01-01 is not a date field">')
    nodes = [{'datePublished': days_ago(20), 'dateModified': days_ago(1)}]
    assert len(geo_checks._page_dates(soup(html), nodes)) == 6


def test_page_dates_drop_unparseable_and_future_dates():
    future = (datetime.now(UTC) + timedelta(days=30)).isoformat()
    html = f'<meta name="date" content="garbage"><meta name="date" content="{future}"><time datetime="{days_ago(1)}"></time>'
    assert len(geo_checks._page_dates(soup(html), [])) == 1


def test_dates_check():
    assert status(geo_checks._check_dates([datetime.now(UTC)], None)) == PASS
    plain = geo_checks._check_dates([], None)
    with_header = geo_checks._check_dates([], 'Tue, 05 Mar 2024 10:20:30 GMT')
    assert status(plain) == WARN and 'Last-Modified' not in plain['detail']
    assert status(with_header) == WARN and 'Last-Modified' in with_header['detail']


@pytest.mark.parametrize('age,expected', [(10, PASS), (365, PASS), (366, WARN), (730, WARN), (731, FAIL), (3000, FAIL)])
def test_freshness_thresholds(age, expected):
    newest = datetime.now(UTC) - timedelta(days=age)
    check = geo_checks._check_freshness([newest], None)
    assert status(check) == expected and f'{age} days old' in check['detail']


def test_freshness_uses_the_newest_date():
    dates = [datetime.now(UTC) - timedelta(days=d) for d in (900, 20, 400)]
    assert status(geo_checks._check_freshness(dates, None)) == PASS


def test_freshness_falls_back_to_last_modified_header():
    recent = (datetime.now(UTC) - timedelta(days=5)).strftime('%a, %d %b %Y %H:%M:%S GMT')
    assert status(geo_checks._check_freshness([], recent)) == PASS


def test_freshness_without_any_date():
    assert status(geo_checks._check_freshness([], None)) == WARN
    assert status(geo_checks._check_freshness([], 'garbage')) == WARN


# ---- citations

def links(*hrefs):
    return soup(''.join(f'<a href="{h}">x</a>' for h in hrefs))


def test_external_references_pass_with_two_or_more():
    assert status(geo_checks._check_citations(links('https://a.org/1', 'https://b.org/2'), URL)) == PASS


def test_internal_relative_and_non_web_links_do_not_count():
    html = links('/about', 'https://news.example/other', 'https://www.news.example/x', 'mailto:a@b.c', '#top')
    check = geo_checks._check_citations(html, URL)
    assert status(check) == WARN and '0 links' in check['detail']


def test_www_prefix_is_ignored_when_comparing_hosts():
    page_url = 'https://www.news.example/story'
    assert status(geo_checks._check_citations(links('https://news.example/a', 'https://www.news.example/b'), page_url)) == WARN


def test_duplicate_external_links_count_once():
    check = geo_checks._check_citations(links('https://a.org/1', 'https://a.org/1'), URL)
    assert status(check) == WARN and '1 link to another' not in check['detail'] and '1 link to other' in check['detail']


def counted(*hrefs, page=URL):
    return len(geo_checks.reference_links(links(*hrefs), page))


@pytest.mark.parametrize('href', [
    'https://twitter.com/acme', 'https://www.linkedin.com/company/acme', 'https://github.com/acme',
    'https://www.youtube.com/@acme', 'https://fosstodon.org/@acme', 'https://medium.com/@acme',
    'https://www.facebook.com/sharer/sharer.php?u=https://news.example/story', 'https://twitter.com/intent/tweet?url=x',
    'https://www.reddit.com/submit?url=https://news.example/story', 'https://www.addtoany.com/add_to/email',
    'https://apps.apple.com/app/id1', 'https://play.google.com/store/apps/details?id=a',
])
def test_a_profile_a_share_button_or_an_app_store_is_not_a_reference(href):
    assert counted(href) == 0


@pytest.mark.parametrize('href', [
    'https://www.youtube.com/watch?v=abc', 'https://youtu.be/abc', 'https://twitter.com/acme/status/123',
    'https://github.com/acme/tool', 'https://medium.com/@acme/a-study-1a2b', 'https://www.linkedin.com/pulse/a-study',
    'https://www.reddit.com/r/seo/comments/abc/title/', 'https://www.facebook.com/acme/posts/123', '//who.int/report',
])
def test_a_particular_post_or_video_or_repository_is(href):
    assert counted(href) == 1


@pytest.mark.parametrize(('page', 'href'), [
    ('https://docs.acme.com/a', 'https://blog.acme.com/b'), ('https://acme.com/', 'https://acme.co.uk/b'),
    ('https://www.acme.co.in/', 'https://acme.com/b'), ('https://acme.com/', 'https://acme.blog/b'),
    ('https://www.google.com/', 'https://blog.google/b'),
])
def test_the_sites_own_other_addresses_are_not_references(page, href):
    assert counted(href, page=page) == 0


@pytest.mark.parametrize(('page', 'href'), [
    ('https://alice.github.io/', 'https://bob.github.io/post'), ('https://alice.substack.com/', 'https://bob.substack.com/p'),
    ('https://www.gov.uk/', 'https://www.cdc.gov/flu'), ('https://acme.co.uk/', 'https://other.co.uk/'),
])
def test_neighbors_under_a_shared_ending_are_other_sites(page, href):
    assert counted(href, page=page) == 1


@pytest.mark.parametrize('href', ['http://127.0.0.1:5000/', 'http://localhost:8000/x', 'http://[::1]/', 'https://10.0.0.1/a'])
def test_a_local_or_numeric_address_is_not_a_reference(href):
    assert counted(href) == 0


@pytest.mark.parametrize('around', ['nav', 'header', 'footer', 'aside'])
def test_links_in_the_menus_and_footer_do_not_count(around):
    page = soup(f'<{around}><a href="https://a.org/1">a</a><a href="https://b.org/2">b</a></{around}>'
                '<main><a href="https://c.org/3">c</a></main>')
    assert geo_checks.reference_links(page, URL) == {'https://c.org/3'}


@pytest.mark.parametrize('page_type', ['homepage', 'product', 'service', 'listing', 'local_business'])
def test_references_are_not_expected_of_a_page_that_is_not_an_article(site, page_type):
    bare = f'<main><h1>Acme</h1><p>{words(35)}</p></main>'
    result = geo_checks.run_geo_checks(soup(bare), URL, {}, rendered_words=40, page_type=page_type)
    assert 'citations' not in [c['id'] for c in result['checks']] and 'External references' in result['notScored']['labels']
    for known_as in (None, 'article', 'documentation'):
        kept = geo_checks.run_geo_checks(soup(bare), URL, {}, rendered_words=40, page_type=known_as)
        assert 'citations' in [c['id'] for c in kept['checks']]


# ---- JavaScript rendering

def test_raw_word_count_ignores_scripts_styles_and_noscript_without_changing_the_page():
    page = soup(f'<body><p>{words(10)}</p><script>{words(50)}</script><style>{words(50)}</style>'
                f'<noscript>{words(50)}</noscript></body>')
    assert geo_checks._raw_word_count(page) == 10
    assert page.find('script') is not None  # the original soup is untouched for later checks


def test_js_rendering_without_a_headless_render():
    short = geo_checks._check_js_rendering(soup(f'<p>{words(20)}</p>'), None)
    assert status(short) == WARN and 'headless render unavailable' in short['detail']
    assert status(geo_checks._check_js_rendering(soup(f'<p>{words(80)}</p>'), None)) == PASS


@pytest.mark.parametrize('raw,rendered,expected', [
    (50, 99, PASS),        # under 100 rendered words: too small a page to judge
    (10, 99, PASS),
    (800, 1000, PASS),     # at least 80% of the content is in the raw HTML
    (799, 1000, WARN),
    (500, 1000, WARN),     # between half and 80%
    (499, 1000, FAIL),     # under half is built by JavaScript
    (27, 133, FAIL),       # example.com-sized page that only really exists after scripts run
])
def test_js_rendering_thresholds(raw, rendered, expected):
    check = geo_checks._check_js_rendering(soup(f'<p>{words(raw)}</p>'), rendered)
    assert status(check) == expected


def test_js_rendering_detail_names_both_counts():
    check = geo_checks._check_js_rendering(soup(f'<p>{words(100)}</p>'), 1000)
    assert '100 words in raw HTML vs 1000 after JavaScript runs' in check['detail']
    assert 'AI crawlers' in check['detail']


# ---- the whole run

GOOD = (f'<html><head><meta name="author" content="Jane"><meta property="article:published_time" content="{days_ago(30)}">'
        + ld({'@type': 'Article'}) + '</head><body><main>'
        f'<h1>Guide</h1><h2>What is it?</h2><h2>How does it work?</h2><p>{words(35)}</p>'
        '<a href="https://a.org/1">a</a><a href="https://b.org/2">b</a></main></body></html>')


def test_perfect_page_scores_100(site):
    site[f'{ORIGIN}/llms.txt'] = '# llms'
    result = geo_checks.run_geo_checks(soup(GOOD), URL, {}, rendered_words=60)
    assert result['score'] == 100
    assert [c['id'] for c in result['checks']] == [
        'llms_txt', 'ai_crawlers', 'structured_data', 'direct_answer', 'qa_structure',
        'author', 'dates', 'freshness', 'citations', 'js_rendering']


def test_missing_llms_txt_is_a_warning_that_costs_about_one_point(site):
    result = geo_checks.run_geo_checks(soup(GOOD), URL, {}, rendered_words=60)
    assert result['score'] == 99                                   # it was 95 when every check counted the same
    llms = next(c for c in result['checks'] if c['id'] == 'llms_txt')
    assert llms['status'] == WARN and 'counts for little' in llms['detail']


def test_the_weights_only_lighten_llms_txt_and_leave_every_other_check_at_full_value():
    assert geo_checks.CHECK_WEIGHTS == {'llms_txt': 0.25}
    check = lambda i, s: {'id': i, 'status': s}   # noqa: E731
    # one failed ordinary check out of two costs half the score; the same failure on llms.txt costs a fifth of that
    assert geo_checks.weighted_score([check('a', PASS), check('b', FAIL)]) == 50
    assert geo_checks.weighted_score([check('a', PASS), check('llms_txt', FAIL)]) == 80
    assert geo_checks.weighted_score([check('llms_txt', WARN), check('a', PASS)]) == 90
    assert geo_checks.weighted_score([check('llms_txt', PASS), check('a', PASS)]) == 100


def test_last_modified_header_feeds_the_date_checks(site):
    recent = (datetime.now(UTC) - timedelta(days=3)).strftime('%a, %d %b %Y %H:%M:%S GMT')
    result = geo_checks.run_geo_checks(soup('<p>x</p>'), URL, {'Last-Modified': recent}, rendered_words=None)
    by_id = {c['id']: c for c in result['checks']}
    assert by_id['freshness']['status'] == PASS
    assert 'Last-Modified' in by_id['dates']['detail']


def test_bare_page_scores_low(site):
    result = geo_checks.run_geo_checks(soup('<html></html>'), URL, {}, rendered_words=None)
    assert result['score'] < 50


# ---- which checks a kind of page is expected to pass

PLAIN = (f'<html><body><main><h1>Acme</h1><p>{words(35)}</p>'
         '<a href="https://a.org/1">a</a><a href="https://b.org/2">b</a></main></body></html>')   # no author, no date
OTHER_KINDS = ['homepage', 'product', 'service', 'listing', 'local_business']


def scored(html, page_type=None):
    return geo_checks.run_geo_checks(soup(html), URL, {}, rendered_words=40, page_type=page_type)


def ids(result):
    return {check['id'] for check in result['checks']}


@pytest.mark.parametrize('page_type', [None, 'article', 'other'])
def test_an_article_or_a_page_of_unknown_kind_is_checked_for_everything(site, page_type):
    result = scored(PLAIN, page_type)
    assert len(result['checks']) == 10 and set(result) == {'score', 'checks'}


@pytest.mark.parametrize('page_type', OTHER_KINDS)
def test_a_missing_author_or_date_does_not_count_against_other_kinds_of_page(site, page_type):
    everything, result = scored(PLAIN), scored(PLAIN, page_type)
    assert ids(everything) - ids(result) == {'author', 'dates', 'freshness'}  # PLAIN has its references
    assert result['score'] > everything['score']
    assert result['notScored'] == {'pageType': page_type,
                                   'labels': ['Author attribution', 'Publish/update dates', 'Content freshness']}


def test_documentation_is_only_let_off_the_author(site):
    assert ids(scored(PLAIN)) - ids(scored(PLAIN, 'documentation')) == {'author'}


def test_what_a_page_does_have_still_counts(site):
    result = scored(GOOD, 'homepage')
    assert {'author', 'dates', 'freshness'} <= ids(result) and 'notScored' not in result


def test_a_warning_stays_when_leaving_it_out_would_lower_the_score():
    check = lambda i, s: {'id': i, 'status': s}   # noqa: E731
    weak = [check('a', FAIL), check('b', FAIL), check('c', PASS), check('author', WARN)]
    assert geo_checks._leave_out_unexpected(weak, 'homepage') == (weak, [])
    # leaving out the failed freshness check first lifts the page far enough for the warning to go too
    mixed = [check('a', PASS), check('b', FAIL), check('author', WARN), check('freshness', FAIL)]
    kept, left_out = geo_checks._leave_out_unexpected(mixed, 'homepage')
    assert [c['id'] for c in kept] == ['a', 'b'] and [c['id'] for c in left_out] == ['author', 'freshness']


@pytest.mark.parametrize('page_type', ['documentation', *OTHER_KINDS])
def test_knowing_the_kind_never_lowers_a_score(page_type):
    every = [PASS, WARN, FAIL]
    for a, b, author, dates, fresh in itertools.product(every, repeat=5):
        checks = [{'id': i, 'status': s} for i, s in
                  (('a', a), ('llms_txt', b), ('author', author), ('dates', dates), ('freshness', fresh))]
        kept, _ = geo_checks._leave_out_unexpected(checks, page_type)
        assert geo_checks.weighted_score(kept) >= geo_checks.weighted_score(checks)


@pytest.mark.parametrize('schema', ['LocalBusiness', 'Restaurant', 'SoftwareApplication'])
def test_the_schema_suggested_for_a_place_or_an_app_passes(schema):
    assert status(geo_checks._check_structured_data([{'@type': schema}], 0)) == PASS
