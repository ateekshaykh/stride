"""Whether a site answers the buyer questions: which pages are considered, what Jev is asked, and what is made of it."""
import pytest

import jev
import page_answers
import url_safety

SITE = 'https://acme.example/'
PRICE = 'How much does a speed checker cost per month?'
CACHE = 'How do I set up caching for a slow shop?'
WORDS = ' '.join(['plenty of ordinary words about the product'] * 12)


def page(title='Acme', body=WORDS, links=()):
    anchors = ''.join(f'<a href="{href}">{text}</a>' for href, text in links)
    return f'<title>{title}</title><nav>{anchors}</nav><main><p>{body}</p></main>'.encode()


class Site:
    """Pages served from a table, and a Jev that answers by rule."""

    def __init__(self, pages):
        self.pages, self.fetched, self.asked, self.picks, self.chances = pages, [], [], {}, {}

    def fetch(self, url):
        self.fetched.append(url)
        body = self.pages.get(url)
        if body is None:
            return None
        return body if isinstance(body, tuple) else (url, body)

    def ask(self, state, questions):
        self.asked.append((state, questions))
        answers = {}
        for name, question in questions.items():
            wanted = next(q for q in (PRICE, CACHE) if q in question['instructions'])
            if question['type'] == 'choice':
                choice = self.picks.get(wanted, 'none')
                answers[name] = {'choice': choice, 'probabilities': {choice: 0.9}}
            else:
                answers[name] = {'noul': self.chances.get(wanted, 0.9)}
        return answers


@pytest.fixture
def site(monkeypatch):
    fake = Site({SITE: page(links=[('/pricing', 'Pricing'), ('/guides/caching#top', 'Caching guide'),
                                   ('https://elsewhere.example/x', 'Partner'), ('/brochure.pdf', 'Brochure')]),
                 SITE + 'pricing': page('Pricing'), SITE + 'guides/caching': page('Caching')})
    monkeypatch.setenv('TYPESAFE_API_KEY', 'ts-test')
    monkeypatch.setattr(page_answers, '_fetch', fake.fetch)
    monkeypatch.setattr(jev, 'ask', fake.ask)
    return fake


def test_each_question_is_checked_against_the_page_picked_for_it(site):
    site.picks = {PRICE: '/pricing', CACHE: '/guides/caching'}
    site.chances = {PRICE: 0.95, CACHE: 0.1}
    results = page_answers.check_site(SITE, [PRICE, CACHE])
    assert results == {
        PRICE: {'url': SITE + 'pricing', 'verdict': 'yes', 'model': 'Jev 1.16'},
        CACHE: {'url': SITE + 'guides/caching', 'verdict': 'no', 'model': 'Jev 1.16'}}
    assert len(site.asked) == 3  # one request to pick, one per page


def test_only_the_sites_own_pages_are_offered(site):
    page_answers.check_site(SITE, [PRICE])
    options = site.asked[0][1]['q0']['criteria']
    assert set(options) == {'/', '/pricing', '/guides/caching', 'none'}
    assert options['/pricing'] == 'Link text: Pricing'


def test_questions_that_share_a_page_share_a_request(site):
    site.picks = {PRICE: '/pricing', CACHE: '/pricing'}
    page_answers.check_site(SITE, [PRICE, CACHE])
    assert [set(questions) for _state, questions in site.asked[1:]] == [{'q0', 'q1'}]


def test_the_home_page_is_checked_when_no_page_looks_likelier(site):
    assert page_answers.check_site(SITE, [PRICE])[PRICE]['url'] == SITE
    assert site.fetched.count(SITE) == 1  # not fetched again


def test_a_page_is_read_far_down_and_without_its_menus(site):
    site.pages[SITE] = page(body='word ' * 6000, links=[('/pricing', 'MENUWORD')])
    page_answers.check_site(SITE, [PRICE])
    text = site.asked[1][0]['text']
    assert len(text) == page_answers.MAX_TEXT_CHARS and 'MENUWORD' not in text


@pytest.mark.parametrize(('chance', 'verdict'), [(0.7, 'yes'), (0.69, 'unclear'), (0.31, 'unclear'), (0.3, 'no')])
def test_only_a_sure_answer_says_yes_or_no(site, chance, verdict):
    site.chances = {PRICE: chance}
    assert page_answers.check_site(SITE, [PRICE])[PRICE]['verdict'] == verdict


def test_a_page_with_hardly_any_text_is_not_judged(site):
    site.pages[SITE] = b'<title>App</title><div id="root"></div>'
    assert page_answers.check_site(SITE, [PRICE]) == {PRICE: {'url': SITE, 'verdict': 'unreadable'}}
    assert len(site.asked) == 1


