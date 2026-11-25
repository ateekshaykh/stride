"""Backups and restores of the SQLite database."""
import os
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

import backup
import manage

NOW = datetime(2026, 10, 8, 12, 0, 0)


def make_database(path, rows=3, wal=True):
    """A small database shaped enough like the app's to pass its checks."""
    db = sqlite3.connect(path)
    if wal:
        db.execute('PRAGMA journal_mode=WAL')
    db.execute('CREATE TABLE website (id INTEGER PRIMARY KEY, url TEXT)')
    db.execute('CREATE TABLE job (id INTEGER PRIMARY KEY, status TEXT)')
    db.executemany('INSERT INTO website (url) VALUES (?)', [(f'https://site{i}.example',) for i in range(rows)])
    db.commit()
    return db


def urls_in(path):
    db = sqlite3.connect(path)
    try:
        return [r[0] for r in db.execute('SELECT url FROM website ORDER BY id')]
    finally:
        db.close()


# ---- taking a backup

def test_a_backup_is_a_complete_copy_of_the_data(tmp_path):
    live = make_database(tmp_path / 'live.db', rows=5)
    path = backup.create_backup(tmp_path / 'live.db', tmp_path / 'backups', now=NOW)
    assert path.name == 'analysis-20261008-120000.db'
    assert urls_in(path) == [f'https://site{i}.example' for i in range(5)]
    live.close()


def test_a_backup_includes_changes_still_sitting_in_the_wal_file(tmp_path):
    live = make_database(tmp_path / 'live.db')
    live.execute("INSERT INTO website (url) VALUES ('https://only-in-the-wal.example')")
    live.commit()
    assert (tmp_path / 'live.db-wal').stat().st_size > 0  # not yet merged into the main file
    path = backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW)
    assert 'https://only-in-the-wal.example' in urls_in(path)  # a plain file copy would have missed this
    live.close()


def test_a_backup_taken_while_the_app_is_writing_is_still_consistent(tmp_path):
    live = make_database(tmp_path / 'live.db', rows=1)
    stop = threading.Event()
    errors = []

    def writer():
        db = sqlite3.connect(tmp_path / 'live.db', timeout=30)
        n = 0
        while not stop.is_set():
            try:
                db.execute('INSERT INTO website (url) VALUES (?)', (f'https://busy{n}.example',))
                db.commit()
                n += 1
            except sqlite3.Error as exc:  # pragma: no cover - only if the backup starved the writer
                errors.append(exc)
        db.close()

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        paths = [backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW + timedelta(seconds=i))
                 for i in range(5)]
    finally:
        stop.set()
        thread.join()
    assert errors == []
    for path in paths:
        backup.verify_database(path)  # integrity_check passes on every snapshot
    sizes = [len(urls_in(p)) for p in paths]
    assert sizes == sorted(sizes)  # later snapshots never have fewer rows
    live.close()


def test_the_backup_appears_only_once_it_has_been_checked(tmp_path, monkeypatch):
    make_database(tmp_path / 'live.db').close()

    def corrupt(path):
        raise backup.BackupError('integrity check failed')

    monkeypatch.setattr(backup, 'verify_database', corrupt)
    with pytest.raises(backup.BackupError):
        backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW)
    assert list((tmp_path / 'b').iterdir()) == []  # neither a final file nor a leftover partial one


def test_an_existing_backup_is_never_overwritten(tmp_path):
    make_database(tmp_path / 'live.db').close()
    backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW)
    with pytest.raises(backup.BackupError, match='already exists'):
        backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW)


@pytest.mark.skipif(os.name == 'nt', reason='Windows does not use Unix file modes')
def test_backups_are_readable_only_by_their_owner(tmp_path):
    make_database(tmp_path / 'live.db').close()
    path = backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW)
    assert path.stat().st_mode & 0o777 == 0o600  # it holds password hashes and the session key


def test_a_missing_database_is_reported(tmp_path):
    with pytest.raises(backup.BackupError, match='No database file'):
        backup.create_backup(tmp_path / 'nothing.db', tmp_path / 'b', now=NOW)


