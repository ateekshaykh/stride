"""Competitor groups: a tracked URL compared with a few other sites."""
import json
from datetime import timedelta

import pytest
import requests

import competitors
from tests.helpers import full_result

PASSWORD = 'correct horse battery'
MINE = 'https://example.com/'
THEIRS = 'https://python.org/'


def make_tracked(app_ctx, url=MINE, user_id=None):
    tracked = app_ctx.TrackedUrl(url=url, frequency='daily', user_id=user_id)
    app_ctx.db.session.add(tracked)
    app_ctx.db.session.commit()
    return tracked


def my_run(app_ctx, url=MINE, user_id=None, seo=60, geo=50, pagespeed=70, checks=()):
    site = app_ctx.Website(url=url, user_id=user_id, load_time=1.0, ttfb=0.2, page_weight=1, total_weight=1,
                           request_count=1, seo_score=seo, geo_score=geo, pagespeed_score=pagespeed)
    app_ctx.db.session.add(site)
    for category, check_id, label, status in checks:
        app_ctx.db.session.add(app_ctx.Check(category=category, check_id=check_id, label=label, status=status,
                                             detail='d', website=site))
    app_ctx.db.session.commit()
    return site


def add_rival(app_ctx, tracked, url=THEIRS, scores=None, checks=()):
    rival = app_ctx.Competitor(tracked_id=tracked.id, user_id=tracked.user_id, url=url)
    app_ctx.db.session.add(rival)
    app_ctx.db.session.commit()
    if scores:
        seo, geo, pagespeed = scores
        app_ctx.db.session.add(app_ctx.CompetitorSnapshot(
            competitor_id=rival.id, user_id=tracked.user_id, seo_score=seo, geo_score=geo, pagespeed_score=pagespeed,
            checks_json=json.dumps([{'id': i, 'label': label, 'status': s, 'category': c} for c, i, label, s in checks])))
        app_ctx.db.session.commit()
    return rival


# ---- the comparison

def test_gaps_list_the_checks_the_rival_does_better_worst_first():
    mine = {'a': {'label': 'Alpha', 'status': 'fail'}, 'b': {'label': 'Beta', 'status': 'warn'},
            'c': {'label': 'Gamma', 'status': 'pass'}, 'd': {'label': 'Delta', 'status': 'fail'},
            'only_mine': {'label': 'Solo', 'status': 'fail'}}
    theirs = {'a': {'status': 'pass'}, 'b': {'status': 'pass'}, 'c': {'status': 'fail'}, 'd': {'status': 'warn'}}
    assert competitors.gaps_against(mine, theirs) == [
        {'label': 'Alpha', 'you': 'fail', 'them': 'pass'},     # two steps behind
        {'label': 'Beta', 'you': 'warn', 'them': 'pass'},      # one step behind, alphabetically first
        {'label': 'Delta', 'you': 'fail', 'them': 'warn'}]     # Gamma is where you lead; Solo cannot be compared


def test_gaps_are_capped():
    mine = {f'c{i}': {'label': f'Check {i}', 'status': 'fail'} for i in range(9)}
    theirs = {f'c{i}': {'status': 'pass'} for i in range(9)}
    assert len(competitors.gaps_against(mine, theirs)) == competitors.MAX_GAP_CHECKS


def test_the_comparison_before_anything_has_been_analyzed(app_ctx):
    tracked = make_tracked(app_ctx)
    add_rival(app_ctx, tracked)
    result = competitors.comparison_for(tracked)
    assert result['you'] is None
    [rival] = result['competitors']
    assert rival['scores'] is None and rival['lead'] is None and rival['aheadOn'] == []


def test_a_rival_with_no_snapshot_yet_has_no_scores_but_you_do(app_ctx):
    tracked = make_tracked(app_ctx)
    my_run(app_ctx)
    add_rival(app_ctx, tracked)
    result = competitors.comparison_for(tracked)
    assert result['you'] == {'seo': 60, 'geo': 50, 'pagespeed': 70}
    assert result['competitors'][0]['scores'] is None


