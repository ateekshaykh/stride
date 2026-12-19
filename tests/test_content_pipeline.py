"""The content checks on their way through the app: stored with the analysis, offered to the AI as evidence, and never
the reason for an alert; and when a change in the direct-answer check is worth one."""
import agent
from tests.helpers import full_result

CONTENT = {'pageType': 'article', 'checks': [
    {'id': 'content_specific', 'label': 'Concrete details', 'status': 'warn', 'detail': 'AI judgment (Jev 1.16): vague.'}]}


def stored(app_ctx, content=CONTENT, direct_answer=None, content_status=None):
    """One saved run, with a direct-answer check of (status, detail) if given."""
    result = full_result()
    if direct_answer:
        result['geo']['checks'] = [{'id': 'direct_answer', 'label': 'Direct-answer content', 'status': direct_answer[0],
                                    'detail': direct_answer[1]}]
    if content_status:
        content = {'pageType': None, 'checks': [{**CONTENT['checks'][0], 'status': content_status}]}
    result['content'] = content
    result['recommendations'] = []
    website, _ = app_ctx.jobs._persist_analysis('https://example.com/', result)
    return website


def judged(percent, status, model='Jev 1.16'):
    return status, f'AI judgment ({model}): {percent}% likely the opening says plainly what the page is about.'


COUNTED = ('pass', 'Concise, self-contained paragraph near the top (heuristic).')


def test_content_checks_are_saved_under_their_own_category(app_ctx):
    website = stored(app_ctx)
    assert [(c.check_id, c.status) for c in website.checks if c.category == 'content'] == [('content_specific', 'warn')]


def test_an_analysis_without_them_saves_none(app_ctx):
    assert not [c for c in stored(app_ctx, content=None).checks if c.category == 'content']


def test_a_recommendation_may_cite_a_content_check_and_says_it_was_a_judgment():
    analysis = {'content': CONTENT, 'seo': {'checks': [{'id': 'title', 'label': 'Title tag', 'status': 'warn',
                                                        'detail': 'Too short.'}]}}
    recs = agent.normalize_recommendations([{'issue': 'x', 'evidence': ['content_specific', 'title']}], analysis)
    assert [e['label'] for e in recs[0]['evidence']] == ['Concrete details (AI judgment)', 'Title tag']


def test_a_content_check_getting_worse_raises_no_alert(app_ctx):
    previous, current = stored(app_ctx, content_status='pass'), stored(app_ctx, content_status='warn')
    assert app_ctx._detect_regression(previous, current) is None


def alerts(app_ctx, before, after):
    previous = stored(app_ctx, direct_answer=before)
    return app_ctx._detect_regression(previous, stored(app_ctx, direct_answer=after))


ALERT = ['Direct-answer content regressed from pass to warn']


def test_a_small_move_across_the_pass_mark_is_not_news(app_ctx):
    assert alerts(app_ctx, judged(78, 'pass'), judged(69, 'warn')) is None


def test_a_large_fall_is(app_ctx):
    assert alerts(app_ctx, judged(85, 'pass'), judged(40, 'warn')) == ALERT


def test_runs_judged_by_different_models_are_not_compared(app_ctx):
    assert alerts(app_ctx, judged(85, 'pass', 'Jev'), judged(40, 'warn')) is None


def test_a_run_that_had_to_count_words_is_not_compared_with_a_judged_one(app_ctx):
    assert alerts(app_ctx, judged(85, 'pass'), ('warn', 'Opening paragraphs are very short or very long.')) is None
    assert alerts(app_ctx, COUNTED, judged(40, 'warn')) is None


def test_two_counted_runs_are_compared_as_before(app_ctx):
    assert alerts(app_ctx, COUNTED, ('warn', 'Opening paragraphs are very short or very long.')) == ALERT