def test_a_page_that_cannot_be_fetched_leaves_its_question_out(site):
    site.picks = {PRICE: '/pricing', CACHE: '/guides/caching'}
    del site.pages[SITE + 'pricing']
    assert set(page_answers.check_site(SITE, [PRICE, CACHE])) == {CACHE}


def test_a_page_that_redirects_to_another_site_is_not_read(site):
    site.picks = {PRICE: '/pricing'}
    site.pages[SITE + 'pricing'] = ('https://elsewhere.example/pricing', page())
    assert page_answers.check_site(SITE, [PRICE]) == {}
    assert len(site.asked) == 1  # its text was never sent


def test_a_home_page_that_redirects_moves_the_site_with_it(site):
    site.pages[SITE] = ('https://new.example/', page(links=[('/pricing', 'Pricing'), (SITE + 'old', 'Old')]))
    page_answers.check_site(SITE, [PRICE])
    assert set(site.asked[0][1]['q0']['criteria']) == {'/', '/pricing', 'none'}


def test_the_sitemap_adds_pages_through_an_index(site):
    def loc(path):
        return f'<loc>https://acme.example{path}</loc>'

    site.pages[SITE + 'sitemap.xml'] = f'<sitemapindex>{loc("/part.xml")}<loc>https://other.example/s.xml</loc></sitemapindex>'.encode()
    site.pages[SITE + 'part.xml'] = f'<urlset>{loc("/faq")}{loc("/logo.png")}<loc><![CDATA[{SITE}help]]></loc></urlset>'.encode()
    page_answers.check_site(SITE, [PRICE])
    assert {'/faq', '/help'} <= set(site.asked[0][1]['q0']['criteria'])
    assert not any('other.example' in url or url.endswith('.png') for url in site.fetched)


def test_a_long_list_of_pages_keeps_the_ones_that_share_words_with_a_question():
    listed = [f'{SITE}post-{n}' for n in range(200)] + [f'{SITE}guides/caching']
    pages = page_answers._shortlist(SITE, {}, listed, [CACHE])
    assert len(pages) == page_answers.MAX_OPTIONS and '/guides/caching' in pages and '/' in pages


def test_a_crowd_of_matching_blog_posts_does_not_push_out_the_pages_in_the_menu():
    linked = {f'{SITE}pricing/': 'Pricing', **{f'{SITE}menu-{n}': '' for n in range(12)}}
    listed = [f'{SITE}blog/cost-of-caching-{n}' for n in range(500)] + [f'{SITE}pricing']
    pages = page_answers._shortlist(SITE, linked, listed, [PRICE, CACHE])
    assert set(linked) <= {url for url, _label in pages.values()}
    assert len(pages) == page_answers.MAX_OPTIONS and '/pricing' not in pages  # /pricing/ and /pricing are one page


def test_nothing_is_fetched_without_a_key(site, monkeypatch):
    monkeypatch.setenv('TYPESAFE_API_KEY', '')
    assert page_answers.check_site(SITE, [PRICE]) == {} and not site.fetched


def test_nothing_is_claimed_when_jev_does_not_answer(site, monkeypatch):
    monkeypatch.setattr(jev, 'ask', lambda state, questions: None)
    assert page_answers.check_site(SITE, [PRICE]) == {}


def test_the_requests_are_ones_jev_accepts(fake_jev, monkeypatch):
    monkeypatch.setattr(page_answers, '_fetch', lambda url: (url, page()) if url == SITE else None)
    fake_jev.answers = {'q0': {'choice': '/', 'probabilities': {'/': 0.9}, 'noul': 0.8}}
    assert page_answers.check_site(SITE, [PRICE])[PRICE]['verdict'] == 'yes'
    picking, checking = [kwargs['json'] for _url, kwargs in fake_jev]
    assert picking['state'] == {'website': 'acme.example'} and picking['questions']['q0']['type'] == 'choice'
    assert set(checking['state']) == {'title', 'text'} and checking['questions']['q0']['type'] == 'noul'


def test_a_private_address_is_never_fetched(internal_server, monkeypatch):
    monkeypatch.delenv('ALLOW_PRIVATE_URLS', raising=False)
    assert url_safety  # the guard is installed by importing it
    assert page_answers._fetch(f'http://127.0.0.1:{internal_server.port}/') is None
    assert internal_server.hits == []


def test_only_so_much_of_a_page_is_read(internal_server, monkeypatch):
    monkeypatch.setenv('ALLOW_PRIVATE_URLS', '1')
    monkeypatch.setattr(page_answers, 'MAX_BYTES', 10)
    assert page_answers._fetch(f'http://127.0.0.1:{internal_server.port}/')[1] == b'<h1>INTERN'
