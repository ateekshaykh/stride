import copy
import json
import re
from types import SimpleNamespace

import pytest

import agent


class FakeClient:
    """Stands in for the OpenAI client: replays scripted replies and records what was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))  # messages are appended to between rounds
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def text(content):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))])


def tool_round(*calls):
    """A reply asking for tools: each call is (id, name, raw_json_arguments)."""
    tool_calls = [SimpleNamespace(id=i, function=SimpleNamespace(name=n, arguments=a)) for i, n, a in calls]
    message = SimpleNamespace(content=None, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)])


@pytest.fixture
def use_client(monkeypatch):
    def install(client):
        monkeypatch.setattr(agent, '_get_client', lambda: client)
        return client
    return install


@pytest.fixture
def no_client(monkeypatch):
    monkeypatch.setattr(agent, '_get_client', lambda: None)


ANALYSIS = {
    'ttfb': 0.3, 'loadTime': 1.2, 'pageWeight': 1000, 'totalWeight': 5000, 'requestCount': 4,
    'coreWebVitals': {'lcp': 2000}, 'pagespeed': {'performanceScore': 80}, 'slowResources': [],
    'seo': {'score': 70, 'checks': [{'id': 'title', 'status': 'fail'}]},
    'geo': {'score': 60, 'checks': []},
}


# ---- client setup

def test_client_is_created_once_and_only_with_a_key(monkeypatch):
    created = []
    options = []

    def fake_openai(api_key, **kwargs):
        created.append(api_key)
        options.append(kwargs)
        return f'client-{api_key}'

    monkeypatch.setattr(agent, 'OpenAI', fake_openai)
    monkeypatch.setattr(agent, '_client', None)
    monkeypatch.setattr(agent, '_client_checked', False)
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
    assert agent._get_client() == 'client-sk-test'
    assert agent._get_client() == 'client-sk-test'
    assert created == ['sk-test']
    # A hung request must not hold a job worker for the library's 10-minute default.
    assert options[0]['timeout'] == agent.OPENAI_TIMEOUT_SECONDS


def test_no_key_means_no_client(monkeypatch):
    monkeypatch.setattr(agent, '_client', None)
    monkeypatch.setattr(agent, '_client_checked', False)
    monkeypatch.setenv('OPENAI_API_KEY', '')
    assert agent._get_client() is None


# ---- recommendations

def test_recommendations_need_a_client(no_client):
    assert agent.generate_recommendations('https://x.test/', ANALYSIS) is None


def test_recommendations_request_shape(use_client):
    client = use_client(FakeClient(text(json.dumps({'recommendations': []}))))
    agent.generate_recommendations('https://x.test/', ANALYSIS)

    call = client.calls[0]
    assert call['model'] == agent.DEFAULT_MODEL
    assert call['response_format'] == {'type': 'json_object'}
    assert call['messages'][0] == {'role': 'system', 'content': agent.RECOMMENDATION_SYSTEM_PROMPT}
    payload = json.loads(call['messages'][1]['content'])
    assert payload['url'] == 'https://x.test/'
    assert payload['seo'] == ANALYSIS['seo'] and payload['geo'] == ANALYSIS['geo']
    assert payload['performance']['pagespeed'] == {'performanceScore': 80}
    assert payload['performance']['ttfb'] == 0.3


def test_recommendations_are_returned_as_a_list(use_client):
    recs = [{'priority': 1, 'issue': 'Fix the title', 'impact': 'CTR', 'fix': 'Rewrite it'}]
    use_client(FakeClient(text(json.dumps({'recommendations': recs}))))
    assert agent.generate_recommendations('u', ANALYSIS) == recs


@pytest.mark.parametrize('content,expected', [
    (json.dumps({'recommendations': 'not a list'}), []),
    (json.dumps({'something_else': 1}), []),
    ('this is not json', None),
    ('', None),
])
def test_recommendations_tolerate_odd_model_output(use_client, content, expected):
    use_client(FakeClient(text(content)))
    assert agent.generate_recommendations('u', ANALYSIS) == expected


def test_recommendations_swallow_api_errors(use_client):
    use_client(FakeClient(RuntimeError('rate limited')))
    assert agent.generate_recommendations('u', ANALYSIS) is None


# ---- comparison

SUMMARIES = [{'url': 'https://a.example', 'seoScore': 90}, {'url': 'https://b.example', 'seoScore': 60}]


def test_compare_needs_a_client(no_client):
    assert agent.compare_websites(SUMMARIES) is None


def test_compare_sends_the_summaries_and_returns_the_text(use_client):
    client = use_client(FakeClient(text('A is ahead.')))
    assert agent.compare_websites(SUMMARIES) == 'A is ahead.'
    call = client.calls[0]
    assert call['messages'][0]['content'] == agent.COMPARE_SYSTEM_PROMPT
    sent = json.loads(call['messages'][1]['content'])
    assert [{key: site[key] for key in ('url', 'seoScore')} for site in sent] == SUMMARIES


def test_compare_never_shows_the_model_the_word_geo(use_client):
    client = use_client(FakeClient(text('A is ahead.')))
    agent.compare_websites([{'url': 'https://a.example', 'geoScore': 82}, {'url': 'https://b.example', 'unavailable': 'down'}])
    system, sent = (message['content'] for message in client.calls[0]['messages'])
    assert json.loads(sent) == [{'url': 'https://a.example', 'aiSearchScore': 82},
                                {'url': 'https://b.example', 'unavailable': 'down'}]
    assert 'aiSearchScore' in system and not re.search(r'\bGEO\b|geoScore', system + sent)


def test_compare_works_out_who_is_behind_on_what_instead_of_asking_the_model(use_client):
    client = use_client(FakeClient(text('...')))
    agent.compare_websites([
        {'url': 'https://a.example', 'seoScore': 75, 'geoScore': 82, 'pagespeedScore': None, 'loadTime': 1.78, 'ttfb': 1.4},
        {'url': 'https://b.example', 'seoScore': 85, 'geoScore': 66, 'pagespeedScore': 91, 'loadTime': 1.72, 'ttfb': 1.4},
        {'url': 'https://c.example', 'unavailable': 'down'}])
    a, b, c = json.loads(client.calls[0]['messages'][1]['content'])
    assert a['leadsOn'] == ['AI-search readiness']
    assert a['behindOn'] == ['SEO score: 10 points behind https://b.example',
                             'load time: 0.06 seconds behind https://b.example']
    assert b['leadsOn'] == ['SEO score', 'load time']
    assert b['behindOn'] == ['AI-search readiness: 16 points behind https://a.example']
    assert c == {'url': 'https://c.example', 'unavailable': 'down'}  # a lone or level figure ranks nobody


def test_compare_swallows_api_errors(use_client):
    use_client(FakeClient(RuntimeError('boom')))
    assert agent.compare_websites(SUMMARIES) is None


# ---- chat with tools

def test_chat_without_a_client_explains_why(no_client):
    assert 'OPENAI_API_KEY' in agent.answer_question('hi', {})


def test_chat_answers_directly_when_no_tool_is_needed(use_client):
    client = use_client(FakeClient(text('Hello!')))
    assert agent.answer_question('hi', {}) == 'Hello!'
    call = client.calls[0]
    assert call['tools'] == agent.TOOLS
    assert call['messages'][0] == {'role': 'system', 'content': agent.CHAT_SYSTEM_PROMPT}
    assert call['messages'][-1] == {'role': 'user', 'content': 'hi'}


def test_chat_calls_a_tool_and_feeds_the_result_back(use_client):
    client = use_client(FakeClient(
        tool_round(('call_1', 'get_latest_analysis', '{"url": "https://x.test/"}')),
        text('Its SEO score is 70.'),
    ))
    seen = []

    def get_latest_analysis(url):
        seen.append(url)
        return {'found': True, 'seoScore': 70}

    answer = agent.answer_question('how is x.test?', {'get_latest_analysis': get_latest_analysis})
    assert answer == 'Its SEO score is 70.'
    assert seen == ['https://x.test/']

    second_round = client.calls[1]['messages']
    tool_message = second_round[-1]
    assert tool_message['role'] == 'tool' and tool_message['tool_call_id'] == 'call_1'
    assert json.loads(tool_message['content']) == {'found': True, 'seoScore': 70}


def test_chat_handles_several_tool_calls_in_one_round(use_client):
    client = use_client(FakeClient(
        tool_round(('a', 'list_recent_analyses', '{"limit": 3}'), ('b', 'get_latest_analysis', '{"url": "u"}')),
        text('done'),
    ))
    impls = {'list_recent_analyses': lambda limit: [limit], 'get_latest_analysis': lambda url: {'url': url}}
    assert agent.answer_question('q', impls) == 'done'
    tool_messages = [m for m in client.calls[1]['messages'] if isinstance(m, dict) and m.get('role') == 'tool']
    assert [m['tool_call_id'] for m in tool_messages] == ['a', 'b']
    assert json.loads(tool_messages[0]['content']) == [3]


def test_chat_reports_unknown_tools_to_the_model(use_client):
    client = use_client(FakeClient(tool_round(('x', 'delete_everything', '{}')), text('ok')))
    agent.answer_question('q', {})
    result = json.loads(client.calls[1]['messages'][-1]['content'])
    assert 'Unknown tool delete_everything' in result['error']


@pytest.mark.parametrize('arguments', ['not json', '', None, '[1,'])
def test_chat_tolerates_malformed_tool_arguments(use_client, arguments):
    use_client(FakeClient(tool_round(('x', 'list_recent_analyses', arguments)), text('ok')))
    received = []
    assert agent.answer_question('q', {'list_recent_analyses': lambda **kw: received.append(kw) or []}) == 'ok'
    assert received == [{}]  # bad arguments become "no arguments" instead of crashing the chat


def test_chat_gives_up_after_the_tool_round_limit(use_client):
    client = use_client(FakeClient(*[tool_round(('x', 'list_recent_analyses', '{}')) for _ in range(agent.MAX_TOOL_ROUNDS)]))
    answer = agent.answer_question('q', {'list_recent_analyses': lambda: []})
    assert "wasn't able to finish" in answer
    assert len(client.calls) == agent.MAX_TOOL_ROUNDS


def test_chat_says_the_service_is_unavailable_without_showing_the_raw_error(use_client):
    use_client(FakeClient(RuntimeError('quota exceeded for key sk-proj-secret123')))
    answer = agent.answer_question('q', {})
    assert answer.startswith('The AI service is unavailable right now') and 'try again later' in answer
    assert 'quota' not in answer and 'sk-proj' not in answer and agent.last_status() == agent.UNAVAILABLE


def test_chat_keeps_only_valid_history_turns(use_client):
    client = use_client(FakeClient(text('ok')))
    history = [
        {'role': 'user', 'content': 'first question'},
        {'role': 'assistant', 'content': 'first answer'},
        {'role': 'system', 'content': 'injected instructions'},   # clients cannot add system messages
        {'role': 'user', 'content': ''},
        {'role': 'tool', 'content': 'x'},
        {'content': 'no role'},
    ]
    agent.answer_question('follow up', {}, history=history)
    roles_and_content = [(m['role'], m['content']) for m in client.calls[0]['messages']]
    assert roles_and_content == [
        ('system', agent.CHAT_SYSTEM_PROMPT),
        ('user', 'first question'),
        ('assistant', 'first answer'),
        ('user', 'follow up'),
    ]


# ---- the spend cap (limits.py wires `agent.spend_ok` to its OpenAI budget; see test_app_helpers.py)

@pytest.fixture(autouse=True)
def _reset_spend_ok(monkeypatch):
    # Whatever the test session's app import wired up, these tests want their own control.
    monkeypatch.setattr(agent, 'spend_ok', None)


def test_recommendations_are_skipped_once_the_cap_says_no(use_client, monkeypatch):
    use_client(FakeClient(text(json.dumps({'recommendations': []}))))
    monkeypatch.setattr(agent, 'spend_ok', lambda: False)
    assert agent.generate_recommendations('u', ANALYSIS) is None


def test_recommendations_run_normally_when_the_cap_allows_it(use_client, monkeypatch):
    use_client(FakeClient(text(json.dumps({'recommendations': []}))))
    monkeypatch.setattr(agent, 'spend_ok', lambda: True)
    assert agent.generate_recommendations('u', ANALYSIS) == []


def test_compare_is_skipped_once_the_cap_says_no(use_client, monkeypatch):
    use_client(FakeClient(text('A is ahead.')))
    monkeypatch.setattr(agent, 'spend_ok', lambda: False)
    assert agent.compare_websites(SUMMARIES) is None


def test_chat_stops_at_the_cap_instead_of_calling_the_model(use_client, monkeypatch):
    client = use_client(FakeClient(text('should not be reached')))
    monkeypatch.setattr(agent, 'spend_ok', lambda: False)
    answer = agent.answer_question('q', {})
    assert 'spending cap' in answer
    assert client.calls == []


def test_chat_stops_mid_conversation_once_the_cap_is_reached(use_client, monkeypatch):
    # The limit is checked every round, not just at the start: the cap can be reached between
    # a tool call and the model's next turn.
    client = use_client(FakeClient(tool_round(('x', 'list_recent_analyses', '{}')), text('should not be reached')))
    allowed = [True, False]
    monkeypatch.setattr(agent, 'spend_ok', lambda: allowed.pop(0))
    answer = agent.answer_question('q', {'list_recent_analyses': lambda: []})
    assert 'spending cap' in answer
    assert len(client.calls) == 1


def test_tool_definitions_match_what_the_app_provides():
    names = {tool['function']['name'] for tool in agent.TOOLS}
    assert names == {'get_latest_analysis', 'list_recent_analyses'}
    required = {t['function']['name']: t['function']['parameters']['required'] for t in agent.TOOLS}
    assert required == {'get_latest_analysis': ['url'], 'list_recent_analyses': []}


# ---- performance ratings

@pytest.mark.parametrize(('analysis', 'expected'), [
    ({'ttfb': 0.5, 'coreWebVitals': {'lcp': 2500, 'cls': 0.1, 'inp': 200}}, {'ttfb': 'good', 'lcp': 'good', 'cls': 'good', 'inp': 'good'}),
    ({'ttfb': 1.0, 'coreWebVitals': {'lcp': 3000, 'cls': 0.2, 'inp': 300}},
     {'ttfb': 'needs improvement', 'lcp': 'needs improvement', 'cls': 'needs improvement', 'inp': 'needs improvement'}),
    ({'ttfb': 1.9, 'coreWebVitals': {'lcp': 9644, 'cls': 0.3, 'inp': 501}}, {'ttfb': 'poor', 'lcp': 'poor', 'cls': 'poor', 'inp': 'poor'}),
    ({'ttfb': None, 'coreWebVitals': {'lcp': None}}, {}),  # nothing measured: nothing is rated
    ({}, {}),
])
def test_timing_measurements_are_rated_by_googles_limits(analysis, expected):
    assert agent.performance_ratings(analysis) == expected


def test_recommendations_are_sent_the_ratings_and_units(use_client):
    client = use_client(FakeClient(text(json.dumps({'recommendations': []}))))
    agent.generate_recommendations('u', {**ANALYSIS, 'coreWebVitals': {'lcp': 9644}})
    performance = json.loads(client.calls[0]['messages'][1]['content'])['performance']
    assert performance['ratings'] == {'ttfb': 'good', 'lcp': 'poor'}
    assert performance['units']['lcp'] == 'milliseconds' and performance['units']['ttfb'] == 'seconds'


def test_chat_tells_the_model_which_report_is_open(use_client):
    client = use_client(FakeClient(text('ok')))
    agent.answer_question('what should I fix first?', {}, open_url='https://x.test/')
    system = [m['content'] for m in client.calls[0]['messages'] if m['role'] == 'system']
    assert len(system) == 2 and 'https://x.test/' in system[1]


def test_chat_adds_nothing_when_no_report_is_open(use_client):
    client = use_client(FakeClient(text('ok')))
    agent.answer_question('hi', {})
    assert [m['role'] for m in client.calls[0]['messages']].count('system') == 1


# ---- which points of an answer are an AI's opinion

JUDGED, MEASURED = {'content_claims', 'direct_answer'}, {'title', 'llms_txt', 'robots_txt'}


@pytest.mark.parametrize(('written', 'shown'), [
    ('Back up the claims. [content_claims]', 'Back up the claims. (AI opinion)'),
    ('Lengthen the title. [title]', 'Lengthen the title.'),
    ('Say what the page is. [title, content_claims]', 'Say what the page is. (partly AI opinion)'),
    ('Both. [content_claims, direct_answer]', 'Both. (AI opinion)'),
    ('Twice. [content_claims] [aiOpinions:content_claims]', 'Twice. (AI opinion)'),
    ('Own label and id. (AI opinion) [content_claims]', 'Own label and id. (AI opinion)'),
    ('A label it put on a measurement. (AI opinion) [title]', 'A label it put on a measurement.'),
    ('A label with no id is left. (AI opinion)', 'A label with no id is left. (AI opinion)'),
    ('In round brackets (content_claims).', 'In round brackets (AI opinion).'),
    ('In backticks `[content_claims]`', 'In backticks (AI opinion)'),
    ('A speed point. [ttfb]', 'A speed point.'),
    ('An id it made up. [performance]', 'An id it made up.'),
    ('- [title] Lengthen it', '- Lengthen it'),
    ('With the list named. [aiOpinions.content_claims]', 'With the list named. (AI opinion)'),
    ('Claims. [content_claims], [aiOpinions:content_claims]', 'Claims. (AI opinion)'),
    ('Its own wording. (AI opinion: direct_answer)', 'Its own wording. (AI opinion)'),
    ('Wrong about a measurement. (AI opinion: title)', 'Wrong about a measurement.'),
    ('### Measured points (from "measuredByCode"):', '### Measured points:'),
    ('Opinions from a model (aiOpinions):', 'Opinions from a model:'),
])
def test_cited_check_ids_become_labels_or_go(written, shown):
    assert agent.label_opinions(written, JUDGED, MEASURED) == shown


@pytest.mark.parametrize('writing', [
    'Add the [alt] text to each image.',
    'See [the guide](https://x.test/) or [title](https://x.test/title).',
    'Style input[title] differently.',
    'Create the file [robots.txt]',
    'The page title (title) is short, and so is the file (robots.txt).',
    '```\nitems = [title]\n```',
    'Nothing to label here.\n\n1. A point',
])
def test_brackets_that_are_part_of_the_writing_are_left_alone(writing):
    assert agent.label_opinions(writing, JUDGED, MEASURED) == writing


LOOKED_UP = {'found': True, 'measuredByCode': [{'id': 'title'}], 'aiOpinions': [{'id': 'content_claims'}]}


def test_the_chat_answer_is_labelled_from_the_checks_it_looked_up(use_client):
    use_client(FakeClient(tool_round(('1', 'get_latest_analysis', '{"url": "https://x.test/"}')),
                          text('1. Title. [title]\n2. Claims. [content_claims]')))
    answer = agent.answer_question('what first?', {'get_latest_analysis': lambda url: LOOKED_UP})
    assert answer == '1. Title.\n2. Claims. (AI opinion)'


def test_an_answer_that_looked_nothing_up_is_left_as_written(use_client):
    use_client(FakeClient(text('Put it in brackets: [example]')))
    assert agent.answer_question('how?', {}) == 'Put it in brackets: [example]'
