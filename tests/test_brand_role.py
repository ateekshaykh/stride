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


# ---- the other names in an answer


def names_reply(*picks):
    return {f'name{i}': {'choice': role, 'probabilities': {role: chance}} for i, (role, chance) in enumerate(picks)}


def test_every_name_is_asked_about_in_one_request(fake_jev):
    fake_jev.answers = names_reply(('recommended', 0.9), ('criticised', 0.7), ('mentioned', 0.69))
    judged = brand_role.judge_names('y' * 20_000, ['Globex', 'Initech', 'Hooli'])
    assert judged == {'roles': {'Globex': 'recommended', 'Initech': 'criticised', 'Hooli': 'unclear'}, 'model': 'Jev 1.16'}
    [(_url, sent)] = fake_jev
    state, questions = sent['json']['state'], sent['json']['questions']
    assert state['names'] == ['Globex', 'Initech', 'Hooli'] and len(state['answer']) == brand_role.MAX_ANSWER_CHARS
    assert '`names[1]`' in questions['name1']['instructions']
    assert set(questions['name1']['criteria']) == {'recommended', 'mentioned', 'criticised'}


def test_a_name_with_no_usable_reply_is_left_out(fake_jev):
    fake_jev.answers = names_reply(('recommended', 0.9), ('different', 0.9))
    assert brand_role.judge_names('text', ['Globex', 'Initech', 'Hooli'])['roles'] == {'Globex': 'recommended'}
    fake_jev.answers = {}
    assert brand_role.judge_names('text', ['Globex']) is None


def test_the_number_of_names_in_a_request_is_capped(fake_jev):
    fake_jev.answers = names_reply(('recommended', 0.9))
    brand_role.judge_names('text', [f'Name {i}' for i in range(brand_role.MAX_NAMES + 5)])
    assert len(fake_jev[0][1]['json']['questions']) == brand_role.MAX_NAMES


def test_no_names_means_no_request(fake_jev):
    assert brand_role.judge_names('text', []) is None and not fake_jev
