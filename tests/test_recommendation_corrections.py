"""The model's repeated slips are put right in code before its recommendations are saved."""
import json
from types import SimpleNamespace

import agent

ALT = ('AI judgment (Jev 1): 1 of 1 image looked at has alt text that does not seem to describe the picture. Unless it '
       'names a video the image starts, rewrite it to say what is shown: "newsletter".')
TITLE = ('AI judgment (Jev 1): 7% likely the title says what this page in particular is about. Name the thing this page is '
         'about in its title.')


def analysis(*warned, lcp=1400, ttfb=2.0):
    details = {'content_alt_match': ALT, 'content_title': TITLE}
    return {'ttfb': ttfb, 'coreWebVitals': {'lcp': lcp},
            'content': {'checks': [{'id': i, 'status': 'warn', 'detail': details.get(i, 'Something. Do this.')}
                                   for i in warned]}}


def rec(*evidence, fix='f'):
    return {'priority': 1, 'issue': 'x', 'impact': 'may improve AI visibility', 'fix': fix, 'evidence': list(evidence)}


def test_a_timing_rated_good_is_not_a_problem():
    assert agent.correct_recommendations([rec('lcp')], analysis()) == []
    [kept] = agent.correct_recommendations([rec('lcp', 'ttfb')], analysis())
    assert kept['evidence'] == ['ttfb']
    assert agent.correct_recommendations([rec('lcp')], analysis(lcp=3000)) == [rec('lcp')]


def test_the_benefit_of_llms_txt_is_worded_by_code():
    [out] = agent.correct_recommendations([rec('llms_txt')], analysis())
    assert out['impact'] == agent.LLMS_TXT_IMPACT


def test_the_rejected_alt_text_is_not_offered_back():
    data = analysis('content_alt_match')
    [out] = agent.correct_recommendations([rec('content_alt_match', fix="Change it to 'Newsletter'.")], data)
    assert out['fix'].startswith('Look at the picture') and '"newsletter"' in out['fix']
    [own] = agent.correct_recommendations([rec('content_alt_match', fix='Say what the photo shows.')], data)
    assert own['fix'] == 'Say what the photo shows.'


def test_a_warned_content_check_the_model_left_out_is_added():
    [added] = agent.correct_recommendations([], analysis('content_title'))
    assert added['evidence'] == ['content_title']
    assert added['fix'] == 'Name the thing this page is about in its title.'
    assert agent.correct_recommendations([rec('content_title')], analysis('content_title')) == [rec('content_title')]


def test_one_about_the_same_thing_joins_that_recommendation():
    [out] = agent.correct_recommendations([rec('title', fix='Lengthen it.')], analysis('content_title'))
    assert out['evidence'] == ['title', 'content_title']
    assert out['fix'] == 'Lengthen it. AI opinion: Name the thing this page is about in its title.'


def test_odd_entries_pass_through():
    odd = ['text', None, {'issue': 'y', 'evidence': 'title'}]
    assert agent.correct_recommendations(odd, analysis()) == odd


def test_every_content_check_can_be_added():
    import content_checks
    assert {check[0] for check in content_checks.CHECKS} <= set(agent.CONTENT_PROBLEMS)


def test_the_real_pipeline_applies_the_corrections(monkeypatch):
    reply = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
        content=json.dumps({'recommendations': [rec('lcp')]}), tool_calls=None))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: reply)))
    monkeypatch.setattr(agent, '_get_client', lambda: client)
    monkeypatch.setattr(agent, '_spend_allowed', lambda: True)
    data = {**analysis('content_title'), 'loadTime': 1, 'pageWeight': 1, 'totalWeight': 1, 'requestCount': 1,
            'pagespeed': None, 'slowResources': [], 'seo': {'checks': []}, 'geo': {'checks': []}}
    [only] = agent.generate_recommendations('u', data)
    assert only['issue'].startswith(agent.AI_OPINION) and only['evidence'][0]['id'] == 'content_title'


def checked(group, check_id, detail, label='L', status='warn'):
    return {group: {'checks': [{'id': check_id, 'label': label, 'status': status, 'detail': detail}]}}


