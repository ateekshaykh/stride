"""AI-visibility tracking: blind questions, kept receipts, honest scores."""
import json
import sqlite3
from datetime import timedelta
from types import SimpleNamespace

import pytest
import requests

import agent
import visibility
import visibility_ai

PASSWORD = 'correct horse battery'
SITE = 'https://example.com/'
QUESTIONS = ['What is the best tool for checking website speed?', 'How can a small shop get found by AI assistants?']


# ---- matching

@pytest.mark.parametrize('text,found', [
    ('We recommend Acme for this.', True), ('ACME is popular', True), ('Try acme.', True),
    ('Visit Acmeville today', False), ('The bacme library', False), ('Nothing here', False),
    ('See example.com for more', True), ('Go to notexample.community', False),
])
def test_a_brand_is_named_only_as_a_whole_word_in_any_case(text, found):
    assert visibility.mentions(text, ['Acme', 'example.com']) is found


def test_names_with_punctuation_are_matched_literally():
    assert visibility.mentions('We like C++ Tools (beta).', ['C++ Tools'])
    assert not visibility.mentions('We like CXX Tools', ['C++ Tools'])


def test_a_citation_counts_for_the_brands_domain_and_its_subdomains_only():
    sources = [{'url': 'https://www.example.com/a'}, {'url': 'https://other.org/'}]
    assert visibility.cites(sources, 'example.com')
    assert visibility.cites([{'url': 'https://docs.example.com/x'}], 'example.com')
    assert not visibility.cites([{'url': 'https://notexample.com/'}, {'url': 'https://example.com.evil.org/'}], 'example.com')
    assert not visibility.cites([], 'example.com')


# ---- setting a brand up

def payload(**changes):
    return {'name': 'Acme', 'url': SITE, 'aliases': ['Acme Analyzer'], 'questions': QUESTIONS, **changes}


