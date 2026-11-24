"""Compare analyzes several sites at once, without changing what it returns."""
import threading
import time

import requests

from tests.helpers import full_result

SITES = ['https://a.example', 'https://b.example', 'https://c.example', 'https://d.example']


def make_job(app_ctx):
    job = app_ctx._new_job('compare')
    return job.id


def finished(app_ctx, job_id):
    app_ctx.db.session.expire_all()
    return app_ctx.db.session.get(app_ctx.Job, job_id)


class Probe:
    """A stand-in for analyze_website that records how many analyses ran at the same moment."""

    def __init__(self, delay=0.15, behaviour=None):
        self.delay, self.behaviour = delay, behaviour or {}
        self.running = self.peak = 0
        self.lock = threading.Lock()
        self.order_started = []

    def __call__(self, url, allow_partial=False, progress=None):
        with self.lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
            self.order_started.append(url)
        try:
            time.sleep(self.behaviour.get(url, self.delay))
            outcome = self.behaviour.get(('raise', url))
            if outcome:
                raise outcome
            return full_result()
        finally:
            with self.lock:
                self.running -= 1


def run(app_ctx, monkeypatch, probe, urls=SITES, parallelism=2):
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', probe)
    monkeypatch.setattr(app_ctx.config, 'COMPARE_PARALLELISM', parallelism)
    job_id = make_job(app_ctx)
    app_ctx._run_compare_job(job_id, urls)
    return finished(app_ctx, job_id)


def test_sites_are_analyzed_two_at_a_time_by_default(app_ctx, monkeypatch):
    probe = Probe()
    job = run(app_ctx, monkeypatch, probe)
    assert job.status == 'done' and probe.peak == 2


def test_parallelism_can_be_set_to_one_for_small_machines(app_ctx, monkeypatch):
    probe = Probe(delay=0.05)
    job = run(app_ctx, monkeypatch, probe, parallelism=1)
    assert job.status == 'done' and probe.peak == 1


def test_parallelism_never_exceeds_the_number_of_sites(app_ctx, monkeypatch):
    probe = Probe()
    run(app_ctx, monkeypatch, probe, urls=SITES[:2], parallelism=10)
    assert probe.peak == 2


def test_four_sites_really_are_analyzed_at_the_same_time(app_ctx, monkeypatch):
    """No stopwatch (a timing comparison failed at random on busy CI machines): every analysis waits for the other
    three, so the job can only finish if all four run together."""
    barrier = threading.Barrier(4, timeout=15)

    def analyze(url, allow_partial=False, progress=None):
        barrier.wait()  # raises BrokenBarrierError, so the job fails, if the others never arrive
        return full_result()

    job = run(app_ctx, monkeypatch, analyze, parallelism=4)
    assert job.status == 'done' and barrier.n_waiting == 0


def test_one_at_a_time_never_overlaps_so_the_barrier_would_break(app_ctx, monkeypatch):
    """The counterpart: with parallelism 1 the same barrier cannot be met, which is what the test above rules out."""
    barrier = threading.Barrier(2, timeout=0.3)

    def analyze(url, allow_partial=False, progress=None):
        barrier.wait()
        return full_result()

    job = run(app_ctx, monkeypatch, analyze, urls=SITES[:2], parallelism=1)
    assert job.status == 'error'


def test_results_keep_the_order_the_urls_were_given_in(app_ctx, monkeypatch):
    # the first site is the slowest, so it finishes last
    import json
    job = run(app_ctx, monkeypatch, Probe(behaviour={SITES[0]: 0.5, SITES[1]: 0.05}), urls=SITES[:3])
    assert [r['url'] for r in json.loads(job.result_data)['results']] == SITES[:3]


def test_an_unreadable_site_does_not_sink_the_others(app_ctx, monkeypatch):
    import json
    probe = Probe(behaviour={('raise', SITES[1]): requests.ConnectionError('down')})
    job = run(app_ctx, monkeypatch, probe, urls=SITES[:3])
    results = json.loads(job.result_data)['results']
    assert job.status == 'done'
    assert ['result' in r for r in results] == [True, False, True]
    assert 'connect' in results[1]['error'].lower()


def test_every_site_failing_fails_the_job_with_the_reasons(app_ctx, monkeypatch):
    probe = Probe(behaviour={('raise', u): requests.Timeout() for u in SITES[:2]})
    job = run(app_ctx, monkeypatch, probe, urls=SITES[:2])
    assert job.status == 'error' and 'None of the sites could be analyzed' in job.error


def test_an_unexpected_bug_in_one_site_fails_the_job_and_is_logged(app_ctx, monkeypatch, caplog):
    probe = Probe(behaviour={('raise', SITES[0]): ValueError('boom')})
    job = run(app_ctx, monkeypatch, probe, urls=SITES[:2])
    assert job.status == 'error' and 'boom' in job.error
    assert any(r.exc_info and 'boom' in str(r.exc_info[1]) for r in caplog.records)


def test_each_site_is_saved_to_history_for_the_account_that_asked(app_ctx, monkeypatch):
    user = app_ctx.create_user('alice@example.com', 'a long enough password')[0]
    job = app_ctx._new_job('compare')
    job.user_id = user.id
    app_ctx.db.session.commit()
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', Probe(delay=0.02))
    app_ctx._run_compare_job(job.id, SITES[:3])
    assert sorted(w.url for w in app_ctx.Website.query.all()) == sorted(SITES[:3])
    assert {w.user_id for w in app_ctx.Website.query.all()} == {user.id}


def test_partial_results_are_returned_but_not_saved(app_ctx, monkeypatch):
    from tests.helpers import partial_result

    def analyzer(url, allow_partial=False, progress=None):
        return partial_result() if url == SITES[0] else full_result()

    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', analyzer)
    job_id = make_job(app_ctx)
    app_ctx._run_compare_job(job_id, SITES[:2])
    assert [w.url for w in app_ctx.Website.query.all()] == [SITES[1]]


def test_progress_is_cleared_when_the_job_ends(app_ctx, monkeypatch):
    job = run(app_ctx, monkeypatch, Probe(delay=0.02), urls=SITES[:2])
    assert job.stage is None and job.finished_at is not None
