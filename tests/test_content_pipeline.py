"""The content checks on their way through the app: stored with the analysis, offered to the AI as evidence, and never
the reason for an alert; and when a change in the direct-answer check is worth one."""
from types import SimpleNamespace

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
    assert len(fake_jev) == 3  # the direct answer, the content questions, and whether this is the page asked for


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


# ---- runs scored on different checks, because the page was taken for another kind of page

EVERY = ['a', 'b', 'c', 'd', 'e', 'author', 'dates']


def run_with(app_ctx, statuses, score):
    result = full_result()
    result['geo'] = {'score': score, 'checks': [{'id': i, 'label': i.title(), 'status': s, 'detail': ''}
                                                for i, s in statuses.items()]}
    result['content'], result['recommendations'] = None, []
    return app_ctx.jobs._persist_analysis('https://example.com/', result)[0]


def as_homepage(app_ctx, score=100, **changes):
    return run_with(app_ctx, {**dict.fromkeys(EVERY[:5], 'pass'), **changes}, score)


def as_unknown(app_ctx, score=86, **changes):
    return run_with(app_ctx, {**dict.fromkeys(EVERY[:5], 'pass'), 'author': 'warn', 'dates': 'warn', **changes}, score)


def test_a_change_of_page_type_alone_raises_no_alert_either_way(app_ctx):
    for first, second in ((as_homepage, as_unknown), (as_unknown, as_homepage)):
        previous, current = first(app_ctx), second(app_ctx)
        assert app_ctx._detect_regression(previous, current) is None
        assert app_ctx.tracking._explain_regression(previous, current) == []


def test_a_real_loss_still_alerts_when_the_page_type_changed_too(app_ctx):
    previous, current = as_homepage(app_ctx), as_unknown(app_ctx, score=64, a='fail')
    assert app_ctx._detect_regression(previous, current) == [
        'GEO score dropped from 100 to 80 on the checks both runs were scored on', 'A regressed from pass to fail']
    assert app_ctx.tracking._explain_regression(previous, current) == ['Why AI search fell: A pass \u2192 fail']


def test_a_budget_broken_only_by_a_change_of_page_type_is_not_news(app_ctx):
    over = app_ctx.tracking._newly_over_budget
    previous = as_homepage(app_ctx)
    assert over({'geo': 90}, previous, as_unknown(app_ctx)) == []
    assert [b['key'] for b in over({'geo': 90}, previous, as_unknown(app_ctx, score=64, a='fail'))] == ['geo']
    assert [b['key'] for b in over({'geo': 90}, None, as_unknown(app_ctx))] == ['geo']                 # a first run
    assert [b['key'] for b in over({'geo': 90}, previous, as_homepage(app_ctx, score=80, a='fail'))] == ['geo']


def test_the_analyzer_scores_the_checks_for_the_kind_of_page_it_was_told(app_ctx, fake_jev, monkeypatch):
    import performance_analyzer as pa
    page = (f'<title>T</title><main><p>{"word " * 35}</p><p>{"filler " * 60}</p></main>').encode()

    class Reply:
        status_code, headers, url = 200, {}, 'https://x.test/'

        def raise_for_status(self):
            pass

    fake_jev.answers = {'page_type': {'choice': 'homepage', 'probabilities': {'homepage': 0.9}}}
    monkeypatch.setattr(pa, '_timed_get', lambda url: (Reply(), page, 0.1, 0.2))
    monkeypatch.setattr(pa, '_blocked_reason', lambda reply, soup: None)
    monkeypatch.setattr(pa, '_resource_urls', lambda soup, url: [])
    monkeypatch.setattr(pa, '_pagespeed_or_error', lambda url: None)
    monkeypatch.setattr(pa, 'run_seo_checks', lambda soup, url: {'score': 1, 'checks': []})
    monkeypatch.setattr(pa, 'measure_core_web_vitals', lambda url: {'lcp': 1, 'cls': 0, 'inp': 1, 'renderedWordCount': 95})
    monkeypatch.setattr('geo_checks._fetch_text', lambda url: None)
    geo = pa._analyze_directly('https://x.test/')['geo']
    assert geo['notScored']['pageType'] == 'homepage' and 'author' not in [c['id'] for c in geo['checks']]


def test_the_recommendation_writer_is_not_told_what_was_left_out(monkeypatch):
    sent = {}

    def create(**kwargs):
        sent.update(kwargs)
        raise RuntimeError('stop here')
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(agent, '_get_client', lambda: client)
    monkeypatch.setattr(agent, '_spend_allowed', lambda: True)
    result = full_result()
    result['geo']['notScored'] = {'pageType': 'homepage', 'labels': ['Author attribution']}
    agent.generate_recommendations('https://example.com/', result)
    assert sent and 'Author attribution' not in sent['messages'][-1]['content']


# ---- link wording and alt text in the group, with or without Jev


