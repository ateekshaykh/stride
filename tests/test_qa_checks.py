"""The "Questions are answered" advice: which headings are asked about, what is made of the answers, and that no score
depends on it."""
import pytest
from bs4 import BeautifulSoup

import geo_checks
import qa_checks
from seo_checks import PASS, WARN


def soup(html):
    return BeautifulSoup(html, 'html.parser')


def faq(*headings):
    return soup(''.join(f'<h2>{heading}</h2><p>Some text about it.</p>' for heading in headings))


def reply(*pairs):
    answers = {}
    for i, (real, answered) in enumerate(pairs):
        answers[f'real{i}'], answers[f'answered{i}'] = {'noul': real}, {'noul': answered}
    return answers


YES, NO, MAYBE = (0.9, 0.9), (0.1, 0.9), (0.5, 0.9)
EMPTY = (0.9, 0.1)  # a real question with nothing under it that answers it


# ---- which headings

def test_a_headings_text_runs_through_its_subsections():
    page = soup('<h2>How to treat flu</h2><p>Some things help.</p><h3>Do</h3><ul><li>Rest</li></ul>'
                '<h2>When to see a doctor?</h2><p>If it gets worse.</p>')
    # "Do" starts like a question, so it is asked about too; saying it is not one is Jev's job
    assert qa_checks.sections(page) == [{'heading': 'When to see a doctor?', 'text': 'If it gets worse.'},
                                        {'heading': 'How to treat flu', 'text': 'Some things help. Do Rest'},
                                        {'heading': 'Do', 'text': 'Rest'}]


def test_fold_outs_and_definition_lists_are_questions_too():
    page = soup('<details><summary>Can I cancel?</summary><p>Yes, any time.</p></details>'
                '<dl><dt>Is it free?</dt><dd>For one user.</dd><dt>Plan name</dt><dd>Solo</dd></dl>'
                '<details><summary>More</summary><p>Extra.</p></details>')
    assert qa_checks.sections(page) == [{'heading': 'Can I cancel?', 'text': 'Yes, any time.'},
                                        {'heading': 'Is it free?', 'text': 'For one user.'}]


@pytest.mark.parametrize('heading', ['Need a VPN for your team?', 'Looking for a plumber?', 'Ready to start?',
                                     'Want to see a demo?', 'Have questions?', 'Got a question?', 'Still not sure?'])
def test_a_pitch_to_the_visitor_is_not_asked_about(heading):
    assert qa_checks.sections(faq(heading)) == []


def test_headings_that_ask_nothing_have_no_text_or_sit_in_a_menu_are_left_out():
    page = soup('<nav><h2>How it works?</h2><p>x</p></nav><h2>Pricing</h2><p>x</p><h2>Why us?</h2><h2>Our team</h2>')
    assert qa_checks.sections(page) == []


def test_only_so_many_are_asked_about_those_with_a_question_mark_first():
    page = faq(*(f'How to do thing {n}' for n in range(12)), 'Is it free?')
    found = qa_checks.sections(page)
    assert len(found) == qa_checks.MAX_HEADINGS and found[0]['heading'] == 'Is it free?'


def test_the_text_sent_is_capped():
    page = soup(f'<h2>Why?</h2><p>{"word " * 500}</p>')
    assert len(qa_checks.sections(page)[0]['text']) == qa_checks.TEXT_CHARS


# ---- what is said

def test_every_heading_is_judged_in_one_request(fake_jev):
    fake_jev.answers = reply(YES, YES)
    qa_checks.advice_check(faq('Is it free?', 'Can I cancel?'))
    [(_url, sent)] = fake_jev
    assert [s['heading'] for s in sent['json']['state']['sections']] == ['Is it free?', 'Can I cancel?']
    assert set(sent['json']['questions']) == {'real0', 'answered0', 'real1', 'answered1'}
    assert '`sections[1].heading`' in sent['json']['questions']['real1']['instructions']


def test_two_answered_questions_pass(fake_jev):
    fake_jev.answers = reply(YES, YES, NO)
    check = qa_checks.advice_check(faq('Is it free?', 'Can I cancel?', 'Why wait?'))
    assert (check['id'], check['status']) == ('content_answers', PASS)
    assert check['detail'] == 'AI judgment (Jev 1.16): 2 of 3 question-like headings are real questions answered right below.'


def test_whatever_passes_the_advice_from_fold_outs_passes_the_scored_check_too(fake_jev):
    fake_jev.answers = reply(YES, YES)
    folded = soup('<details><summary>Is it free?</summary><p>Yes.</p></details>'
                  '<details><summary>Can I cancel?</summary><p>Any time.</p></details>')
    assert qa_checks.advice_check(folded)['status'] == PASS
    assert geo_checks._check_qa_structure(folded)['status'] == PASS


def test_a_heading_inside_a_fold_out_is_asked_about_once():
    page = soup('<details><summary><span>01</span><h3>Is it free?</h3></summary><p>Yes.</p></details>')
    assert qa_checks.sections(page) == [{'heading': 'Is it free?', 'text': 'Yes.'}]


def test_a_question_with_no_answer_is_named(fake_jev):
    fake_jev.answers = reply(YES, YES, EMPTY)
    check = qa_checks.advice_check(faq('Is it free?', 'Can I cancel?', 'Where is my data?'))
    assert check['status'] == WARN and 'Nothing under "Where is my data?" answers what it asks.' in check['detail']


def test_only_a_few_are_named(fake_jev):
    fake_jev.answers = reply(*[EMPTY] * 5)
    assert 'and 2 more' in qa_checks.advice_check(faq(*(f'Why {n}?' for n in range(5))))['detail']


def test_headings_that_are_not_questions_are_warned_about_and_the_scored_check_explained(fake_jev):
    fake_jev.answers = reply(YES, NO)
    check = qa_checks.advice_check(faq('Is it free?', 'Which is the right fit for you?'))
    assert check['status'] == WARN and '1 of 2 question-like headings is a real question' in check['detail']
    assert 'how headings are worded' in check['detail']


@pytest.mark.parametrize('pairs', [(MAYBE, MAYBE), (YES, MAYBE)])
def test_nothing_is_said_when_the_unsure_ones_would_decide_it(fake_jev, pairs):
    fake_jev.answers = reply(*pairs)
    assert qa_checks.advice_check(faq('Is it free?', 'Can I cancel?')) is None


@pytest.mark.parametrize('answers', [{}, None])
def test_nothing_is_said_without_a_usable_reply(fake_jev, answers):
    fake_jev.answers = answers
    assert qa_checks.advice_check(faq('Is it free?')) is None


def test_a_page_with_no_question_headings_asks_nothing(fake_jev):
    assert qa_checks.advice_check(faq('Pricing', 'Our team')) is None and not fake_jev


def test_without_a_key_nothing_is_asked_or_said(monkeypatch):
    monkeypatch.setenv('TYPESAFE_API_KEY', '')
    assert qa_checks.advice_check(faq('Is it free?', 'Can I cancel?')) is None


# ---- and no score depends on it

def test_the_scored_check_still_counts_headings_whatever_jev_would_say(fake_jev):
    fake_jev.answers = reply(NO, NO)
    check = geo_checks._check_qa_structure(faq('Is it free?', 'Can I cancel?'))
    assert check['status'] == PASS and check['detail'] == '2 question-style headings.' and not fake_jev