def issue_after(said, data, *evidence):
    [out] = agent.correct_recommendations([{**rec(*evidence), 'issue': said}], data)
    return out


def test_counts_come_from_the_check():
    images = checked('seo', 'image_alt', '69/71 images have an alt attribute.')
    assert issue_after('69 of 71 images lack alt text', images, 'image_alt')['issue'] == '2 of 71 images have no alt attribute.'
    links = checked('geo', 'citations', '1 link to other sites in the page\u2019s content; cite.')
    assert issue_after('No external references', links, 'citations')['issue'].startswith('Only 1 link to other sites')


def test_the_accessibility_rule_named_is_the_one_cited():
    data = {**checked('content', 'content_link_text', 'Some are vague. Word them.'),
            **checked('a11y', 'a11y_link-name', '7 elements.', label='Links must have discernible text', status='fail')}
    named, added = agent.correct_recommendations(
        [{**rec('content_link_text'), 'issue': 'Links must have discernible text.'}], data)
    assert named['evidence'] == ['a11y_link-name']
    assert added['evidence'] == ['content_link_text']


def test_a_check_name_is_not_given_as_the_finding():
    data = checked('content', 'content_claims', 'AI judgment (Jev 1): 90% likely x. Back them.', label='Claims are backed up')
    out = issue_after('Claims are backed up warning.', data, 'content_claims')
    assert out['issue'] == agent.CONTENT_PROBLEMS['content_claims'][0]


def test_a_length_is_called_what_the_check_says():
    data = checked('seo', 'meta_description', '68 characters (aim for 70-160).')
    out = issue_after('Meta description is slightly over the recommended length.', data, 'meta_description')
    assert out['issue'] == 'The meta description is too short (68 characters; aim for 70-160).'
    title = checked('seo', 'title', '76 characters (aim for 30-60).')
    assert 'too long (76' in issue_after('Title tag length', title, 'title')['issue']
    assert issue_after('Meta description is vague', data, 'meta_description')['issue'] == 'Meta description is vague'


def test_load_time_is_given_no_rating():
    data = {'loadTime': 2.779}
    assert issue_after('Page load time is rated poor.', data, 'loadTime')['issue'] == 'The page takes 2.78 seconds to load.'
    assert issue_after('TTFB is rated poor.', data, 'ttfb')['issue'] == 'TTFB is rated poor.'


def test_only_the_addresses_found_broken_are_named():
    data = checked('seo', 'links', '2 of 9 links checked; 1 broken: https://a.test/x/https://a.test/x/', status='fail')
    [out] = agent.correct_recommendations([rec('links', fix='Remove https://a.test/x/.')], data)
    assert out['fix'] == 'Fix or remove: https://a.test/x/https://a.test/x/'
    for said in ('Remove https://a.test/x/https://a.test/x/.', 'Fix or remove the broken link.'):
        assert agent.correct_recommendations([rec('links', fix=said)], data)[0]['fix'] == said


def test_an_added_alt_text_line_does_not_read_as_offering_the_current_one():
    [added] = agent.correct_recommendations([], analysis('content_alt_match'))
    assert 'not the current wording: "newsletter".' in added['fix'] and 'what is shown' not in added['fix']


def test_a_fix_that_goes_the_wrong_way_is_replaced():
    data = checked('seo', 'meta_description', '68 characters (aim for 70-160).')
    [out] = agent.correct_recommendations([rec('meta_description', fix='Shorten it to fit 70-160.')], data)
    assert out['fix'] == 'Lengthen the meta description to 70-160 characters.'
    [own] = agent.correct_recommendations([rec('meta_description', fix='Expand it.')], data)
    assert own['fix'] == 'Expand it.'


def test_load_time_is_not_rated_when_another_timing_is_cited():
    out = issue_after('Page load time is rated poor.', {'loadTime': 2.41, 'ttfb': 2.0}, 'ttfb')
    assert out['issue'] == 'The page takes 2.41 seconds to load.'