def analyze_page(monkeypatch, body, **kwargs):
    import performance_analyzer as pa

    class Reply:
        status_code, headers, url = 200, {}, 'https://x.test/'

        def raise_for_status(self):
            pass

    monkeypatch.setattr(pa, '_timed_get', lambda url: (Reply(), body.encode(), 0.1, 0.2))
    monkeypatch.setattr(pa, '_blocked_reason', lambda reply, soup: None)
    monkeypatch.setattr(pa, '_pagespeed_or_error', lambda url: None)
    monkeypatch.setattr(pa, 'run_seo_checks', lambda soup, url: {'score': 1, 'checks': []})
    monkeypatch.setattr(pa, 'measure_core_web_vitals', lambda url: {'lcp': 1, 'cls': 0, 'inp': 1, 'renderedWordCount': 9})
    monkeypatch.setattr('geo_checks._fetch_text', lambda url: None)
    return pa.analyze_website('https://x.test/', **kwargs)


LINKED = '<main><a href="/a">click here</a><img src="/k.jpg" alt="A kettle"></main>'


def test_without_a_key_the_group_holds_what_code_counted(app_ctx, monkeypatch):
    content = analyze_page(monkeypatch, LINKED)['content']
    assert content['pageType'] is None
    assert [(c['id'], c['status']) for c in content['checks']] == [('content_link_text', 'warn'),
                                                                   ('content_alt_wording', 'pass')]


def test_a_page_with_no_links_or_images_has_no_group(app_ctx, monkeypatch):
    assert analyze_page(monkeypatch, '<main><p>Words.</p></main>')['content'] is None


def test_an_image_downloaded_with_the_page_is_handed_to_the_image_check(app_ctx, fake_jev, monkeypatch):
    import performance_analyzer as pa
    seen = {}
    monkeypatch.setattr(pa.alt_link_checks, 'run_checks', lambda soup, base, images, judge: seen.update(
        images=images, judge=judge) or [])
    analyze_page(monkeypatch, LINKED)
    assert seen == {'images': {'https://x.test/k.jpg': LINKED.encode()}, 'judge': True}
    analyze_page(monkeypatch, LINKED, judge_images=False)
    assert seen['judge'] is False


# ---- whether question headings are answered

ASKING = '<main><h2>Is it free?</h2><p>Yes.</p><h2>Can I cancel?</h2><p>Any time.</p></main>'


def test_the_answers_advice_joins_the_group_and_leaves_the_score_alone(app_ctx, fake_jev, monkeypatch):
    fake_jev.answers = {f'{name}{i}': {'noul': value} for i in range(2) for name, value in (('real', 0.9), ('answered', 0.05))}
    result = analyze_page(monkeypatch, ASKING)
    assert [(c['id'], c['status']) for c in result['content']['checks']] == [('content_answers', 'warn')]
    structure = next(c for c in result['geo']['checks'] if c['id'] == 'qa_structure')
    assert (structure['status'], structure['detail']) == ('pass', '2 question-style headings.')


def test_a_caller_that_keeps_only_scores_does_not_ask(app_ctx, fake_jev, monkeypatch):
    analyze_page(monkeypatch, ASKING, judge_images=False)
    assert not [sent for _url, sent in fake_jev if 'sections' in sent['json']['state']]


# ---- references are counted differently than they were

OLD_PASS = ('pass', '6 external links.')
OLD_WARN = ('warn', '1 external link(s); citing sources supports E-E-A-T.')
NEW_PASS = ('pass', '3 links to other sites in the page\u2019s content.')
NEW_WARN = ('warn', '0 links to other sites in the page\u2019s content; citing your sources supports E-E-A-T.')


def with_references(app_ctx, references, score, other='pass'):
    result = full_result()
    result['geo'] = {'score': score, 'checks': [
        {'id': i, 'label': i.upper(), 'status': 'pass', 'detail': ''} for i in ('a', 'b', 'c', 'd')] + [
        {'id': 'e', 'label': 'E', 'status': other, 'detail': ''},
        {'id': 'citations', 'label': 'External references', 'status': references[0], 'detail': references[1]}]}
    result['content'], result['recommendations'] = None, []
    return app_ctx.jobs._persist_analysis('https://example.com/', result)[0]


def test_the_first_run_under_the_new_rule_raises_no_alert(app_ctx):
    previous, current = with_references(app_ctx, OLD_PASS, 100), with_references(app_ctx, NEW_WARN, 92)
    assert app_ctx._detect_regression(previous, current) is None
    assert app_ctx.tracking._newly_over_budget({'geo': 95}, previous, current) == []
    assert app_ctx.tracking._worse_checks(previous, current, 'geo') == []


def test_a_real_loss_still_alerts_on_that_first_run(app_ctx):
    previous = with_references(app_ctx, OLD_PASS, 100)
    current = with_references(app_ctx, NEW_WARN, 75, other='fail')
    assert app_ctx._detect_regression(previous, current) == ['GEO score dropped from 100 to 75', 'E regressed from pass to fail']
    assert [b['key'] for b in app_ctx.tracking._newly_over_budget({'geo': 90}, previous, current)] == ['geo']
    assert app_ctx.tracking._worse_checks(previous, current, 'geo') == ['E pass \u2192 fail']


def test_two_runs_under_the_new_rule_are_compared_as_usual(app_ctx):
    previous, current = with_references(app_ctx, NEW_PASS, 100), with_references(app_ctx, NEW_WARN, 92)
    assert app_ctx._detect_regression(previous, current) == ['GEO score dropped from 100 to 92',
                                                             'External references regressed from pass to warn']
    assert app_ctx.tracking._rule_changed(OLD_PASS[1], OLD_WARN[1]) is False