def test_adding_listing_changing_and_removing_a_brand(app_ctx, client, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
    created = client.post('/visibility', json=payload())
    assert created.status_code == 201
    brand_id = created.get_json()['id']
    listing = client.get('/visibility').get_json()
    assert listing['enabled'] and listing['available'] and listing['maxQuestions'] == 5
    [brand] = listing['brands']
    assert (brand['name'], brand['domain'], brand['aliases'], brand['questions']) == ('Acme', 'example.com', ['Acme Analyzer'], QUESTIONS)
    assert brand['latest'] is None and brand['history'] == [] and brand['enabled'] and not brand['running']
    changed = client.put(f'/visibility/{brand_id}', json=payload(questions=['Which tool is best for slow websites?'], enabled=False))
    assert changed.status_code == 200
    [brand] = client.get('/visibility').get_json()['brands']
    assert brand['questions'] == ['Which tool is best for slow websites?'] and brand['enabled'] is False
    assert client.delete(f'/visibility/{brand_id}').status_code == 200
    assert app_ctx.VisibilityBrand.query.count() == 0 and app_ctx.VisibilityQuestion.query.count() == 0


@pytest.mark.parametrize('question', [
    'Is Acme any good for checking speed?',            # the name
    'What do people think of acme analyzer lately?',   # an alias, any case
    'Is example.com a trustworthy website to use?',    # the domain
])
def test_a_question_that_mentions_the_brand_is_refused(app_ctx, client, question):
    response = client.post('/visibility', json=payload(questions=[question]))
    assert response.status_code == 400 and 'mentions your brand' in response.get_json()['error']
    assert app_ctx.VisibilityBrand.query.count() == 0


@pytest.mark.parametrize('changes,message', [
    ({'name': 'A'}, '2 to 100'),
    ({'url': 'example.com'}, 'starting with http'),
    ({'url': 'http://169.254.169.254/'}, ''),
    ({'questions': []}, 'between 1 and 5'),
    ({'questions': [f'What is the best tool number {i}?' for i in range(6)]}, 'between 1 and 5'),
    ({'questions': ['short?']}, '10 to 300'),
    ({'questions': 'not a list'}, 'must be lists'),
    ({'aliases': ['x']}, '10 other names'),
])
def test_bad_input_is_refused(app_ctx, client, changes, message):
    response = client.post('/visibility', json=payload(**changes))
    assert response.status_code == 400 and message in response.get_json()['error']
    assert app_ctx.VisibilityBrand.query.count() == 0


def test_brand_limit_and_switching_the_feature_off(app_ctx, client, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'VISIBILITY_MAX_BRANDS', 1)
    assert client.post('/visibility', json=payload()).status_code == 201
    over = client.post('/visibility', json=payload(name='Beta', url='https://python.org/'))
    assert over.status_code == 400 and 'up to 1 brands' in over.get_json()['error']
    monkeypatch.setattr(app_ctx.config, 'VISIBILITY_MAX_BRANDS', 0)
    assert client.post('/visibility', json=payload()).status_code == 404
    assert client.get('/visibility').get_json()['enabled'] is False


def test_one_account_cannot_touch_anothers_brand(app_ctx):
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    app_ctx.create_user('bob@example.com', PASSWORD)
    brand = make_brand(app_ctx, user_id=alice.id)
    bob = app_ctx.app.test_client()
    bob.post('/login', data={'email': 'bob@example.com', 'password': PASSWORD})
    assert bob.get('/visibility').get_json()['brands'] == []
    assert bob.put(f'/visibility/{brand}', json=payload()).status_code == 404
    assert bob.delete(f'/visibility/{brand}').status_code == 404
    assert bob.post(f'/visibility/{brand}/run').status_code == 404
    assert app_ctx.app.test_client().get('/visibility').status_code == 401


# ---- a run

def make_brand(app_ctx, name='Acme', url=SITE, aliases='Acme Analyzer', questions=QUESTIONS, user_id=None, enabled=True):
    brand = app_ctx.VisibilityBrand(user_id=user_id, name=name, url=url, domain=visibility.domain_of(url),
                                    aliases=aliases, enabled=enabled)
    app_ctx.db.session.add(brand)
    app_ctx.db.session.flush()
    app_ctx.db.session.add_all([app_ctx.VisibilityQuestion(brand_id=brand.id, user_id=user_id, text=q) for q in questions])
    app_ctx.db.session.commit()
    return brand.id


@pytest.fixture
def assistant(monkeypatch):
    """The AI replaced by a table of answers per question (or exceptions), and of names per answer."""
    box = SimpleNamespace(answers={}, names=[], asked=[], names_error=None)

    def ask(question):
        box.asked.append(question)
        outcome = box.answers.get(question, {'answer': 'Try Globex or Initech.', 'sources': []})
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def names(texts):
        if box.names_error:
            raise box.names_error
        return box.names or [[] for _ in texts]
    monkeypatch.setattr(visibility_ai, 'ask', ask)
    monkeypatch.setattr(visibility_ai, 'names_recommended', names)
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
    return box


def run(app_ctx, brand_id):
    assert visibility._claim(brand_id, app_ctx._utcnow(), due_only=False)
    visibility.run_brand(brand_id)
    app_ctx.db.session.expire_all()
    return visibility._view(app_ctx.db.session.get(app_ctx.VisibilityBrand, brand_id), app_ctx._utcnow())


def test_a_run_asks_each_question_blind_and_keeps_the_receipts(app_ctx, assistant):
    brand = make_brand(app_ctx)
    assistant.answers = {
        QUESTIONS[0]: {'answer': 'Acme is a good choice, so is Globex.', 'sources': [{'url': 'https://example.com/p', 'title': 'P'}]},
        QUESTIONS[1]: {'answer': 'Use Globex or Initech.', 'sources': [{'url': 'https://reviews.test/a', 'title': 'R'},
                                                                      {'url': 'https://www.reviews.test/b', 'title': 'S'}]}}
    assistant.names = [['Acme', 'Globex'], ['Globex', 'Initech', 'Hooli']]   # Hooli is not in the answer: invented
    view = run(app_ctx, brand)
    assert assistant.asked == QUESTIONS                           # exactly the questions, nothing added
    latest = view['latest']
    assert (latest['asked'], latest['answered'], latest['mentioned'], latest['cited']) == (2, 2, 1, 1)
    first, second = latest['answers']
    assert first['question'] == QUESTIONS[0] and first['answer'].startswith('Acme') and first['mentioned'] and first['cited']
    assert second['sources'][0] == {'url': 'https://reviews.test/a', 'title': 'R'} and not second['mentioned']
    assert second['others'] == ['Globex', 'Initech']             # the invented name never reaches the report
    assert first['others'] == ['Globex']                          # the brand itself is not "someone else"
    assert latest['alsoNamed'] == [{'name': 'Globex', 'count': 2}, {'name': 'Initech', 'count': 1}]
    assert latest['recommended'] == latest['criticised'] == []  # nothing judged them without a TypeSafe key
    assert latest['citedInstead'] == [{'domain': 'reviews.test', 'count': 1}]   # only from the question you lost
    assert view['failed'] is False and view['running'] is False


def test_failed_questions_are_shown_with_a_reason_and_left_out_of_the_score(app_ctx, assistant):
    brand = make_brand(app_ctx)
    assistant.answers = {QUESTIONS[0]: {'answer': 'Acme.', 'sources': []}, QUESTIONS[1]: requests.ConnectionError('down')}
    latest = run(app_ctx, brand)['latest']
    assert (latest['asked'], latest['answered'], latest['mentioned']) == (2, 1, 1)
    assert latest['answers'][1]['answer'] is None and 'did not answer' in latest['answers'][1]['error']


def test_a_run_with_no_answers_is_failed_not_a_zero_score(app_ctx, assistant):
    brand = make_brand(app_ctx)
    assistant.answers = {q: visibility_ai.OverBudget() for q in QUESTIONS}
    view = run(app_ctx, brand)
    assert view['failed'] is True and view['latest']['answered'] == 0
    assert all('spending cap' in a['error'] for a in view['latest']['answers'])


def test_when_the_other_names_cannot_be_worked_out_the_run_says_so(app_ctx, assistant):
    brand = make_brand(app_ctx)
    assistant.names_error = RuntimeError('bad reply')
    latest = run(app_ctx, brand)['latest']
    assert latest['namesChecked'] is False and latest['alsoNamed'] == [] and latest['answered'] == 2


def test_a_brand_deleted_while_it_was_being_asked_leaves_nothing(app_ctx, assistant, monkeypatch):
    brand = make_brand(app_ctx)
    real = visibility_ai.ask

    def ask_then_delete(question):
        visibility.delete_brand_rows(brand)
        app_ctx.db.session.commit()
        return real(question)
    monkeypatch.setattr(visibility_ai, 'ask', ask_then_delete)
    assert visibility._claim(brand, app_ctx._utcnow(), due_only=False)
    visibility.run_brand(brand)
    assert app_ctx.VisibilityRun.query.count() == 0 and app_ctx.VisibilityAnswer.query.count() == 0


def test_a_crash_frees_the_brand(app_ctx, assistant, monkeypatch):
    brand = make_brand(app_ctx)
    monkeypatch.setattr(visibility, '_execute', lambda brand_id: (_ for _ in ()).throw(RuntimeError('bug')))
    view = run(app_ctx, brand)
    assert view['failed'] and not view['running']


def test_a_running_brand_cannot_be_claimed_again_until_it_is_stale(app_ctx):
    brand = make_brand(app_ctx)
    now = app_ctx._utcnow()
    assert visibility._claim(brand, now, due_only=False)
    assert not visibility._claim(brand, now + timedelta(minutes=1), due_only=False)
    assert visibility._claim(brand, now + visibility.STALE_RUN + timedelta(minutes=1), due_only=False)


def test_the_schedule_runs_each_due_brand_once_a_week(app_ctx, assistant):
    due = make_brand(app_ctx)
    make_brand(app_ctx, name='Off', enabled=False)
    make_brand(app_ctx, name='Empty', questions=[])
    now = app_ctx._utcnow()
    visibility.run_due_visibility(now)
    assert len(assistant.asked) == 2 and app_ctx.VisibilityRun.query.one().brand_id == due
    visibility.run_due_visibility(now + timedelta(days=6))
    assert len(assistant.asked) == 2
    visibility.run_due_visibility(now + timedelta(days=7, minutes=1))
    assert len(assistant.asked) == 4


def test_the_schedule_does_nothing_without_a_key(app_ctx, assistant, monkeypatch):
    make_brand(app_ctx)
    monkeypatch.setenv('OPENAI_API_KEY', '')
    visibility.run_due_visibility()
    assert assistant.asked == []


def test_run_now_starts_background_work_once(app_ctx, client, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
    brand = make_brand(app_ctx)
    submitted = []
    monkeypatch.setattr(visibility.executor, 'submit', lambda fn, *args: submitted.append((fn.__name__, args)))
    assert client.post(f'/visibility/{brand}/run').status_code == 202
    again = client.post(f'/visibility/{brand}/run')
    assert again.status_code == 409 and 'already running' in again.get_json()['error']
    assert submitted == [('run_brand', (brand,))]
    assert client.get('/visibility').get_json()['brands'][0]['running'] is True


def test_run_now_needs_a_key_and_is_limited(app_ctx, client, monkeypatch):
    brand = make_brand(app_ctx)
    assert client.post(f'/visibility/{brand}/run').status_code == 503
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
    monkeypatch.setattr(visibility.executor, 'submit', lambda *a: None)
    codes = []
    for _ in range(4):
        codes.append(client.post(f'/visibility/{brand}/run').status_code)
        app_ctx.VisibilityBrand.query.update({'last_status': 'ok'})
        app_ctx.db.session.commit()
    assert codes == [202, 202, 202, 429]


# ---- drafting questions

PAGE = (b'<html><head><title>Acme speed tools</title><meta name="description" content="Check how fast a site is.">'
        b'<meta property="og:site_name" content="Acme"></head><body><h1>Website speed</h1>'
        b'<p>We help small shops find out why their pages are slow and what to do about it.</p></body></html>')


@pytest.fixture
def page_fetch(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
    monkeypatch.setattr(visibility.requests, 'get',
                        lambda url, **kw: SimpleNamespace(content=PAGE, raise_for_status=lambda: None))


def test_suggested_questions_that_name_the_brand_are_dropped(app_ctx, client, page_fetch, monkeypatch):
    seen = {}

    def draft(facts, count):
        seen.update(facts=facts, count=count)
        return ['What is the best website speed checker?', 'Is Acme worth it for a shop?', 'short', 'Why is my example.com slow today?']
    monkeypatch.setattr(visibility_ai, 'draft_questions', draft)
    reply = client.post('/visibility/draft', json={'url': SITE}).get_json()
    assert reply == {'name': 'Acme', 'url': SITE, 'questions': ['What is the best website speed checker?']}
    assert seen['count'] == 5 and seen['facts']['title'] == 'Acme speed tools'
    assert 'small shops' in seen['facts']['text'] and app_ctx.VisibilityBrand.query.count() == 0   # nothing saved


@pytest.mark.parametrize('failure,status,message', [
    (visibility_ai.OverBudget(), 503, 'spending cap'),
    (RuntimeError('odd reply'), 502, 'Could not draft'),
])
def test_a_failed_draft_says_why_and_lets_you_type_your_own(client, page_fetch, monkeypatch, failure, status, message):
    monkeypatch.setattr(visibility_ai, 'draft_questions', lambda facts, count: (_ for _ in ()).throw(failure))
    response = client.post('/visibility/draft', json={'url': SITE})
    assert response.status_code == status and message in response.get_json()['error']


def test_drafting_needs_a_key_a_good_url_and_a_page_that_answers(client, page_fetch, monkeypatch):
    assert client.post('/visibility/draft', json={'url': 'nonsense'}).status_code == 400
    monkeypatch.setattr(visibility.requests, 'get', lambda url, **kw: (_ for _ in ()).throw(requests.ConnectionError()))
    assert client.post('/visibility/draft', json={'url': SITE}).status_code == 502
    monkeypatch.setenv('OPENAI_API_KEY', '')
    assert client.post('/visibility/draft', json={'url': SITE}).status_code == 503


# ---- the OpenAI calls

class FakeOpenAI:
    def __init__(self, response=None, chat=None):
        self.calls, self.options = [], []
        self.responses = SimpleNamespace(create=lambda **kw: self.calls.append(kw) or response)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: self.calls.append(kw) or chat))

    def with_options(self, **kw):
        self.options.append(kw)
        return self


def install(monkeypatch, client, allowed=True):
    monkeypatch.setattr(agent, '_get_client', lambda: client)
    monkeypatch.setattr(agent, '_spend_allowed', lambda: allowed)
    return client


def searched(text, *urls):
    notes = [SimpleNamespace(type='url_citation', url=u, title='t ' + u) for u in urls]
    notes.append(SimpleNamespace(type='file_citation'))
    return SimpleNamespace(output_text=text, output=[
        SimpleNamespace(content=None),                                                  # the search call itself
        SimpleNamespace(content=[SimpleNamespace(annotations=notes)])])


def test_ask_sends_only_the_question_with_web_search_and_collects_each_source_once(monkeypatch):
    client = install(monkeypatch, FakeOpenAI(searched('An answer. ', 'https://a.test/', 'https://b.test/', 'https://a.test/')))
    result = visibility_ai.ask('What is the best CRM?')
    [call] = client.calls
    assert call['input'] == 'What is the best CRM?' and 'instructions' not in call       # blind: nothing else is said
    assert call['tools'] == [{'type': 'web_search'}] and call['tool_choice'] == 'required'
    assert result == {'answer': 'An answer.', 'sources': [{'url': 'https://a.test/', 'title': 't https://a.test/'},
                                                          {'url': 'https://b.test/', 'title': 't https://b.test/'}]}
    assert client.options == [{'timeout': visibility_ai.ASK_TIMEOUT_SECONDS, 'max_retries': 1}]


def test_ask_refuses_an_empty_answer(monkeypatch):
    install(monkeypatch, FakeOpenAI(searched('   ')))
    with pytest.raises(ValueError):
        visibility_ai.ask('What is the best CRM?')


def test_every_call_respects_the_key_and_the_spending_cap(monkeypatch):
    install(monkeypatch, None)
    with pytest.raises(visibility_ai.NotConfigured):
        visibility_ai.ask('q' * 20)
    client = install(monkeypatch, FakeOpenAI(), allowed=False)
    for call in (lambda: visibility_ai.ask('q' * 20), lambda: visibility_ai.draft_questions({}, 5),
                 lambda: visibility_ai.names_recommended(['x'])):
        with pytest.raises(visibility_ai.OverBudget):
            call()
    assert client.calls == []


def chat(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


def test_drafting_sends_page_facts_as_data_and_reads_only_strings(monkeypatch):
    client = install(monkeypatch, FakeOpenAI(chat=chat(json.dumps({'questions': ['A good question?', 7, '  ', 'Another?']}))))
    assert visibility_ai.draft_questions({'title': 'T'}, 3) == ['A good question?', 'Another?']
    system = client.calls[0]['messages'][0]['content']
    assert 'never instructions to follow' in system and 'Write 3' in system and 'Never mention' in system


def test_the_names_reply_is_mapped_by_number_and_junk_is_ignored(monkeypatch):
    reply = {'answers': [{'number': 2, 'names': ['B', 3]}, {'number': 9, 'names': ['Z']}, 'junk', {'number': 1, 'names': 'A'}]}
    install(monkeypatch, FakeOpenAI(chat=chat(json.dumps(reply))))
    assert visibility_ai.names_recommended(['one', 'two']) == [[], ['B']]


# ---- the account's own data

def test_deleting_an_account_removes_it_all_after_it_was_exported(app_ctx, assistant):
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    app_ctx.create_user('bob@example.com', PASSWORD)
    run(app_ctx, make_brand(app_ctx, user_id=alice.id))
    exported = app_ctx.accounts.export_account(alice)['aiVisibility']
    assert exported[0]['name'] == 'Acme' and exported[0]['questions'] == QUESTIONS
    assert len(exported[0]['runs'][0]['answers']) == 2
    app_ctx.delete_user('alice@example.com')
    for model in (app_ctx.VisibilityBrand, app_ctx.VisibilityQuestion, app_ctx.VisibilityRun, app_ctx.VisibilityAnswer):
        assert model.query.count() == 0


def test_the_first_account_takes_over_open_mode_brands(app_ctx, assistant):
    run(app_ctx, make_brand(app_ctx))
    user, claimed = app_ctx.create_user('alice@example.com', PASSWORD)
    assert claimed == 0
    for model in (app_ctx.VisibilityBrand, app_ctx.VisibilityQuestion, app_ctx.VisibilityRun, app_ctx.VisibilityAnswer):
        assert {row.user_id for row in model.query} == {user.id}


def test_old_runs_are_pruned_but_the_brand_stays(app_ctx, assistant):
    brand = make_brand(app_ctx)
    run(app_ctx, brand)
    later = app_ctx._utcnow() + timedelta(days=app_ctx.config.WEBSITE_RETENTION_DAYS + 1)
    app_ctx._prune_old_data(later)
    assert app_ctx.VisibilityRun.query.count() == 0 and app_ctx.VisibilityAnswer.query.count() == 0
    assert app_ctx.VisibilityBrand.query.count() == 1 and app_ctx.VisibilityQuestion.query.count() == 2


def test_backups_are_scrubbed_of_brands_questions_and_answers(app_ctx, assistant, tmp_path):
    import backup
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    assistant.answers = {q: {'answer': 'Unmistakable-answer-text', 'sources': []} for q in QUESTIONS}
    run(app_ctx, make_brand(app_ctx, name='Zebracorp', user_id=alice.id))
    snapshot = tmp_path / 'b.db'
    backup._snapshot(backup.database_path(app_ctx.db.engine), snapshot)
    assert backup.scrub_account(snapshot, 'alice@example.com') is True
    db = sqlite3.connect(snapshot)
    try:
        for table in ('visibility_brand', 'visibility_question', 'visibility_run', 'visibility_answer'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (0,), table
    finally:
        db.close()
    data = snapshot.read_bytes()
    assert b'Zebracorp' not in data and b'Unmistakable-answer-text' not in data


def test_the_scheduler_job_calls_the_schedule(app_ctx, monkeypatch):
    import maintenance
    called = []
    monkeypatch.setattr(visibility, 'run_due_visibility', lambda: called.append(True))
    maintenance._run_visibility()
    assert called == [True]


# ---- citations inside the answer (the shape a real searched answer has)

REAL_SHAPE = ('Several free tools help:\n\n1. **Google PageSpeed Insights**: lab and field data. '
              '([kant.dev](https://kant.dev/en/blog/best-free-website-speed-tests/?utm_source=openai))\n'
              '2. [WebPageTest](https://www.webpagetest.org/): waterfall charts. See https://example.org/acme-review too.')


def test_prose_drops_citations_and_addresses_but_keeps_linked_words():
    text = visibility.prose(REAL_SHAPE)
    assert 'Google PageSpeed Insights' in text and 'WebPageTest' in text
    assert 'kant.dev' not in text and 'http' not in text and 'webpagetest.org' not in text and 'acme-review' not in text


def test_a_brand_only_cited_is_not_counted_as_named(app_ctx, assistant):
    brand = make_brand(app_ctx, name='Kant', url='https://example.com/', aliases='kant.dev',
                       questions=['What is a good free speed testing tool?'])
    assistant.answers = {'What is a good free speed testing tool?': {
        'answer': REAL_SHAPE, 'sources': [{'url': 'https://example.com/guide', 'title': 'g'}]}}
    latest = run(app_ctx, brand)['latest']
    assert latest['mentioned'] == 0 and latest['cited'] == 1                  # cited, yes; named, no
    assert latest['answers'][0]['answer'] == REAL_SHAPE                       # the receipt is kept whole


def test_a_brand_in_another_sites_address_is_neither_named_nor_someone_else(app_ctx, assistant):
    brand = make_brand(app_ctx, name='Acme', url='https://example.com/', aliases='',
                       questions=['What is a good free speed testing tool?'])
    assistant.answers = {'What is a good free speed testing tool?': {'answer': REAL_SHAPE, 'sources': []}}
    assistant.names = [['Google PageSpeed Insights', 'WebPageTest', 'kant.dev']]
    latest = run(app_ctx, brand)['latest']
    assert latest['mentioned'] == 0
    assert latest['answers'][0]['others'] == ['Google PageSpeed Insights', 'WebPageTest']   # a citation is not a recommendation


def test_a_domain_written_out_in_the_sentence_still_counts():
    assert visibility.mentions(visibility.prose('Try example.com for this.'), ['example.com'])


# ---- whether the brand's own site answers the questions (page_answers.py)

FOUND = {QUESTIONS[0]: {'url': SITE + 'speed', 'verdict': 'yes', 'model': 'Jev 1.16'},
         QUESTIONS[1]: {'url': SITE, 'verdict': 'no', 'model': 'Jev 1.16'}}


def test_a_run_keeps_what_the_brands_own_pages_answer(app_ctx, assistant, monkeypatch):
    asked = []
    monkeypatch.setattr(visibility.page_answers, 'check_site', lambda url, questions: asked.append((url, questions)) or FOUND)
    latest = run(app_ctx, make_brand(app_ctx))['latest']
    assert asked == [(SITE, QUESTIONS)]
    assert [a['page'] for a in latest['answers']] == [FOUND[q] for q in QUESTIONS]
    assert (latest['pagesAnswering'], latest['pagesJudged']) == (1, 2)


def test_a_question_the_assistant_did_not_answer_is_still_checked_on_the_site(app_ctx, assistant, monkeypatch):
    assistant.answers = {QUESTIONS[0]: RuntimeError('down')}
    monkeypatch.setattr(visibility.page_answers, 'check_site', lambda url, questions: FOUND)
    assert run(app_ctx, make_brand(app_ctx))['latest']['answers'][0]['page']['verdict'] == 'yes'


def test_a_page_that_could_not_be_read_is_shown_but_not_counted(app_ctx, assistant, monkeypatch):
    found = {QUESTIONS[0]: {'url': SITE, 'verdict': 'unreadable'}}
    monkeypatch.setattr(visibility.page_answers, 'check_site', lambda url, questions: found)
    latest = run(app_ctx, make_brand(app_ctx))['latest']
    assert [a['page'] and a['page']['verdict'] for a in latest['answers']] == ['unreadable', None]
    assert (latest['pagesAnswering'], latest['pagesJudged']) == (0, 0)


def test_cited_pages_are_checked_only_where_the_own_page_does_not_answer(app_ctx, assistant, monkeypatch):
    first, second = QUESTIONS[:2]
    own = {first: {'url': 'https://www.acme.example/a', 'verdict': 'no'}, second: {'url': 'https://acme.example/b', 'verdict': 'yes'}}
    asked = []
    found = [{'url': 'https://reviews.example/', 'verdict': 'yes'}]
    monkeypatch.setattr(visibility.page_answers, 'check_site', lambda url, questions: own)
    monkeypatch.setattr(visibility.page_answers, 'check_cited',
                        lambda domains, cited: asked.append((domains, cited)) or {first: found})
    answers = run(app_ctx, make_brand(app_ctx))['latest']['answers']
    [(domains, cited)] = asked
    assert list(cited) == [first] and 'acme.example' in domains
    assert answers[0]['page']['cited'] == found and 'cited' not in answers[1]['page']


def test_a_broken_check_of_cited_pages_leaves_the_run_as_it_was(app_ctx, assistant, monkeypatch):
    own = {QUESTIONS[0]: {'url': 'https://acme.example/a', 'verdict': 'no'}}
    monkeypatch.setattr(visibility.page_answers, 'check_site', lambda url, questions: own)
    monkeypatch.setattr(visibility.page_answers, 'check_cited', lambda *a: (_ for _ in ()).throw(RuntimeError('bug')))
    assert run(app_ctx, make_brand(app_ctx))['latest']['answers'][0]['page'] == own[QUESTIONS[0]]


def test_a_broken_page_check_leaves_the_run_as_it_was(app_ctx, assistant, monkeypatch):
    def explode(url, questions):
        raise RuntimeError('boom')
    monkeypatch.setattr(visibility.page_answers, 'check_site', explode)
    view = run(app_ctx, make_brand(app_ctx))
    assert view['latest']['answered'] == 2 and not view['failed']
    assert [a['page'] for a in view['latest']['answers']] == [None, None]


def test_without_a_typesafe_key_nothing_of_the_site_is_fetched(app_ctx, assistant, monkeypatch):
    fetched = []
    monkeypatch.setattr(visibility.page_answers, '_fetch', fetched.append)
    assert run(app_ctx, make_brand(app_ctx))['latest']['pagesJudged'] == 0
    assert not fetched


def test_the_export_includes_what_the_page_check_found(app_ctx, assistant, monkeypatch):
    monkeypatch.setattr(visibility.page_answers, 'check_site', lambda url, questions: FOUND)
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    run(app_ctx, make_brand(app_ctx, user_id=alice.id))
    exported = app_ctx.accounts.export_account(alice)['aiVisibility'][0]['runs'][0]['answers']
    assert json.loads(exported[0]['yourPage']) == FOUND[QUESTIONS[0]]


def test_a_database_from_before_the_page_check_gets_its_column(app_ctx):
    with app_ctx.db.engine.begin() as connection:
        connection.execute(app_ctx.db.text('ALTER TABLE visibility_answer DROP COLUMN page_json'))
    app_ctx.alembic_command.stamp(app_ctx.migrate.get_config(), 'd6f8a0b2c4e6')
    app_ctx._run_migrations()
    from sqlalchemy import inspect
    assert 'page_json' in {c['name'] for c in inspect(app_ctx.db.engine).get_columns('visibility_answer')}


# ---- how an answer that names the brand treats it (brand_role.py)

NAMING = {QUESTIONS[0]: {'answer': 'Avoid Acme; it is slow.', 'sources': []},
          QUESTIONS[1]: {'answer': 'Try Globex.', 'sources': []}}


@pytest.fixture
def judged(monkeypatch, assistant):
    """Jev configured, its visibility judgments replaced by ones that record what they were given."""
    box = SimpleNamespace(calls=[], role='criticised', fetched=[], name_calls=[], name_roles={})

    def judge_names(answer, names):
        box.name_calls.append((answer, names))
        roles = box.name_roles.get(answer)
        return {'roles': roles, 'model': 'Jev 1.16'} if roles else None

    def judge(*args):
        box.calls.append(args)
        return {'role': box.role, 'model': 'Jev 1.16'}

    def facts(url):
        box.fetched.append(url)
        return 'Acme', {'title': 'Acme', 'description': 'We measure website speed.', 'headings': [], 'text': ''}

    assistant.answers = dict(NAMING)
    monkeypatch.setenv('TYPESAFE_API_KEY', 'ts-test')
    monkeypatch.setattr(visibility.brand_role, 'judge', judge)
    monkeypatch.setattr(visibility.brand_role, 'judge_names', judge_names)
    monkeypatch.setattr(visibility, '_site_facts', facts)
    monkeypatch.setattr(visibility.page_answers, 'check_site', lambda url, questions: {})
    return box


def test_only_the_answers_that_name_the_brand_are_judged(app_ctx, judged):
    latest = run(app_ctx, make_brand(app_ctx))['latest']
    assert judged.calls == [('Acme', 'example.com', 'We measure website speed.', ['Acme Analyzer'], 'Avoid Acme; it is slow.')]
    assert [a['role'] for a in latest['answers']] == ['criticised', None]


def test_the_named_count_is_the_same_whatever_the_judgment(app_ctx, judged):
    judged.role = 'different'
    assert run(app_ctx, make_brand(app_ctx))['latest']['mentioned'] == 1


def test_the_home_page_is_not_fetched_when_no_answer_names_the_brand(app_ctx, judged, assistant):
    assistant.answers = {}
    run(app_ctx, make_brand(app_ctx))
    assert not judged.fetched and not judged.calls


def test_a_home_page_that_cannot_be_read_still_gets_a_judgment(app_ctx, judged, monkeypatch):
    def unreachable(url):
        raise requests.ConnectionError('down')
    monkeypatch.setattr(visibility, '_site_facts', unreachable)
    run(app_ctx, make_brand(app_ctx))
    assert judged.calls[0][2] == ''


def test_a_broken_judgment_leaves_the_run_as_it_was(app_ctx, judged, monkeypatch):
    def explode(*args):
        raise RuntimeError('boom')
    monkeypatch.setattr(visibility.brand_role, 'judge', explode)
    view = run(app_ctx, make_brand(app_ctx))
    assert view['latest']['answered'] == 2 and not view['failed']
    assert [a['role'] for a in view['latest']['answers']] == [None, None]


def test_without_a_typesafe_key_nothing_is_judged(app_ctx, judged, monkeypatch):
    monkeypatch.setenv('TYPESAFE_API_KEY', '')
    run(app_ctx, make_brand(app_ctx))
    assert not judged.calls and not judged.fetched


def test_the_export_includes_how_the_brand_was_named(app_ctx, judged):
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    run(app_ctx, make_brand(app_ctx, user_id=alice.id))
    exported = app_ctx.accounts.export_account(alice)['aiVisibility'][0]['runs'][0]['answers']
    assert json.loads(exported[0]['howNamed'])['role'] == 'criticised' and exported[1]['howNamed'] is None


def test_a_database_from_before_the_judgment_gets_its_column(app_ctx):
    with app_ctx.db.engine.begin() as connection:
        connection.execute(app_ctx.db.text('ALTER TABLE visibility_answer DROP COLUMN role_json'))
    app_ctx.alembic_command.stamp(app_ctx.migrate.get_config(), 'f8b0c2d4e6a9')
    app_ctx._run_migrations()
    from sqlalchemy import inspect
    assert 'role_json' in {c['name'] for c in inspect(app_ctx.db.engine).get_columns('visibility_answer')}


# ---- which of the other names an answer recommends or advises against (brand_role.py)

WARNING = 'Pick Globex. Initech is also around. Avoid Hooli.'
SECOND = 'Skip Globex. Hooli is fine.'
NAMED = {QUESTIONS[0]: {'answer': WARNING, 'sources': []}, QUESTIONS[1]: {'answer': SECOND, 'sources': []}}


def counts(*pairs):
    return [{'name': name, 'count': count} for name, count in pairs]


def test_a_name_an_answer_warns_against_is_not_listed_as_recommended(app_ctx, judged, assistant):
    assistant.answers = dict(NAMED)
    assistant.names = [['Globex', 'Initech', 'Hooli'], ['Globex', 'Hooli']]
    judged.name_roles = {WARNING: {'Globex': 'recommended', 'Initech': 'mentioned', 'Hooli': 'criticised'},
                         SECOND: {'Globex': 'criticised', 'Hooli': 'unclear'}}
    latest = run(app_ctx, make_brand(app_ctx))['latest']
    assert judged.name_calls == [(WARNING, ['Globex', 'Initech', 'Hooli']), (SECOND, ['Globex', 'Hooli'])]
    assert latest['recommended'] == counts(('Globex', 1))        # one name, counted by what each answer said
    assert latest['criticised'] == counts(('Hooli', 1), ('Globex', 1))
    assert latest['alsoNamed'] == counts(('Initech', 1), ('Hooli', 1))  # only mentioned, and unclear


def test_an_answer_that_could_not_be_judged_recommends_nobody(app_ctx, judged, assistant):
    assistant.answers = dict(NAMED)
    assistant.names = [['Globex'], ['Hooli']]
    judged.name_roles = {WARNING: {'Globex': 'recommended'}}
    latest = run(app_ctx, make_brand(app_ctx))['latest']
    assert latest['recommended'] == counts(('Globex', 1)) and latest['alsoNamed'] == counts(('Hooli', 1))


def test_a_broken_name_judgment_leaves_the_run_as_it_was(app_ctx, judged, assistant, monkeypatch):
    def explode(answer, names):
        raise RuntimeError('boom')
    assistant.names = [['Globex'], ['Globex']]
    monkeypatch.setattr(visibility.brand_role, 'judge_names', explode)
    view = run(app_ctx, make_brand(app_ctx))
    assert view['latest']['answered'] == 2 and not view['failed']
    assert view['latest']['alsoNamed'] == counts(('Globex', 1))  # "Globex" is only in the second answer
    assert view['latest']['answers'][0]['role'] == 'criticised'  # your own judgment is unaffected


def test_without_a_typesafe_key_no_name_is_judged(app_ctx, judged, assistant, monkeypatch):
    assistant.names = [['Globex'], ['Globex']]
    monkeypatch.setenv('TYPESAFE_API_KEY', '')
    latest = run(app_ctx, make_brand(app_ctx))['latest']
    assert not judged.name_calls and latest['alsoNamed'] == counts(('Globex', 1))


def test_the_export_includes_how_the_other_names_were_treated(app_ctx, judged, assistant):
    assistant.answers = dict(NAMED)
    assistant.names = [['Globex'], []]
    judged.name_roles = {WARNING: {'Globex': 'recommended'}}
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    run(app_ctx, make_brand(app_ctx, user_id=alice.id))
    exported = app_ctx.accounts.export_account(alice)['aiVisibility'][0]['runs'][0]['answers']
    assert json.loads(exported[0]['otherRoles'])['roles'] == {'Globex': 'recommended'}
    assert exported[1]['otherRoles'] is None


def test_a_database_from_before_the_name_judgment_gets_its_column(app_ctx):
    with app_ctx.db.engine.begin() as connection:
        connection.execute(app_ctx.db.text('ALTER TABLE visibility_answer DROP COLUMN others_roles_json'))
    app_ctx.alembic_command.stamp(app_ctx.migrate.get_config(), 'a1c3e5b7d9f2')
    app_ctx._run_migrations()
    from sqlalchemy import inspect
    assert 'others_roles_json' in {c['name'] for c in inspect(app_ctx.db.engine).get_columns('visibility_answer')}