def test_only_sqlite_databases_can_be_backed_up_this_way():
    with pytest.raises(backup.BackupError, match='pg_dump'):
        backup.database_path(_FakeEngine('postgresql'))
    with pytest.raises(backup.BackupError, match='in memory'):
        backup.database_path(create_engine('sqlite://'))


class _FakeEngine:
    def __init__(self, dialect):
        self.dialect = type('D', (), {'name': dialect})()
        self.url = type('U', (), {'database': 'db'})()


# ---- rotation

def test_only_the_newest_backups_are_kept(tmp_path):
    make_database(tmp_path / 'live.db').close()
    for i in range(6):
        backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW + timedelta(days=i), keep=3)
    names = [p.name for p in backup.list_backups(tmp_path / 'b')]
    assert names == ['analysis-20261011-120000.db', 'analysis-20261012-120000.db', 'analysis-20261013-120000.db']


def test_rotation_leaves_other_files_alone(tmp_path):
    make_database(tmp_path / 'live.db').close()
    (tmp_path / 'b').mkdir()
    (tmp_path / 'b' / 'notes.txt').write_text('mine')
    (tmp_path / 'b' / 'analysis-manual-copy.db').write_text('mine too')
    for i in range(3):
        backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW + timedelta(days=i), keep=1)
    assert (tmp_path / 'b' / 'notes.txt').exists() and (tmp_path / 'b' / 'analysis-manual-copy.db').exists()
    assert len(backup.list_backups(tmp_path / 'b')) == 1


def test_the_age_of_the_newest_backup(tmp_path):
    make_database(tmp_path / 'live.db').close()
    assert backup.newest_backup_age(tmp_path / 'b', now=NOW) is None
    backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW - timedelta(hours=5))
    assert backup.newest_backup_age(tmp_path / 'b', now=NOW) == 5 * 3600


# ---- restoring

def test_restoring_brings_back_the_old_data_and_keeps_what_it_replaced(tmp_path):
    live = make_database(tmp_path / 'live.db', rows=2)
    snapshot = backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW)
    live.execute("INSERT INTO website (url) VALUES ('https://added-after-the-backup.example')")
    live.commit()
    live.close()

    safety = backup.restore_backup(snapshot, tmp_path / 'live.db', now=NOW + timedelta(hours=1))
    assert urls_in(tmp_path / 'live.db') == ['https://site0.example', 'https://site1.example']
    assert 'https://added-after-the-backup.example' in urls_in(safety)  # the undo
    assert safety.name == 'live.db.before-restore-20261008-130000'


def test_restoring_removes_old_wal_and_shm_files_so_nothing_is_replayed_over_it(tmp_path):
    live = make_database(tmp_path / 'live.db', rows=1)
    snapshot = backup.create_backup(tmp_path / 'live.db', tmp_path / 'b', now=NOW)
    live.execute("INSERT INTO website (url) VALUES ('https://stale.example')")
    live.commit()
    assert (tmp_path / 'live.db-wal').exists()
    live.close()
    (tmp_path / 'live.db-wal').write_bytes(b'x' * 100)  # a stale log that must not be replayed
    (tmp_path / 'live.db-shm').write_bytes(b'x' * 100)
    backup.restore_backup(snapshot, tmp_path / 'live.db')
    assert urls_in(tmp_path / 'live.db') == ['https://site0.example']


def test_restoring_into_a_place_with_no_database_yet(tmp_path):
    make_database(tmp_path / 'old.db', rows=2).close()
    snapshot = backup.create_backup(tmp_path / 'old.db', tmp_path / 'b', now=NOW)
    assert backup.restore_backup(snapshot, tmp_path / 'new' / 'fresh.db') is None
    assert len(urls_in(tmp_path / 'new' / 'fresh.db')) == 2


def test_a_file_that_is_not_a_database_is_refused_and_nothing_changes(tmp_path):
    live = make_database(tmp_path / 'live.db', rows=2)
    live.close()
    (tmp_path / 'junk.db').write_text('this is not sqlite')
    with pytest.raises(backup.BackupError):
        backup.restore_backup(tmp_path / 'junk.db', tmp_path / 'live.db')
    assert len(urls_in(tmp_path / 'live.db')) == 2
    assert [p.name for p in tmp_path.iterdir() if 'before-restore' in p.name] == []