def test_leads_are_the_rivals_score_minus_yours_and_name_what_they_pass(app_ctx):
    tracked = make_tracked(app_ctx)
    my_run(app_ctx, checks=[('seo', 'title', 'Title tag', 'fail'), ('geo', 'llms', 'llms.txt', 'warn')])
    add_rival(app_ctx, tracked, scores=(72, 40, None),
              checks=[('seo', 'title', 'Title tag', 'pass'), ('geo', 'llms', 'llms.txt', 'warn')])
    [rival] = competitors.comparison_for(tracked)['competitors']
    assert rival['lead'] == {'seo': 12, 'geo': -10, 'pagespeed': None}     # no PageSpeed score on their side
    assert rival['aheadOn'] == [{'label': 'Title tag', 'you': 'fail', 'them': 'pass'}]


def test_only_the_latest_snapshot_counts(app_ctx):
    tracked = make_tracked(app_ctx)
    my_run(app_ctx)
    rival = add_rival(app_ctx, tracked, scores=(10, 10, 10))
    app_ctx.db.session.add(app_ctx.CompetitorSnapshot(competitor_id=rival.id, user_id=None, seo_score=99, geo_score=99,
                                                      pagespeed_score=99, checks_json='[]'))
    app_ctx.db.session.commit()
    assert competitors.comparison_for(tracked)['competitors'][0]['scores']['seo'] == 99


def test_a_damaged_snapshot_does_not_break_the_comparison(app_ctx):
    tracked = make_tracked(app_ctx)
    my_run(app_ctx, checks=[('seo', 'title', 'Title tag', 'fail')])
    rival = add_rival(app_ctx, tracked, scores=(70, 70, 70))
    snapshot = app_ctx.CompetitorSnapshot.query.filter_by(competitor_id=rival.id).one()
    snapshot.checks_json = 'not json'
    app_ctx.db.session.commit()
    assert competitors.comparison_for(tracked)['competitors'][0]['aheadOn'] == []


def test_summary_sentences_say_who_leads_where_and_what_to_fix(app_ctx):
    tracked = make_tracked(app_ctx)
    my_run(app_ctx, checks=[('seo', 'title', 'Title tag', 'fail'), ('geo', 'llms', 'llms.txt', 'fail')])
    add_rival(app_ctx, tracked, 'https://ahead.test/page', scores=(80, 55, 60),
              checks=[('seo', 'title', 'Title tag', 'pass'), ('geo', 'llms', 'llms.txt', 'pass')])
    add_rival(app_ctx, tracked, 'https://behind.test/', scores=(10, 10, 10))
    add_rival(app_ctx, tracked, 'https://unknown.test/')
    assert competitors.summary_lines(competitors.comparison_for(tracked)) == [
        'ahead.test leads on SEO by 20, AI search by 5. It passes where you do not: Title tag, llms.txt.',
        'You lead behind.test on every score.']


def test_no_summary_until_you_have_been_analyzed(app_ctx):
    tracked = make_tracked(app_ctx)
    add_rival(app_ctx, tracked, scores=(80, 80, 80))
    assert competitors.summary_lines(competitors.comparison_for(tracked)) == []


# ---- crawling

@pytest.fixture
def analyses(app_ctx, monkeypatch):
    """analyze_website replaced by a table of results (or exceptions) per URL."""
    table, calls, judged = {}, [], []

    def analyze(url, allow_partial=False, judge_images=True):
        calls.append(url)
        if judge_images:
            judged.append(url)
        outcome = table.get(url, full_result())
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', analyze)
    advised = []
    monkeypatch.setattr(app_ctx.agent, 'generate_recommendations', lambda url, result: advised.append(url) or [])
    return type('Analyses', (), {'table': table, 'calls': calls, 'advised': advised, 'judged': judged})


