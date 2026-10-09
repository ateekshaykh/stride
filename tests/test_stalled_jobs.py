"""Jobs that nobody is working on any more are failed instead of left "running" forever."""
import json
import threading
from datetime import timedelta

import pytest

from tests.helpers import full_result

PUBLIC = 'https://example.com'


def add_job(app_ctx, status='running', minutes_since_sign_of_life=0, kind='analyze', updated=True):
    now = app_ctx._utcnow()
    job = app_ctx._new_job(kind, PUBLIC if kind == 'analyze' else None)
    job.status = status
    job.created_at = now - timedelta(minutes=minutes_since_sign_of_life)
    job.updated_at = (now - timedelta(minutes=minutes_since_sign_of_life)) if updated else None
    job.stage = 'Measuring Core Web Vitals' if status == 'running' else None
    app_ctx.db.session.commit()
    return job.id


def job_of(app_ctx, job_id):
    app_ctx.db.session.expire_all()
    return app_ctx.db.session.get(app_ctx.Job, job_id)


# ---- the sweep

def test_a_running_job_that_has_gone_silent_is_failed(app_ctx):
    job_id = add_job(app_ctx, 'running', minutes_since_sign_of_life=app_ctx.JOB_STALL_MINUTES + 1)
    assert app_ctx._fail_stalled_jobs() == 1
    job = job_of(app_ctx, job_id)
    assert job.status == 'error' and 'interrupted' in job.error and 'run it again' in job.error
    assert job.stage is None and job.finished_at is not None


def test_a_running_job_that_is_still_moving_is_left_alone(app_ctx):
    job_id = add_job(app_ctx, 'running', minutes_since_sign_of_life=app_ctx.JOB_STALL_MINUTES - 1)
    assert app_ctx._fail_stalled_jobs() == 0
    assert job_of(app_ctx, job_id).status == 'running'


def test_a_job_that_never_got_a_worker_is_failed_after_the_longer_wait(app_ctx):
    waiting_too_long = add_job(app_ctx, 'queued', app_ctx.JOB_QUEUE_MINUTES + 1)
    still_fair = add_job(app_ctx, 'queued', app_ctx.JOB_STALL_MINUTES + 5)   # a long queue is not a dead job
    app_ctx._fail_stalled_jobs()
    assert job_of(app_ctx, waiting_too_long).status == 'error'
    assert job_of(app_ctx, still_fair).status == 'queued'


@pytest.mark.parametrize('status', ['done', 'error'])
def test_finished_jobs_are_never_touched(app_ctx, status):
    job_id = add_job(app_ctx, status, minutes_since_sign_of_life=10_000)
    job = job_of(app_ctx, job_id)
    job.result_data = json.dumps({'ok': True})
    job.error = 'original'
    app_ctx.db.session.commit()
    assert app_ctx._fail_stalled_jobs() == 0
    assert job_of(app_ctx, job_id).error == 'original' and job_of(app_ctx, job_id).status == status


def test_rows_from_before_the_updated_at_column_fall_back_to_their_creation_time(app_ctx):
    job_id = add_job(app_ctx, 'running', app_ctx.JOB_STALL_MINUTES + 1, updated=False)
    assert job_of(app_ctx, job_id).updated_at is None
    assert app_ctx._fail_stalled_jobs() == 1


def test_both_kinds_of_job_are_swept(app_ctx):
    ids = [add_job(app_ctx, 'running', 999, kind=k) for k in ('analyze', 'compare')]
    assert app_ctx._fail_stalled_jobs() == 2
    assert [job_of(app_ctx, i).status for i in ids] == ['error', 'error']


def test_the_waits_are_settings(app_ctx, monkeypatch):
    job_id = add_job(app_ctx, 'running', minutes_since_sign_of_life=3)
    monkeypatch.setattr(app_ctx.config, 'JOB_STALL_MINUTES', 2)
    assert app_ctx._fail_stalled_jobs() == 1
    assert job_of(app_ctx, job_id).status == 'error'


def test_reporting_progress_keeps_a_job_alive(app_ctx):
    job_id = add_job(app_ctx, 'running', minutes_since_sign_of_life=app_ctx.JOB_STALL_MINUTES + 1)
    job = app_ctx.db.session.get(app_ctx.Job, job_id)
    app_ctx._job_progress(job)('Writing recommendations')   # a sign of life, just in time
    assert app_ctx._fail_stalled_jobs() == 0
    assert job_of(app_ctx, job_id).status == 'running'