def test_another_programs_sqlite_file_is_refused(tmp_path):
    make_database(tmp_path / 'live.db').close()
    other = sqlite3.connect(tmp_path / 'other.db')
    other.execute('CREATE TABLE unrelated (x)')
    other.commit()
    other.close()
    with pytest.raises(backup.BackupError, match='does not look like this app'):
        backup.restore_backup(tmp_path / 'other.db', tmp_path / 'live.db')


def test_a_missing_backup_file_is_reported(tmp_path):
    with pytest.raises(backup.BackupError, match='No backup file'):
        backup.restore_backup(tmp_path / 'gone.db', tmp_path / 'live.db')


def test_restoring_a_file_over_itself_is_refused(tmp_path):
    make_database(tmp_path / 'live.db').close()
    with pytest.raises(backup.BackupError, match='same file'):
        backup.restore_backup(tmp_path / 'live.db', tmp_path / 'live.db')


# ---- the app's own database and its scheduled backup

def app_database(app_ctx):
    return backup.database_path(app_ctx.db.engine)


def test_the_apps_database_can_be_backed_up_while_in_use(app_ctx, tmp_path):
    app_ctx.create_user('alice@example.com', 'correct horse battery')
    path = backup.create_backup(app_database(app_ctx), tmp_path / 'b', now=NOW)
    db = sqlite3.connect(path)
    assert db.execute('SELECT email FROM user').fetchall() == [('alice@example.com',)]
    db.close()


def test_the_scheduled_backup_is_off_without_a_backup_dir(app_ctx, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'BACKUP_DIR', '')
    assert app_ctx._run_backup() is None


def test_the_scheduled_backup_makes_one_then_waits_a_day(app_ctx, tmp_path, monkeypatch):
    monkeypatch.setattr(app_ctx.config, 'BACKUP_DIR', str(tmp_path / 'auto'))
    first = app_ctx._run_backup()
    assert first and first.exists()
    assert app_ctx._run_backup() is None  # the newest is minutes old: nothing to do
    assert len(backup.list_backups(tmp_path / 'auto')) == 1


def test_the_scheduled_backup_catches_up_when_the_newest_is_old(app_ctx, tmp_path, monkeypatch):
    directory = tmp_path / 'auto'
    monkeypatch.setattr(app_ctx.config, 'BACKUP_DIR', str(directory))
    backup.create_backup(app_database(app_ctx), directory, now=datetime.now() - timedelta(hours=30))
    assert app_ctx._run_backup() is not None
    assert len(backup.list_backups(directory)) == 2


def test_the_scheduled_backup_keeps_only_the_configured_number(app_ctx, tmp_path, monkeypatch):
    directory = tmp_path / 'auto'
    monkeypatch.setattr(app_ctx.config, 'BACKUP_DIR', str(directory))
    monkeypatch.setattr(app_ctx.config, 'BACKUP_KEEP', 2)
    for days in (5, 4, 3):
        backup.create_backup(app_database(app_ctx), directory, now=datetime.now() - timedelta(days=days))
    app_ctx._run_backup()
    assert len(backup.list_backups(directory)) == 2