def test_a_crawl_stores_a_snapshot_with_scores_and_check_statuses_and_nothing_else(app_ctx, analyses):
    tracked = make_tracked(app_ctx)
    rival = add_rival(app_ctx, tracked)
    analyses.table[THEIRS] = full_result(seo=77, geo=66, pagespeed=55)
    competitors.crawl_competitors(tracked.id)
    snapshot = app_ctx.CompetitorSnapshot.query.filter_by(competitor_id=rival.id).one()
    assert (snapshot.seo_score, snapshot.geo_score, snapshot.pagespeed_score) == (77, 66, 55)
    assert json.loads(snapshot.checks_json) == [
        {'id': 'title', 'label': 'Title tag', 'status': 'pass', 'category': 'seo'},
        {'id': 'llms', 'label': 'llms.txt', 'status': 'warn', 'category': 'geo'}]
    rival = app_ctx.db.session.get(app_ctx.Competitor, rival.id)
    assert rival.last_status == 'ok' and rival.last_error is None and rival.last_run_at is not None
    assert app_ctx.Website.query.count() == 0 and app_ctx.Recommendation.query.count() == 0
    assert analyses.advised == []                                   # a competitor never costs an AI call


def test_a_blocked_or_failing_competitor_is_recorded_and_the_others_still_run(app_ctx, analyses):
    tracked = make_tracked(app_ctx)
    blocked = add_rival(app_ctx, tracked, 'https://blocked.test/')
    broken = add_rival(app_ctx, tracked, 'https://broken.test/')
    boom = add_rival(app_ctx, tracked, 'https://boom.test/')
    fine = add_rival(app_ctx, tracked, 'https://fine.test/')
    analyses.table['https://blocked.test/'] = competitors.SiteBlockedError('the site refused automated access')
    analyses.table['https://broken.test/'] = requests.ConnectionError('down')
    analyses.table['https://boom.test/'] = RuntimeError('bug')
    competitors.crawl_competitors(tracked.id)
    state = {r.url: (r.last_status, r.last_error) for r in app_ctx.Competitor.query.all()}
    assert state['https://blocked.test/'][0] == 'blocked' and 'refused automated access' in state['https://blocked.test/'][1]
    assert state['https://broken.test/'] == ('error', 'Could not connect to the site.')
    assert state['https://boom.test/'][0] == 'error' and 'Something went wrong' in state['https://boom.test/'][1]
    assert state['https://fine.test/'] == ('ok', None)
    assert app_ctx.CompetitorSnapshot.query.filter_by(competitor_id=fine.id).count() == 1
    assert all(app_ctx.CompetitorSnapshot.query.filter_by(competitor_id=r.id).count() == 0 for r in (blocked, broken, boom))


def test_a_scheduled_crawl_of_the_tracked_url_also_crawls_its_competitors(app_ctx, analyses):
    tracked = make_tracked(app_ctx)
    add_rival(app_ctx, tracked)
    app_ctx._crawl_tracked_url(tracked.id)
    assert analyses.calls == [MINE, THEIRS]            # the tracked URL first, then the competitor
    assert analyses.advised == [MINE]                  # only the tracked URL gets AI recommendations
    assert analyses.judged == [MINE]                   # a competitor keeps only scores, so no image is sent
    assert app_ctx.CompetitorSnapshot.query.count() == 1


def test_competitors_are_not_crawled_when_the_tracked_url_itself_failed(app_ctx, analyses):
    tracked = make_tracked(app_ctx)
    add_rival(app_ctx, tracked)
    analyses.table[MINE] = requests.ConnectionError('down')
    app_ctx._crawl_tracked_url(tracked.id)
    assert analyses.calls == [MINE] and app_ctx.CompetitorSnapshot.query.count() == 0


def test_crawling_a_removed_competitor_is_harmless(app_ctx, analyses):
    competitors._crawl_competitor(424242)
    assert analyses.calls == []


# ---- the routes

def post_rival(client, tracked_id, url):
    return client.post(f'/tracked/{tracked_id}/competitors', json={'url': url})