def test_several_sweeps_at_once_fail_each_job_exactly_once(app_ctx):
    for _ in range(5):
        add_job(app_ctx, 'running', 999)
    counts, lock = [], threading.Lock()

    def sweep():
        with app_ctx.app.app_context():
            count = app_ctx._fail_stalled_jobs()
            with lock:
                counts.append(count)

    threads = [threading.Thread(target=sweep) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(counts) == 5   # six processes sweeping, five dead jobs, each failed once


def test_starting_the_server_sweeps_what_the_last_run_left_behind(app_ctx):
    job_id = add_job(app_ctx, 'running', 999)
    app_ctx.prepare_database()
    assert job_of(app_ctx, job_id).status == 'error'


def test_the_sweep_is_scheduled(appmod, monkeypatch):
    jobs = []

    class FakeScheduler:
        def add_job(self, func, trigger, **kwargs):
            jobs.append((func.__name__, kwargs))

        def start(self):
            pass

    monkeypatch.setattr(appmod.maintenance, 'BackgroundScheduler', FakeScheduler)
    appmod.start_scheduler()
    assert ('_run_fail_stalled', {'minutes': 5}) in jobs


def test_a_failing_sweep_does_not_crash_the_scheduler_thread(app_ctx, monkeypatch, caplog):
    monkeypatch.setattr(app_ctx.maintenance, '_fail_stalled_jobs', lambda: (_ for _ in ()).throw(RuntimeError('db locked')))
    app_ctx._run_fail_stalled()  # must not raise
    assert any('stalled jobs failed' in r.message for r in caplog.records)


# ---- what people see

def test_a_failed_stalled_job_shows_the_reason_on_its_report_page(client, app_ctx):
    job_id = add_job(app_ctx, 'running', 999)
    app_ctx._fail_stalled_jobs()
    public_id = job_of(app_ctx, job_id).public_id
    body = client.get(f'/reports/{public_id}').get_json()
    assert body['status'] == 'error' and 'interrupted' in body['error']
    assert client.get(f'/jobs/{job_id}').get_json()['status'] == 'error'


def test_a_job_failed_by_the_sweep_can_still_be_completed_by_a_worker_that_was_only_slow(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda url, allow_partial=False, progress=None: full_result())
    job_id = add_job(app_ctx, 'running', 999)
    app_ctx._fail_stalled_jobs()
    app_ctx._run_analyze_job(job_id, PUBLIC)   # the worker was alive after all; a real result beats an error
    assert job_of(app_ctx, job_id).status == 'done'


# ---- jobs this process is running when it is told to stop

def test_accepting_a_job_marks_it_as_in_flight(client, app_ctx):
    queued = client.post('/analyze', json={'param_name': PUBLIC}).get_json()
    assert queued['jobId'] in app_ctx._jobs_in_flight


def test_a_finished_job_is_no_longer_in_flight(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', lambda url, allow_partial=False, progress=None: full_result())
    job_id = add_job(app_ctx, 'queued', 0)
    app_ctx._expect_job(job_id)
    app_ctx._run_analyze_job(job_id, PUBLIC)
    assert job_id not in app_ctx._jobs_in_flight
    assert app_ctx.interrupt_my_jobs() == 0 and job_of(app_ctx, job_id).status == 'done'


def test_a_job_that_crashes_is_still_released(app_ctx, monkeypatch):
    def boom(*args, **kwargs):
        raise KeyboardInterrupt  # not an Exception: nothing in the runner catches it

    monkeypatch.setattr(app_ctx.performance_analyzer, 'analyze_website', boom)
    job_id = add_job(app_ctx, 'queued', 0)
    app_ctx._expect_job(job_id)
    with pytest.raises(KeyboardInterrupt):
        app_ctx._run_analyze_job(job_id, PUBLIC)
    assert job_id not in app_ctx._jobs_in_flight


def test_stopping_fails_this_processs_running_jobs_at_once_and_only_those(client, app_ctx):
    mine = client.post('/analyze', json={'param_name': PUBLIC}).get_json()['jobId']
    someone_elses = add_job(app_ctx, 'running', 0)      # another process's job: not in this process's set
    finished = add_job(app_ctx, 'done', 0)
    assert app_ctx.interrupt_my_jobs() == 1
    assert job_of(app_ctx, mine).status == 'error' and 'interrupted' in job_of(app_ctx, mine).error
    assert job_of(app_ctx, someone_elses).status == 'running'
    assert job_of(app_ctx, finished).status == 'done'


def test_interrupting_with_nothing_running_is_a_no_op(app_ctx):
    assert app_ctx.interrupt_my_jobs() == 0


def test_shutdown_now_fails_the_jobs_and_then_exits(client, app_ctx):
    job_id = client.post('/analyze', json={'param_name': PUBLIC}).get_json()['jobId']
    exits = []
    app_ctx.shutdown_now(exit_process=exits.append)
    assert job_of(app_ctx, job_id).status == 'error'
    assert exits == [0]


def test_shutdown_still_exits_if_marking_the_jobs_fails(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.jobs, 'interrupt_my_jobs', lambda: (_ for _ in ()).throw(RuntimeError('db gone')))
    exits = []
    app_ctx.shutdown_now(exit_process=exits.append)
    assert exits == [0]


def test_wsgi_installs_the_sigterm_handler():
    import pathlib
    source = (pathlib.Path(__file__).resolve().parent.parent / 'wsgi.py').read_text(encoding='utf-8')
    assert 'signal.SIGTERM' in source and 'shutdown_now' in source
