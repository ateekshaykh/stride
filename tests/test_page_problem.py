"""A page that answered 200 but is not the page asked for: how it is told, what is kept, and what is done about it."""
import json
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import inspect

import agent
import competitors
import page_problem
import performance_analyzer as pa
from tests.helpers import full_result

URL = 'https://example.com/'


def soup(title='', body='', h1=''):
    heading = f'<h1>{h1}</h1>' if h1 else ''
    return BeautifulSoup(f'<title>{title}</title><main>{heading}<p>{body}</p></main>', 'html.parser')


def picked(kind, chance=0.95):
    return {'kind': {'choice': kind, 'probabilities': {kind: chance}}}


# ---- telling

@pytest.mark.parametrize(('title', 'h1'), [('404 page', ''), ('Not Found | Deno', '404'), ('Page not found - Spotify', ''),
                                           ('Acme', 'Page not found!'), ('Error 404 – Acme', ''),
                                           ('Acme', 'This page can’t be found')])
def test_a_title_or_heading_that_says_not_found_needs_no_model(fake_jev, title, h1):
    found = page_problem.check(soup(title, 'Go home.', h1), 20)
    assert (found['kind'], found['by']) == ('not_found', 'code') and not fake_jev
    assert not found['message'].startswith('AI judgment') and 'soft 404' in found['message']


@pytest.mark.parametrize(('title', 'words'), [('404 Not Found - HTTP | MDN', 900), ('How to fix a 404 error', 50),
                                              ('Lost and found office', 50), ('Room 404 | Hotel Acme', 900)])
def test_a_page_about_the_subject_is_not_taken_for_one(title, words):
    assert not page_problem.says_not_found(soup(title), words)


@pytest.mark.parametrize('kind', ['not_found', 'barrier', 'placeholder'])
def test_jev_is_asked_about_the_title_and_the_first_of_the_text(fake_jev, kind):
    fake_jev.answers = picked(kind)
    found = page_problem.check(soup('Acme', 'word ' * 800), 800)
    assert (found['kind'], found['by'], found['chance']) == (kind, 'Jev 1.16', 0.95)
    assert found['message'].startswith('AI judgment (Jev 1.16), which can be wrong. ')
    [(_url, sent)] = fake_jev
    assert set(sent['json']['state']) == {'title', 'text'} and len(sent['json']['state']['text']) == page_problem.TEXT_CHARS
    assert set(sent['json']['questions']['kind']['criteria']) == set(page_problem.OPTIONS)


@pytest.mark.parametrize('answers', [picked('real'), picked('not_found', 0.69), picked('something else'), {}])
def test_a_real_page_or_an_unsure_model_flags_nothing(fake_jev, answers):
    fake_jev.answers = answers
    assert page_problem.check(soup('Acme', 'We sell kettles.'), 3) is None


def test_without_a_key_only_codes_plain_case_is_found(monkeypatch):
    monkeypatch.setenv('TYPESAFE_API_KEY', '')
    assert page_problem.check(soup('Sign in', 'Password'), 1) is None
    assert page_problem.check(soup('Page not found'), 3)['kind'] == 'not_found'


def test_a_page_with_no_words_is_not_asked_about(fake_jev):
    assert page_problem.check(BeautifulSoup('<div></div>', 'html.parser'), 0) is None and not fake_jev


@pytest.mark.parametrize(('problem', 'sure'), [
    (None, False), ({'by': 'code'}, True), ({'by': 'Jev 1.16', 'chance': 0.9}, True), ({'by': 'Jev 1.16', 'chance': 0.89}, False),
])
def test_only_a_very_sure_flag_is_acted_on_by_itself(problem, sure):
    assert page_problem.is_sure(problem) is sure


@pytest.mark.parametrize('words', ['Client Challenge', 'Verifying your browser before proceeding...'])
def test_bot_checks_seen_in_the_wild_count_as_blocked(words):
    html = f'<title>{words}</title><p>{words} A required part of this site did not load, please try again shortly.</p>'
    reply = SimpleNamespace(status_code=200, text=html)
    assert 'bot-check' in pa._blocked_reason(reply, BeautifulSoup(html, 'html.parser'))


# ---- what is kept

def flag(kind='not_found', by='code', chance=1.0):
    return {'kind': kind, 'by': by, 'chance': chance, 'message': f'This looks like {kind}.'}


def run(app_ctx, problem=None, seo=90, checks=None, monkeypatch=None):
    result = full_result()
    result['seo'] = {'score': seo, 'checks': checks or []}
    result['content'] = None
    if problem:
        result['pageProblem'] = problem
    website, _ = app_ctx.jobs._persist_analysis(URL, result)
    return website


def test_a_flagged_run_is_saved_marked_and_gets_no_recommendations(app_ctx, monkeypatch):
    monkeypatch.setattr(agent, 'generate_recommendations', lambda *a: pytest.fail('advice must not be asked for'))
    result = {**full_result(), 'pageProblem': flag()}
    website, recommendations = app_ctx.jobs._persist_analysis(URL, result)
    assert website.problem == flag() and recommendations == [] and not website.recommendations
    assert result['recommendationsStatus'] == 'page_problem'
    assert app_ctx.jobs._is_complete(result) is False  # a wall or an outage may be gone on the next try


def test_an_ordinary_run_is_saved_unmarked(app_ctx):
    assert run(app_ctx).problem is None