def test_adding_listing_and_removing_a_competitor(app_ctx, client):
    tracked = make_tracked(app_ctx)
    created = post_rival(client, tracked.id, THEIRS)
    assert created.status_code == 201
    listing = client.get(f'/tracked/{tracked.id}/competitors').get_json()
    assert [c['url'] for c in listing['competitors']] == [THEIRS] and listing['max'] == 3
    removed = client.delete(f'/tracked/{tracked.id}/competitors/{created.get_json()["id"]}')
    assert removed.status_code == 200 and app_ctx.Competitor.query.count() == 0


@pytest.mark.parametrize('url,message', [
    ('not a url', 'valid URL'),
    ('ftp://rival.test/', 'valid URL'),
    ('http://169.254.169.254/latest', ''),          # an internal address is refused like any tracked URL
    (MINE, 'URL you are tracking'),
])
def test_bad_competitor_urls_are_refused(app_ctx, client, url, message):
    tracked = make_tracked(app_ctx)
    response = post_rival(client, tracked.id, url)
    assert response.status_code == 400 and message in response.get_json()['error']
    assert app_ctx.Competitor.query.count() == 0


def test_a_duplicate_and_the_per_url_maximum_are_refused(app_ctx, client, monkeypatch):
    tracked = make_tracked(app_ctx)
    assert post_rival(client, tracked.id, 'https://a.example/').status_code == 201
    assert 'already added' in post_rival(client, tracked.id, 'https://a.example/').get_json()['error']
    monkeypatch.setattr(app_ctx.config, 'MAX_COMPETITORS_PER_URL', 2)
    assert post_rival(client, tracked.id, 'https://b.example/').status_code == 201
    third = post_rival(client, tracked.id, 'https://c.example/')
    assert third.status_code == 400 and 'up to 2 competitors' in third.get_json()['error']


def test_the_feature_can_be_turned_off(app_ctx, client, monkeypatch):
    tracked = make_tracked(app_ctx)
    monkeypatch.setattr(app_ctx.config, 'MAX_COMPETITORS_PER_URL', 0)
    assert post_rival(client, tracked.id, 'https://a.example/').status_code == 404


def test_adding_competitors_is_rate_limited(app_ctx, client, monkeypatch):
    tracked = make_tracked(app_ctx)
    monkeypatch.setattr(app_ctx.config, 'TRACK_LIMIT_PER_HOUR', 2)
    monkeypatch.setattr(app_ctx.config, 'MAX_COMPETITORS_PER_URL', 10)
    codes = [post_rival(client, tracked.id, f'https://{name}.example/').status_code for name in ('a', 'b', 'c')]
    assert codes == [201, 201, 429]


def test_unknown_tracked_ids_and_foreign_competitors_are_404(app_ctx, client):
    tracked, other = make_tracked(app_ctx), make_tracked(app_ctx, 'https://other.test/')
    rival = add_rival(app_ctx, other)
    assert client.get('/tracked/9999/competitors').status_code == 404
    assert post_rival(client, 9999, 'https://a.example/').status_code == 404
    assert client.delete(f'/tracked/{tracked.id}/competitors/{rival.id}').status_code == 404   # belongs to another URL
    assert app_ctx.Competitor.query.count() == 1


def test_one_account_cannot_see_or_change_anothers_competitors(app_ctx):
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    bob = app_ctx.create_user('bob@example.com', PASSWORD)[0]
    mine = make_tracked(app_ctx, MINE, alice.id)
    rival = add_rival(app_ctx, mine)
    client = app_ctx.app.test_client()
    client.post('/login', data={'email': 'bob@example.com', 'password': PASSWORD})
    assert client.get(f'/tracked/{mine.id}/competitors').status_code == 404
    assert post_rival(client, mine.id, 'https://a.example/').status_code == 404
    assert client.delete(f'/tracked/{mine.id}/competitors/{rival.id}').status_code == 404
    assert app_ctx.Competitor.query.count() == 1 and bob.id != alice.id


# ---- tidying up after them

def test_untracking_a_url_removes_its_competitors_and_snapshots(app_ctx, client):
    tracked = make_tracked(app_ctx)
    add_rival(app_ctx, tracked, scores=(1, 2, 3))
    assert client.delete(f'/tracked/{tracked.id}').status_code == 200
    assert app_ctx.Competitor.query.count() == 0 and app_ctx.CompetitorSnapshot.query.count() == 0


