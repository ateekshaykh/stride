"""Running more than one process against one database: shared rate limits, one winner per scheduled
crawl, and several processes starting at the same moment."""
import subprocess
import sys
import textwrap
import threading
from datetime import timedelta

import pytest
from sqlalchemy import MetaData, create_engine
from sqlalchemy.exc import IntegrityError, OperationalError

from rate_limit import DbRateLimiter, rate_hit_table

PUBLIC = 'https://example.com'


# ---- rate limits are shared

def test_two_engines_on_one_database_share_one_budget(tmp_path):
    """Two engines on one file behave as two processes: the second sees the first's hits."""
    url = f'sqlite:///{(tmp_path / "shared.db").as_posix()}'
    metadata = MetaData()
    table = rate_hit_table(metadata)
    first, second = create_engine(url), create_engine(url)
    metadata.create_all(first)
    process_a = DbRateLimiter(table, lambda: first)
    process_b = DbRateLimiter(table, lambda: second)
    assert process_a.hit('k', 3, 3600) is None
    assert process_b.hit('k', 3, 3600) is None
    assert process_a.hit('k', 3, 3600) is None
    assert process_b.hit('k', 3, 3600) is not None  # the budget is spent across both


def test_real_separate_processes_share_one_budget(tmp_path):
    db_url = f'sqlite:///{(tmp_path / "procs.db").as_posix()}'
    script = textwrap.dedent('''
        import sys
        from sqlalchemy import MetaData, create_engine
        from rate_limit import DbRateLimiter, rate_hit_table
        metadata = MetaData()
        table = rate_hit_table(metadata)
        engine = create_engine(sys.argv[1])
        metadata.create_all(engine)
        limiter = DbRateLimiter(table, lambda: engine)
        print(sum(limiter.hit('shared', 5, 3600) is None for _ in range(4)))
    ''')

    def run():
        return int(subprocess.run([sys.executable, '-c', script, db_url], capture_output=True, text=True,
                                  check=True, cwd='.').stdout)

    # Sequential, so the count is exact: a per-process limiter would let both through (4 + 4).
    assert run() == 4
    assert run() == 1  # only one slot of the shared limit of 5 was left


def test_the_app_limits_through_the_database(app_ctx):
    assert app_ctx.limiter.hit('probe', 1, 3600) is None
    assert app_ctx.db.session.execute(app_ctx.RateHit.select()).first() is not None
    assert app_ctx.limiter.hit('probe', 1, 3600) is not None


# ---- scheduled crawls

def make_tracked(app_ctx, last_run_ago=None):
    tracked = app_ctx.TrackedUrl(url=PUBLIC, frequency='daily')
    if last_run_ago is not None:
        tracked.last_run_at = app_ctx._utcnow() - last_run_ago
    app_ctx.db.session.add(tracked)
    app_ctx.db.session.commit()
    return tracked


def test_a_due_crawl_is_claimed_exactly_once(app_ctx):
    tracked = make_tracked(app_ctx, last_run_ago=timedelta(days=2))
    delta = timedelta(days=1)
    now = app_ctx._utcnow()
    assert app_ctx._claim_crawl(tracked.id, delta, now) is True
    assert app_ctx._claim_crawl(tracked.id, delta, now) is False  # the second process finds it taken


def test_a_crawl_that_is_not_due_cannot_be_claimed(app_ctx):
    tracked = make_tracked(app_ctx, last_run_ago=timedelta(hours=1))
    assert app_ctx._claim_crawl(tracked.id, timedelta(days=1), app_ctx._utcnow()) is False


def test_a_never_run_url_can_be_claimed(app_ctx):
    tracked = make_tracked(app_ctx)
    assert app_ctx._claim_crawl(tracked.id, timedelta(days=1), app_ctx._utcnow()) is True


def test_many_schedulers_at_once_crawl_each_url_once(app_ctx, monkeypatch):
    make_tracked(app_ctx, last_run_ago=timedelta(days=2))
    crawled = []
    lock = threading.Lock()

    def crawl(tracked_id):
        with lock:
            crawled.append(tracked_id)

    monkeypatch.setattr(app_ctx.tracking, '_crawl_tracked_url', crawl)
    threads = [threading.Thread(target=app_ctx._run_due_scheduled_crawls) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(crawled) == 1


# ---- processes starting together

def test_a_lost_race_to_store_the_session_key_is_tolerated(app_ctx, monkeypatch):
    monkeypatch.delenv('APP_SECRET_KEY', raising=False)
    app_ctx.db.session.execute(app_ctx.AppSetting.__table__.delete())
    app_ctx.db.session.commit()
    real_get, looked = app_ctx.db.session.get, []

    def get(model, key):
        looked.append(key)
        if len(looked) == 1:
            # a second process stores its key just after this one looked and found none
            with app_ctx.db.engine.begin() as conn:
                conn.execute(app_ctx.AppSetting.__table__.insert().values(key='secret_key', value='rivals-key'))
            return None
        return real_get(model, key)

    monkeypatch.setattr(app_ctx.db.session, 'get', get)
    app_ctx._use_stored_secret_key()
    assert app_ctx.app.secret_key == 'rivals-key'  # adopted the winner's key instead of failing


@pytest.mark.parametrize('message', [
    'table user already exists', 'duplicate column name: report_id', 'no such table: tracked_url_old',
])
def test_schema_steps_another_process_just_did_are_tolerated(app_ctx, monkeypatch, message):
    def raced(*args, **kwargs):
        raise OperationalError('ALTER', {}, Exception(message))

    monkeypatch.setattr(app_ctx.schema, '_add_missing_columns', raced)
    app_ctx.prepare_database()  # does not raise


def test_a_real_schema_error_still_fails_the_start(app_ctx, monkeypatch):
    def broken(*args, **kwargs):
        raise OperationalError('ALTER', {}, Exception('disk I/O error'))

    monkeypatch.setattr(app_ctx.schema, '_add_missing_columns', broken)
    with pytest.raises(OperationalError):
        app_ctx.prepare_database()


def test_a_lost_race_to_stamp_the_baseline_migration_is_tolerated(app_ctx, monkeypatch):
    def raced(*args, **kwargs):
        raise IntegrityError('INSERT', {}, Exception('UNIQUE constraint failed: alembic_version.version_num'))

    monkeypatch.setattr(app_ctx.schema, '_run_migrations', raced)
    app_ctx.prepare_database()  # does not raise