def test_history_the_overview_ask_ai_and_the_export_say_which_runs_were_not_the_page(app_ctx, client):
    run(app_ctx)
    assert 'problem' not in client.get('/history', query_string={'url': URL}).get_json()[0]
    run(app_ctx, flag('barrier'))
    assert [r.get('problem') for r in client.get('/history', query_string={'url': URL}).get_json()] == [None, 'barrier']
    assert client.get('/overview').get_json()[0]['problem'] == 'barrier'
    with app_ctx.app.test_request_context():
        assert app_ctx.analysis._get_latest_analysis(URL)['pageProblem'] == 'This looks like barrier.'
        assert app_ctx.analysis._list_recent_analyses()[0]['pageProblem'] == 'This looks like barrier.'


def test_the_compare_summary_is_told(app_ctx):
    result = {**full_result(), 'pageProblem': flag()}
    assert app_ctx.jobs._compare_entry({'url': URL, 'result': result})['problem'] == 'This looks like not_found.'


def test_a_competitor_that_is_not_the_page_keeps_its_numbers_and_a_note(app_ctx, monkeypatch):
    tracked = app_ctx.TrackedUrl(url=URL, frequency='daily')
    app_ctx.db.session.add(tracked)
    app_ctx.db.session.flush()
    rival = app_ctx.Competitor(tracked_id=tracked.id, url='https://rival.example/')
    app_ctx.db.session.add(rival)
    app_ctx.db.session.commit()
    monkeypatch.setattr(pa, 'analyze_website', lambda url, **kw: {**full_result(), 'pageProblem': flag()})
    competitors._crawl_competitor(rival.id)
    [row] = competitors.comparison_for(tracked)['competitors']
    assert row['status'] == 'ok' and row['error'] == 'This looks like not_found.' and row['scores']


def test_a_database_from_before_the_flag_gets_its_column(app_ctx):
    with app_ctx.db.engine.begin() as connection:
        connection.execute(app_ctx.db.text('ALTER TABLE website DROP COLUMN problem_json'))
    app_ctx.alembic_command.stamp(app_ctx.migrate.get_config(), 'b4d6f8a0c2e5')
    app_ctx._run_migrations()
    assert 'problem_json' in {c['name'] for c in inspect(app_ctx.db.engine).get_columns('website')}


def test_the_analyzer_returns_the_flag(app_ctx, fake_jev, monkeypatch):
    class Reply:
        status_code, headers, url = 200, {}, URL
        text = ''

        def raise_for_status(self):
            pass

    page = b'<title>Page not found</title><main><a href="/">Home</a><p>There is nothing here.</p></main>'
    monkeypatch.setattr(pa, '_timed_get', lambda url: (Reply(), page, 0.1, 0.2))
    monkeypatch.setattr(pa, '_blocked_reason', lambda reply, soup: None)
    monkeypatch.setattr(pa, '_pagespeed_or_error', lambda url: None)
    monkeypatch.setattr(pa, 'run_seo_checks', lambda soup, url: {'score': 1, 'checks': []})
    monkeypatch.setattr(pa, 'measure_core_web_vitals', lambda url: {'lcp': 1, 'cls': 0, 'inp': 1, 'renderedWordCount': 9})
    monkeypatch.setattr('geo_checks._fetch_text', lambda url: None)
    assert pa.analyze_website(URL)['pageProblem']['kind'] == 'not_found'
    monkeypatch.setattr(page_problem, 'check', lambda soup, words: (_ for _ in ()).throw(RuntimeError('boom')))
    assert 'pageProblem' not in pa.analyze_website(URL)


# ---- tracked URLs

def check(status):
    return [{'id': 'title', 'label': 'Title tag', 'status': status, 'detail': ''}]


def issues(app_ctx, previous, current, budget=None):
    return app_ctx.tracking._crawl_issues(budget or {}, previous, current)[0]


def test_a_tracked_page_that_turns_into_an_error_page_is_reported_once_and_not_by_its_scores(app_ctx):
    real = run(app_ctx, seo=90, checks=check('pass'))
    gone = run(app_ctx, flag(), seo=20, checks=check('fail'))
    assert app_ctx.tracking._crawl_issues({'seo': 80}, real, gone) == (
        ['The page now looks like a “page not found” page, not the page being tracked'], [])
    still_gone = run(app_ctx, flag(), seo=10, checks=check('fail'))
    assert issues(app_ctx, gone, still_gone, {'seo': 80}) == []


def test_when_it_comes_back_it_is_compared_with_the_page_and_not_with_the_error(app_ctx):
    run(app_ctx, seo=90, checks=check('pass'))
    gone = run(app_ctx, flag(), seo=20, checks=check('pass'))
    back = run(app_ctx, seo=90, checks=check('pass'))
    assert issues(app_ctx, gone, back, {'seo': 80}) == []
    worse = run(app_ctx, seo=60, checks=check('fail'))
    assert 'SEO score dropped from 90 to 60' in issues(app_ctx, back, worse)


def test_a_page_that_was_always_flagged_is_compared_as_any_other(app_ctx):
    first = run(app_ctx, flag('barrier'), seo=90, checks=check('pass'))
    second = run(app_ctx, flag('barrier'), seo=60, checks=check('fail'))
    assert issues(app_ctx, first, second) == ['SEO score dropped from 90 to 60', 'Title tag regressed from pass to fail']


def test_an_unsure_flag_changes_no_alert(app_ctx):
    real = run(app_ctx, seo=90)
    unsure = run(app_ctx, flag(by='Jev 1.16', chance=0.8), seo=60)
    assert issues(app_ctx, real, unsure) == ['SEO score dropped from 90 to 60']


def test_a_stored_flag_that_cannot_be_read_counts_as_none(app_ctx):
    website = run(app_ctx)
    website.problem_json = 'not json'
    assert website.problem is None
    website.problem_json = json.dumps(['a list'])
    assert website.problem is None
