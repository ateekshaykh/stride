"""The content checks: what is sent about a page, which questions are asked, how answers become advice, and the
direct-answer check that shares the same request (falling back to a word count whenever Jev cannot answer)."""
import pytest
import requests
from bs4 import BeautifulSoup

import content_checks
import geo_checks
import jev
from seo_checks import PASS, WARN

# 35 words: the word count alone passes the direct-answer check, so a different result can only come from Jev.
PARAGRAPH = 'word ' * 35
FILLER = ' '.join(['filler'] * 60)
PAGE = (f'<html><head><title>Joe\'s Plumbing</title><meta name="description" content="We fix leaks."></head><body>'
        f'<nav>Menu link</nav><main><h1>Plumbing in Pune</h1><p>{PARAGRAPH}</p><p>{FILLER}</p></main>'
        f'<script>var secret = 1;</script><footer>Footer text</footer></body></html>')


def soup(html=PAGE):
    return BeautifulSoup(html, 'html.parser')


def noul(value):
    return {'type': 'noul', 'noul': value}


def answers(**values):
    return {name: noul(value) for name, value in values.items()}


def by_id(group):
    return {check['id']: check for check in group['checks']}


def test_the_page_is_described_without_its_address_scripts_or_menus():
    state = content_checks.page_state(soup())
    assert state['title'] == "Joe's Plumbing"
    assert state['meta_description'] == 'We fix leaks.'
    assert state['headings'] == ['Plumbing in Pune']
    assert 'filler' in state['text']
    assert 'secret' not in state['text'] and 'Menu link' not in state['text'] and 'Footer text' not in state['text']
    assert set(state) == {'title', 'meta_description', 'headings', 'text'}


def test_the_direct_answer_is_asked_about_the_title_and_opening_only():
    assert content_checks.opening_state(soup()) == {'title': "Joe's Plumbing",
                                                    'opening_paragraphs': [PARAGRAPH.strip(), FILLER]}


def test_only_so_much_of_a_long_page_is_sent():
    page = soup(f'<title>T</title><main><p>{"long " * 5000}</p></main>')
    assert len(content_checks.page_state(page)['text']) == content_checks.MAX_TEXT_CHARS
    assert len(content_checks.opening_state(page)['opening_paragraphs'][0]) == content_checks.MAX_FIELD_CHARS


def sent(calls):
    return [set(kwargs['json']['questions']) for _url, kwargs in calls]


def test_the_direct_answer_goes_on_its_own_and_the_content_questions_together(fake_jev):
    content_checks.judge_page(soup())
    assert sent(fake_jev) == [{'direct_answer'}, {'page_type', 'title', 'description_matches', 'description_reason',
                                                  'specific', 'claims', 'audience'}]


def test_nothing_is_asked_about_a_title_or_description_that_is_not_there(fake_jev):
    content_checks.judge_page(soup(f'<main><p>{FILLER}</p></main>'))
    assert sent(fake_jev)[1] == {'page_type', 'specific', 'claims', 'audience'}


def test_a_page_with_little_text_is_only_asked_for_its_opening(fake_jev):
    content_checks.judge_page(soup(f'<title>T</title><main><p>{PARAGRAPH}</p></main>'))
    assert sent(fake_jev) == [{'direct_answer'}]


def test_an_empty_page_is_not_sent_at_all(fake_jev):
    assert content_checks.judge_page(soup('<p>short</p>')) == (None, None)
    assert not fake_jev


def test_the_scored_check_is_still_answered_when_the_cap_is_reached_halfway(fake_jev, monkeypatch):
    allowed = [True, False]
    monkeypatch.setattr(jev, 'spend_ok', lambda: allowed.pop(0))
    fake_jev.answers = answers(direct_answer=0.9)
    assert content_checks.judge_page(soup()) == (0.9, None)


@pytest.mark.parametrize(('chance', 'status'), [(0.95, PASS), (0.7, PASS), (0.3, WARN), (0.02, WARN)])
def test_a_sure_answer_passes_or_warns_and_never_fails(chance, status):
    check = by_id(content_checks.content_group(answers(specific=chance)))['content_specific']
    assert check['status'] == status
    assert f'{round(chance * 100)}% likely' in check['detail']
    assert ('Replace general statements' in check['detail']) is (status == WARN)


@pytest.mark.parametrize(('chance', 'status'), [(0.9, WARN), (0.1, PASS)])
def test_unbacked_claims_are_the_bad_answer(chance, status):
    assert by_id(content_checks.content_group(answers(claims=chance)))['content_claims']['status'] == status


@pytest.mark.parametrize('chance', [0.31, 0.5, 0.69])
def test_an_unsure_answer_is_left_out(chance):
    assert content_checks.content_group(answers(specific=chance)) is None


@pytest.mark.parametrize(('option', 'chance', 'expected'), [
    ('article', 0.9, 'article'), ('article', 0.5, None), ('other', 0.9, None), ('poem', 0.9, None),
])
def test_the_page_type_is_only_named_when_jev_is_sure(option, chance, expected):
    reply = {'page_type': {'choice': option, 'probabilities': {option: chance}}, 'specific': noul(0.9)}
    assert content_checks.content_group(reply)['pageType'] == expected


def test_the_detail_names_the_model_that_judged(monkeypatch):
    monkeypatch.delenv('JEV_MODEL', raising=False)
    assert 'AI judgment (Jev 1.16)' in content_checks.content_group(answers(specific=0.9))['checks'][0]['detail']


def test_every_content_check_has_its_own_id():
    ids = [check[0] for check in content_checks.CHECKS]
    assert len(set(ids)) == len(ids) and all(i.startswith('content_') for i in ids)


def direct_answer(html=PAGE):
    probability, _group = content_checks.judge_page(soup(html))
    return geo_checks._check_direct_answer(soup(html), probability)


@pytest.mark.parametrize(('chance', 'status'), [(0.97, PASS), (0.7, PASS), (0.5, WARN), (0.3, 'fail'), (0.02, 'fail')])
def test_the_probability_decides_the_direct_answer_status(fake_jev, chance, status):
    fake_jev.answers = answers(direct_answer=chance)
    result = direct_answer()
    assert result['status'] == status
    assert f'{round(chance * 100)}% likely' in result['detail']


@pytest.mark.parametrize('broken', [requests.ConnectionError(), {}, {'direct_answer': noul(7)}])
def test_an_unusable_reply_falls_back_to_the_word_count(fake_jev, broken):
    if isinstance(broken, Exception):
        fake_jev.reply = broken
    else:
        fake_jev.answers = broken
    result = direct_answer()
    assert result['status'] == PASS and '(heuristic)' in result['detail']


def test_without_a_key_there_is_no_group_and_the_words_are_counted():
    assert not jev.is_configured()
    assert content_checks.judge_page(soup()) == (None, None)
    assert '(heuristic)' in direct_answer()['detail']


@pytest.mark.parametrize(('chance', 'scored'), [(0.6, None), (0.69, None), (0.7, 'homepage'), (0.95, 'homepage')])
def test_the_page_type_changes_the_scored_checks_only_when_jev_is_surer(chance, scored):
    reply = {'page_type': {'choice': 'homepage', 'probabilities': {'homepage': chance}}}
    group = content_checks.content_group(reply)
    assert group['pageType'] == 'homepage' and group.get('scoredType') == scored