def test_a_failing_scheduled_backup_is_logged_and_does_not_raise(app_ctx, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(app_ctx.config, 'BACKUP_DIR', str(tmp_path / 'auto'))
    monkeypatch.setattr(backup, 'create_backup', lambda *a, **k: (_ for _ in ()).throw(OSError('disk full')))
    assert app_ctx._run_backup() is None
    assert any('scheduled backup failed' in r.message for r in caplog.records)


def test_the_backup_job_is_scheduled_only_when_a_backup_dir_is_set(appmod, monkeypatch):
    names = []

    class FakeScheduler:
        def add_job(self, func, trigger, **kwargs):
            names.append(func.__name__)

        def start(self):
            pass

    monkeypatch.setattr(appmod.maintenance, 'BackgroundScheduler', FakeScheduler)
    monkeypatch.setattr(appmod.config, 'BACKUP_DIR', '')
    appmod.start_scheduler()
    assert '_run_backup' not in names
    monkeypatch.setattr(appmod.config, 'BACKUP_DIR', '/data/backups')
    appmod.start_scheduler()
    assert '_run_backup' in names


# ---- manage.py backup / restore

def run(argv, monkeypatch, answer=''):
    monkeypatch.setattr('builtins.input', lambda prompt='': answer)
    return manage.main(argv)


def test_manage_backup_writes_a_file_and_says_where(app_ctx, tmp_path, monkeypatch, capsys):
    assert run(['backup', '--to', str(tmp_path / 'out')], monkeypatch) == 0
    out = capsys.readouterr().out
    [path] = backup.list_backups(tmp_path / 'out')
    assert str(path) in out and 'password hashes' in out


def test_manage_backup_can_rotate(app_ctx, tmp_path, monkeypatch):
    directory = tmp_path / 'out'
    for days in (3, 2, 1):
        backup.create_backup(app_database(app_ctx), directory, now=datetime.now() - timedelta(days=days))
    assert run(['backup', '--to', str(directory), '--keep', '2'], monkeypatch) == 0
    assert len(backup.list_backups(directory)) == 2


def test_manage_backup_uses_backup_dir_when_no_target_is_given(app_ctx, tmp_path, monkeypatch):
    monkeypatch.setenv('BACKUP_DIR', str(tmp_path / 'from-env'))
    assert run(['backup'], monkeypatch) == 0
    assert len(backup.list_backups(tmp_path / 'from-env')) == 1


def test_manage_restore_needs_confirmation(app_ctx, tmp_path, monkeypatch, capsys):
    snapshot = backup.create_backup(app_database(app_ctx), tmp_path / 'b', now=NOW)
    assert run(['restore', str(snapshot)], monkeypatch, answer='no') == 1
    assert 'nothing changed' in capsys.readouterr().out


def test_manage_restore_refuses_a_bad_file_before_asking(app_ctx, tmp_path, monkeypatch, capsys):
    (tmp_path / 'junk.db').write_text('not a database')
    asked = []
    monkeypatch.setattr('builtins.input', lambda prompt='': asked.append(prompt) or 'restore')
    assert manage.main(['restore', str(tmp_path / 'junk.db')]) == 1
    assert asked == [] and 'Error' in capsys.readouterr().err


def test_a_full_backup_and_restore_through_the_command_line(tmp_path):
    """Run as separate programs, the way an administrator would, against a database of its own."""
    database = tmp_path / 'app.db'
    env = {**os.environ, 'DATABASE_URL': f'sqlite:///{database.as_posix()}', 'APP_SECRET_KEY': 'k'}
    root = Path(__file__).resolve().parent.parent

    def manage_run(*args, stdin=None):
        return subprocess.run([sys.executable, 'manage.py', *args], cwd=root, env=env, input=stdin,
                              capture_output=True, text=True, timeout=120)

    assert manage_run('create-user', 'alice@example.com', '--password-stdin', stdin='a long enough password\n').returncode == 0
    made = manage_run('backup', '--to', str(tmp_path / 'b'))
    assert made.returncode == 0, made.stderr
    assert manage_run('create-user', 'bob@example.com', '--password-stdin', stdin='another long password\n').returncode == 0
    assert 'bob@example.com' in manage_run('list-users').stdout

    [snapshot] = backup.list_backups(tmp_path / 'b')
    restored = manage_run('restore', str(snapshot), '--yes')
    assert restored.returncode == 0, restored.stderr
    users = manage_run('list-users').stdout
    assert 'alice@example.com' in users and 'bob@example.com' not in users   # bob was added after the backup
    assert [p for p in tmp_path.iterdir() if 'before-restore' in p.name]      # and the undo copy exists


# ---- deleted accounts stay deleted after a restore

def test_restoring_an_older_backup_removes_accounts_deleted_since(tmp_path):
    database = tmp_path / 'app.db'
    env = {**os.environ, 'DATABASE_URL': f'sqlite:///{database.as_posix()}', 'APP_SECRET_KEY': 'k'}
    root = Path(__file__).resolve().parent.parent

    def manage_run(*args, stdin=None):
        return subprocess.run([sys.executable, 'manage.py', *args], cwd=root, env=env, input=stdin,
                              capture_output=True, text=True, timeout=120)

    for email in ('alice@example.com', 'bob@example.com'):
        assert manage_run('create-user', email, '--password-stdin', stdin='a long enough password\n').returncode == 0
    assert manage_run('backup', '--to', str(tmp_path / 'b')).returncode == 0   # both accounts are in this backup
    assert manage_run('delete-user', 'bob@example.com', stdin='bob@example.com\n').returncode == 0
    assert (tmp_path / 'app.db.erasures').is_file()
    assert 'bob@example.com' not in (tmp_path / 'app.db.erasures').read_text()  # only a hash is kept

    [snapshot] = backup.list_backups(tmp_path / 'b')
    restored = manage_run('restore', str(snapshot), '--yes')
    assert restored.returncode == 0, restored.stderr
    assert 'Removed 1 account' in restored.stdout
    users = manage_run('list-users').stdout
    assert 'alice@example.com' in users and 'bob@example.com' not in users


def test_an_account_made_again_after_its_deletion_is_not_erased(tmp_path):
    log = tmp_path / 'x.erasures'
    deleted = datetime(2026, 10, 1)
    backup.record_erasure(log, 'Bob@Example.com', deleted)
    erasures = backup.read_erasures(log)
    assert backup.was_erased(erasures, 'bob@example.com', deleted - timedelta(days=5))
    assert not backup.was_erased(erasures, 'bob@example.com', deleted + timedelta(days=5))
    assert not backup.was_erased(erasures, 'carol@example.com', None)


def test_a_damaged_erasure_log_line_is_skipped(tmp_path):
    log = tmp_path / 'x.erasures'
    backup.record_erasure(log, 'bob@example.com', NOW)
    log.write_text('garbage\n' + log.read_text())
    assert len(backup.read_erasures(log)) == 1


# ---- deleting an account also removes it from existing backups

def seed_accounts(app_ctx):
    """Two accounts, each with an analysis, so a scrub can be told apart from wiping everything."""
    for email in ('alice@example.com', 'bob@example.com'):
        user = app_ctx.create_user(email, 'correct horse battery')[0]
        site = app_ctx.Website(url=f'https://{email.split("@")[0]}-secret.example', user_id=user.id, load_time=1.0, ttfb=0.1,
                               page_weight=1, total_weight=1, request_count=1)
        app_ctx.db.session.add(site)
    app_ctx.db.session.commit()


def raw(path, sql):
    db = sqlite3.connect(path)
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


def test_deleting_an_account_scrubs_it_from_the_existing_backups(app_ctx, tmp_path, monkeypatch):
    seed_accounts(app_ctx)
    directory = tmp_path / 'b'
    monkeypatch.setattr(app_ctx.config, 'BACKUP_DIR', str(directory))
    snapshot = backup.create_backup(app_database(app_ctx), directory, now=NOW)
    assert raw(snapshot, 'SELECT count(*) FROM "user"') == [(2,)]

    app_ctx.delete_user('bob@example.com')

    assert raw(snapshot, 'SELECT email FROM "user"') == [('alice@example.com',)]
    assert raw(snapshot, 'SELECT url FROM website') == [('https://alice-secret.example',)]
    assert b'bob@example.com' not in snapshot.read_bytes() and b'bob-secret' not in snapshot.read_bytes()
    assert raw(snapshot, 'PRAGMA integrity_check') == [('ok',)]


def test_the_safety_copy_a_restore_leaves_is_scrubbed_too(app_ctx, tmp_path):
    seed_accounts(app_ctx)
    live = app_database(app_ctx)
    safety = live.with_name(f'{live.name}.before-restore-20261008-130000')
    backup._snapshot(live, safety)
    try:
        app_ctx.delete_user('alice@example.com')
        assert raw(safety, 'SELECT email FROM "user"') == [('bob@example.com',)]
    finally:
        safety.unlink(missing_ok=True)


def test_scrubbing_skips_a_backup_without_the_account_or_the_tables(tmp_path):
    other = tmp_path / 'other.db'
    make_database(other, wal=False)  # the little website/job database used above: no user table at all
    assert backup.scrub_account(other, 'bob@example.com') is False
    assert urls_in(other) == ['https://site0.example', 'https://site1.example', 'https://site2.example']


def test_a_backup_that_cannot_be_scrubbed_is_reported_not_hidden(app_ctx, tmp_path, monkeypatch, caplog):
    seed_accounts(app_ctx)
    directory = tmp_path / 'b'
    monkeypatch.setattr(app_ctx.config, 'BACKUP_DIR', str(directory))
    snapshot = backup.create_backup(app_database(app_ctx), directory, now=NOW)
    monkeypatch.setattr(backup, 'scrub_account', lambda path, email: (_ for _ in ()).throw(sqlite3.OperationalError('locked')))
    with caplog.at_level('ERROR'):
        app_ctx.delete_user('bob@example.com')
    assert str(snapshot) in caplog.text and 'still holds that data' in caplog.text
    assert not app_ctx.User.query.filter_by(email='bob@example.com').first()   # the deletion itself went ahead


# ---- the erasure log: a failed write is reported, and its place can be chosen

def test_an_erasure_log_that_cannot_be_written_is_logged(app_ctx, tmp_path, monkeypatch, caplog):
    seed_accounts(app_ctx)
    monkeypatch.setattr(app_ctx.config, 'ERASURE_LOG', str(tmp_path / 'no-such-folder' / 'x.erasures'))
    with caplog.at_level('ERROR'):
        app_ctx.delete_user('bob@example.com')
    assert 'Could not write the erasure log' in caplog.text
    assert not app_ctx.User.query.filter_by(email='bob@example.com').first()


def test_without_a_place_for_the_log_the_operator_is_warned(app_ctx, monkeypatch, caplog):
    seed_accounts(app_ctx)
    monkeypatch.setattr(backup, 'erasure_log_path', lambda engine, configured='': None)
    with caplog.at_level('WARNING'):
        app_ctx.delete_user('bob@example.com')
    assert 'No erasure log' in caplog.text and 'ERASURE_LOG' in caplog.text


def test_erasure_log_path_prefers_the_configured_file_and_needs_a_file_database(app_ctx):
    assert backup.erasure_log_path(app_ctx.db.engine, '/data/x.erasures') == Path('/data/x.erasures')
    assert backup.erasure_log_path(app_ctx.db.engine).name.endswith('.erasures')
    assert backup.erasure_log_path(create_engine('sqlite://')) is None
    postgres = SimpleNamespace(dialect=SimpleNamespace(name='postgresql'), url=SimpleNamespace(database='db'))  # no driver needed
    assert backup.erasure_log_path(postgres) is None
    assert backup.erasure_log_path(postgres, '/data/x.erasures') == Path('/data/x.erasures')


def test_apply_erasures_removes_accounts_after_a_restore_by_other_means(app_ctx, tmp_path, monkeypatch, capsys):
    seed_accounts(app_ctx)
    log = tmp_path / 'chosen.erasures'
    monkeypatch.setattr(app_ctx.config, 'ERASURE_LOG', str(log))
    backup.record_erasure(log, 'bob@example.com', datetime(2999, 1, 1))
    assert run(['apply-erasures'], monkeypatch) == 0
    assert 'Removed 1 account' in capsys.readouterr().out
    assert [u.email for u in app_ctx.User.query.all()] == ['alice@example.com']


def test_apply_erasures_says_so_when_there_is_no_log(app_ctx, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(app_ctx.config, 'ERASURE_LOG', str(tmp_path / 'absent.erasures'))
    assert run(['apply-erasures'], monkeypatch) == 0
    assert 'Nothing to apply' in capsys.readouterr().out