def test_the_analyzer_returns_the_group_and_scores_the_direct_answer_from_the_same_visit(app_ctx, fake_jev, monkeypatch):
    import performance_analyzer as pa
    page = (f'<title>T</title><main><p>{"word " * 35}</p><p>{"filler " * 60}</p></main>').encode()

    class Reply:
        status_code, headers, url = 200, {}, 'https://x.test/'

        def raise_for_status(self):
            pass

    fake_jev.answers = {'direct_answer': {'noul': 0.05}, 'specific': {'noul': 0.95}}
    monkeypatch.setattr(pa, '_timed_get', lambda url: (Reply(), page, 0.1, 0.2))
    monkeypatch.setattr(pa, '_blocked_reason', lambda reply, soup: None)
    monkeypatch.setattr(pa, '_resource_urls', lambda soup, url: [])
    monkeypatch.setattr(pa, '_pagespeed_or_error', lambda url: None)
    monkeypatch.setattr(pa, 'run_seo_checks', lambda soup, url: {'score': 1, 'checks': []})
    monkeypatch.setattr(pa, 'measure_core_web_vitals', lambda url: {'lcp': 1, 'cls': 0, 'inp': 1, 'renderedWordCount': 95})
    monkeypatch.setattr('geo_checks._fetch_text', lambda url: None)
    result = pa._analyze_directly('https://x.test/')
    assert [c['id'] for c in result['content']['checks']] == ['content_specific']
    direct = next(c for c in result['geo']['checks'] if c['id'] == 'direct_answer')
    assert direct['status'] == 'fail' and '5% likely' in direct['detail']
    assert len(fake_jev) == 2


def geo_run(app_ctx, direct, score, other='pass'):
    result = full_result()
    others = [{'id': f'check{n}', 'label': f'Check {n}', 'status': 'pass', 'detail': ''} for n in range(7)]
    result['geo'] = {'score': score, 'checks': others + [
        {'id': 'faq', 'label': 'FAQ', 'status': other, 'detail': ''},
        {'id': 'direct_answer', 'label': 'Direct-answer content', 'status': direct[0], 'detail': direct[1]}]}
    result['content'], result['recommendations'] = None, []
    website, _ = app_ctx.jobs._persist_analysis('https://example.com/', result)
    return website


def test_a_wobble_cannot_carry_the_geo_score_over_the_alert_threshold(app_ctx):
    previous, current = geo_run(app_ctx, judged(72, 'pass'), 84), geo_run(app_ctx, judged(66, 'warn'), 78)
    assert app_ctx._detect_regression(previous, current) is None


def test_a_real_loss_elsewhere_still_alerts_beside_a_wobble(app_ctx):
    previous = geo_run(app_ctx, judged(72, 'pass'), 100)
    current = geo_run(app_ctx, judged(66, 'warn'), 83, other='fail')
    assert app_ctx._detect_regression(previous, current) == ['GEO score dropped from 100 to 83',
                                                             'FAQ regressed from pass to fail']


def test_the_assistant_gets_measurements_and_opinions_apart_and_no_percentages(app_ctx):
    stored(app_ctx, direct_answer=judged(85, 'pass'))
    latest = app_ctx._get_latest_analysis('https://example.com/')
    assert [c['label'] for c in latest['measuredByCode']] == ['Title tag']
    assert latest['aiOpinions'] == [
        {'id': 'direct_answer', 'label': 'Direct-answer content', 'opinion': 'looks fine', 'advice': ''},
        {'id': 'content_specific', 'label': 'Concrete details', 'opinion': 'may be a problem', 'advice': ''}]
    assert '%' not in str(latest['aiOpinions'])


def test_an_opinion_keeps_its_advice(app_ctx):
    detail = ('warn', 'AI judgment (Jev 1.16): 49% likely the opening says plainly what the page is about. Open with a '
                      'short paragraph.')
    stored(app_ctx, content=None, direct_answer=detail)
    assert app_ctx._get_latest_analysis('https://example.com/')['aiOpinions'] == [
        {'id': 'direct_answer', 'label': 'Direct-answer content', 'opinion': 'may be a problem',
         'advice': 'Open with a short paragraph.'}]


JUDGED_AND_MEASURED = {'content': CONTENT, 'seo': {'checks': [{'id': 'title', 'label': 'Title tag', 'status': 'warn',
                                                              'detail': 'Too short.'}]}}


def issues(*evidence, issue='Vague text'):
    recs = [{'issue': issue, 'evidence': list(evidence)}]
    return agent.normalize_recommendations(recs, JUDGED_AND_MEASURED)[0]['issue']


def test_a_recommendation_resting_only_on_opinions_says_so_once():
    assert issues('content_specific') == 'AI opinion: Vague text'
    assert issues('content_specific', issue='AI opinion: Vague text') == 'AI opinion: Vague text'


def test_one_with_a_measurement_behind_it_or_nothing_is_left_as_written():
    assert issues('content_specific', 'title') == issues('title') == issues() == issues('made_up') == 'Vague text'