def test_deleting_an_account_removes_competitors_and_exports_them_first(app_ctx):
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    app_ctx.create_user('bob@example.com', PASSWORD)
    mine = make_tracked(app_ctx, MINE, alice.id)
    add_rival(app_ctx, mine, scores=(70, 60, 50))
    exported = app_ctx.accounts.export_account(alice)
    assert exported['competitors'] == [{'url': THEIRS, 'comparedWith': MINE, 'snapshots': [
        {'analyzedAt': exported['competitors'][0]['snapshots'][0]['analyzedAt'], 'seoScore': 70, 'geoScore': 60,
         'pagespeedScore': 50}]}]
    app_ctx.delete_user('alice@example.com')
    assert app_ctx.Competitor.query.count() == 0 and app_ctx.CompetitorSnapshot.query.count() == 0


def test_the_first_account_takes_over_open_mode_competitors_too(app_ctx):
    tracked = make_tracked(app_ctx)            # made before any account existed
    add_rival(app_ctx, tracked, scores=(1, 1, 1))
    user, claimed = app_ctx.create_user('alice@example.com', PASSWORD)
    assert claimed == 1                          # only the tracked URL counts as a record
    assert {c.user_id for c in app_ctx.Competitor.query} == {user.id}
    assert {s.user_id for s in app_ctx.CompetitorSnapshot.query} == {user.id}


def test_old_snapshots_and_orphans_are_pruned(app_ctx):
    now = app_ctx._utcnow()
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    tracked = make_tracked(app_ctx, MINE, alice.id)
    rival = add_rival(app_ctx, tracked)
    old = now - timedelta(days=app_ctx.config.WEBSITE_RETENTION_DAYS + 1)
    app_ctx.db.session.add_all([
        app_ctx.CompetitorSnapshot(competitor_id=rival.id, user_id=alice.id, created_at=old, checks_json='[]'),
        app_ctx.CompetitorSnapshot(competitor_id=rival.id, user_id=alice.id, created_at=now, checks_json='[]'),
        app_ctx.Competitor(tracked_id=tracked.id, user_id=999, url='https://ghost.test/')])   # its account is gone
    app_ctx.db.session.commit()
    app_ctx._prune_old_data(now)
    assert app_ctx.CompetitorSnapshot.query.count() == 1
    assert [c.url for c in app_ctx.Competitor.query] == [THEIRS]


def test_backups_are_scrubbed_of_competitors_too(app_ctx, tmp_path):
    import sqlite3

    import backup
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    add_rival(app_ctx, make_tracked(app_ctx, MINE, alice.id), scores=(1, 2, 3))
    snapshot = tmp_path / 'b.db'
    backup._snapshot(backup.database_path(app_ctx.db.engine), snapshot)
    assert backup.scrub_account(snapshot, 'alice@example.com') is True
    db = sqlite3.connect(snapshot)
    try:
        assert db.execute('SELECT (SELECT count(*) FROM competitor), (SELECT count(*) FROM competitor_snapshot)').fetchone() == (0, 0)
    finally:
        db.close()
    assert b'python.org' not in snapshot.read_bytes()


# ---- in the digest

def test_the_digest_says_how_the_competitors_compare(app_ctx):
    import digest
    alice = app_ctx.create_user('alice@example.com', PASSWORD)[0]
    tracked = make_tracked(app_ctx, MINE, alice.id)
    my_run(app_ctx, user_id=alice.id, checks=[('seo', 'title', 'Title tag', 'fail')])
    add_rival(app_ctx, tracked, scores=(90, 50, 70), checks=[('seo', 'title', 'Title tag', 'pass')])
    [entry] = digest.build_digest(alice, 'weekly')
    lines = digest.render_lines([entry])
    assert any(line.startswith('  Versus competitors: python.org leads on SEO by 30.') for line in lines)
    assert any('Title tag' in line for line in lines)
