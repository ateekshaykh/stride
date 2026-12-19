"""How an answer treats a brand: what Jev is asked, and what is made of its reply."""
import pytest

import brand_role


def reply(role, chance=0.9):
    return {'role': {'choice': role, 'probabilities': {role: chance}}}


def judge(about='Web analytics', names=(), answer='Acme is a fine choice.'):
    return brand_role.judge('Acme', 'acme.example', about, list(names), answer)


@pytest.mark.parametrize('role', ['recommended', 'mentioned', 'criticised', 'different'])
def test_a_sure_answer_is_passed_on_with_the_model_that_gave_it(fake_jev, role):
    fake_jev.answers = reply(role)
    assert judge() == {'role': role, 'model': 'Jev 1.16'}


@pytest.mark.parametrize(('chance', 'role'), [(0.7, 'criticised'), (0.69, 'unclear')])
def test_less_than_sure_is_unclear(fake_jev, chance, role):
    fake_jev.answers = reply('criticised', chance)
    assert judge()['role'] == role


def test_jev_is_told_which_company_is_meant(fake_jev):
    fake_jev.answers = reply('recommended')
    judge(about='x' * 900, names=['Acme Analytics'], answer='y' * 20_000)
    [(_url, sent)] = fake_jev
    state, question = sent['json']['state'], sent['json']['questions']['role']
    assert (state['brand'], state['website'], state['other_names']) == ('Acme', 'acme.example', ['Acme Analytics'])
    assert len(state['what_the_brand_does']) == brand_role.MAX_ABOUT_CHARS
    assert len(state['answer']) == brand_role.MAX_ANSWER_CHARS
    assert question['type'] == 'choice' and set(question['criteria']) == set(brand_role.OPTIONS)


def test_what_is_not_known_is_left_out(fake_jev):
    fake_jev.answers = reply('recommended')
    judge(about='', names=[])
    assert set(fake_jev[0][1]['json']['state']) == {'brand', 'website', 'answer'}


@pytest.mark.parametrize('broken', [{}, reply('something else'), {'role': {'choice': 'recommended'}}])
def test_an_unusable_reply_says_nothing(fake_jev, broken):
    fake_jev.answers = broken
    assert judge() is None


def test_nothing_is_said_without_a_key(monkeypatch):
    monkeypatch.setenv('TYPESAFE_API_KEY', '')
    assert judge() is None
