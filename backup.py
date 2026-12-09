"""Backing up and restoring the SQLite database.

Copying the database file while the app runs can capture it half-written (it may also have changes
sitting in a separate -wal file), so a backup is taken with SQLite's own online backup, which gives a
consistent snapshot while the app keeps working. A backup holds everything: accounts with their password
hashes, every analysis and report, and the key that signs sign-in sessions. Treat the files as secrets.
"""
import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

BACKUP_PATTERN = re.compile(r'^analysis-\d{8}-\d{6}\.db$')
REQUIRED_TABLES = {'website', 'job'}  # enough to tell this app's database from some other SQLite file


class BackupError(RuntimeError):
    """A backup or restore that cannot go ahead, with a message fit to show."""


def database_path(engine):
    """The file the app's database lives in. Only SQLite files can be backed up this way."""
    if engine.dialect.name != 'sqlite':
        raise BackupError('Backups here only cover SQLite. For another database use its own tool (for example '
                          'pg_dump for Postgres).')
    name = engine.url.database
    if not name or name == ':memory:':
        raise BackupError('The database is in memory, so there is nothing on disk to back up.')
    return Path(name)


def erasure_log_path(engine, configured=''):
    """Where deleted accounts are noted. `configured` (ERASURE_LOG) wins; otherwise a file beside the SQLite
    database, so a restore does not roll it back. None when neither exists (Postgres without ERASURE_LOG, or an
    in-memory database)."""
    if configured:
        return Path(configured)
    try:
        path = database_path(engine)
    except BackupError:
        return None
    return path.with_name(f'{path.name}.erasures')


# What an account owns, as (table, column, parent): rows of `table` whose `column` is the account's id, or, with
# a parent, the id of one of the account's rows in that parent table. The tables of an older backup may lack some.
_OWNED = (('slow_resource', 'website_id', 'website'), ('check', 'website_id', 'website'),
          ('recommendation', 'website_id', 'website'), ('website', 'user_id', None), ('tracked_url', 'user_id', None),
          ('job', 'user_id', None), ('password_reset', 'user_id', None), ('login_session', 'user_id', None),
          ('recovery_code', 'user_id', None), ('digest_setting', 'user_id', None),
          ('competitor_snapshot', 'user_id', None), ('competitor', 'user_id', None),
          ('visibility_answer', 'user_id', None), ('visibility_run', 'user_id', None),
          ('visibility_question', 'user_id', None), ('visibility_brand', 'user_id', None))


def scrub_account(path, email):
    """Removes one account and everything it owns from the SQLite file at `path`, then compacts the file so the
    deleted pages are not left behind. Returns True if the account was in it."""
    with contextlib.closing(sqlite3.connect(path, timeout=30)) as db:
        tables = {row[0]: {col[1] for col in db.execute(f'PRAGMA table_info("{row[0]}")')}
                  for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if 'user' not in tables:
            return False
        found = db.execute('SELECT id FROM "user" WHERE email = ?', (email.strip().lower(),)).fetchone()
        if not found:
            return False
        uid = found[0]
        db.execute('PRAGMA secure_delete = ON')
        for table, column, parent in _OWNED:
            if table not in tables or column not in tables[table]:
                continue
            if parent is None:
                db.execute(f'DELETE FROM "{table}" WHERE "{column}" = ?', (uid,))  # noqa: S608  (names come from _OWNED)
            elif parent in tables and 'user_id' in tables[parent]:
                db.execute(f'DELETE FROM "{table}" WHERE "{column}" IN (SELECT id FROM "{parent}" WHERE user_id = ?)', (uid,))  # noqa: S608
        if 'signup_request' in tables:
            db.execute('DELETE FROM signup_request WHERE email = ?', (email.strip().lower(),))
        if 'rate_hit' in tables:
            db.execute('DELETE FROM rate_hit WHERE key LIKE ?', (f'%:user{uid}',))
        db.execute('DELETE FROM "user" WHERE id = ?', (uid,))
        db.commit()
        db.execute('VACUUM')
    return True


def copies_of_the_database(database, backup_dir=''):
    """Files that hold a copy of the live database: the automatic backups in `backup_dir` and the
    `<name>.before-restore-<time>` safety copies a restore leaves beside it."""
    found = list(list_backups(backup_dir)) if backup_dir else []
    if database:
        database = Path(database)
        found += sorted(database.parent.glob(f'{database.name}.before-restore-*')) if database.parent.is_dir() else []
    return found


def scrub_copies(email, database, backup_dir=''):
    """Removes a deleted account from every backup and safety copy. Returns (how many were scrubbed, the files
    that could not be, with the reason), so a caller can say plainly what is left."""
    scrubbed, failed = 0, []
    for path in copies_of_the_database(database, backup_dir):
        try:
            scrubbed += scrub_account(path, email)
        except (sqlite3.Error, OSError) as exc:
            failed.append((path, str(exc)))
    return scrubbed, failed


def _email_hash(email):
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def record_erasure(log, email, when):
    """Appends one deleted account to the log: a hash of its address and when it was deleted, nothing else."""
    log = Path(log)
    with log.open('a', encoding='utf-8') as handle:
        handle.write(json.dumps({'h': _email_hash(email), 'at': when.isoformat()}) + '\n')
    _private(log)


def read_erasures(log):
    """The log as {email hash: latest deletion time}. A missing or damaged line is skipped."""
    log, found = Path(log), {}
    if not log.is_file():
        return found
    for line in log.read_text(encoding='utf-8').splitlines():
        try:
            entry = json.loads(line)
            when = datetime.fromisoformat(entry['at']).replace(tzinfo=None)
            found[entry['h']] = max(when, found.get(entry['h'], when))
        except (ValueError, KeyError, TypeError):
            continue
    return found


def was_erased(erasures, email, created_at):
    """Whether this address was deleted after the account was created. An account made afterwards, by someone
    signing up again with the same address, is not an erased one."""
    deleted_at = erasures.get(_email_hash(email))
    return deleted_at is not None and (created_at is None or created_at.replace(tzinfo=None) <= deleted_at)


def verify_database(path):
    """Raises BackupError unless `path` is an intact SQLite database that looks like this app's."""
    try:
        with contextlib.closing(sqlite3.connect(f'{Path(path).resolve().as_uri()}?mode=ro', uri=True, timeout=30)) as db:
            result = db.execute('PRAGMA integrity_check').fetchall()
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.DatabaseError as exc:
        raise BackupError(f'{path} is not a readable SQLite database ({exc}).') from exc
    if result != [('ok',)]:
        raise BackupError(f'{path} failed SQLite\'s integrity check: {result[:3]}')
    if not REQUIRED_TABLES <= tables:
        raise BackupError(f'{path} does not look like this app\'s database (missing: '
                          f'{", ".join(sorted(REQUIRED_TABLES - tables))}).')


def _snapshot(source, destination):
    """Copies `source` to `destination` consistently, even while other connections write to it."""
    with contextlib.closing(sqlite3.connect(source, timeout=30)) as src, \
            contextlib.closing(sqlite3.connect(destination)) as dst:
        src.backup(dst)


def _private(path):
    with contextlib.suppress(OSError):  # not every file system supports modes (Windows mostly ignores this)
        os.chmod(path, 0o600)


def create_backup(source, directory, now=None, keep=None):
    """Writes a verified snapshot of `source` into `directory` and returns its path.

    The file appears under its final name only once it has been checked, so a half-written or damaged
    backup is never mistaken for a good one. With `keep`, older backups beyond that many are removed."""
    source, directory = Path(source), Path(directory)
    if not source.is_file():
        raise BackupError(f'No database file at {source}.')
    directory.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime('%Y%m%d-%H%M%S')
    final = directory / f'analysis-{stamp}.db'
    if final.exists():
        raise BackupError(f'{final.name} already exists; wait a second and try again.')
    partial = directory / f'.{final.name}.partial'
    try:
        _snapshot(source, partial)
        verify_database(partial)
        _private(partial)
        os.replace(partial, final)
    except (sqlite3.Error, BackupError):
        partial.unlink(missing_ok=True)
        raise
    if keep:
        prune_backups(directory, keep)
    return final


def list_backups(directory):
    """Backup files in `directory`, oldest first (the names sort by time)."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir() if BACKUP_PATTERN.match(p.name))


def prune_backups(directory, keep):
    """Removes all but the newest `keep` backups; returns how many were removed."""
    backups = list_backups(directory)
    stale = backups[:-keep] if keep > 0 else []
    for path in stale:
        path.unlink()
    return len(stale)


def newest_backup_age(directory, now=None):
    """Seconds since the newest backup in `directory` was made, or None if there is none."""
    backups = list_backups(directory)
    if not backups:
        return None
    return ((now or datetime.now()) - datetime.strptime(backups[-1].name[9:-3], '%Y%m%d-%H%M%S')).total_seconds()


def restore_backup(backup_file, target, now=None):
    """Replaces the database at `target` with `backup_file`. Stop the app first.

    The current database is kept beside it as `<name>.before-restore-<time>` so a restore can be undone, and
    the old -wal and -shm files are removed so SQLite cannot replay them over the restored data. Returns the
    path of that safety copy, or None if there was no database to keep."""
    backup_file, target = Path(backup_file), Path(target)
    if not backup_file.is_file():
        raise BackupError(f'No backup file at {backup_file}.')
    if backup_file.resolve() == target.resolve():
        raise BackupError('The backup and the live database are the same file.')
    verify_database(backup_file)

    safety = None
    if target.is_file():
        stamp = (now or datetime.now()).strftime('%Y%m%d-%H%M%S')
        safety = target.with_name(f'{target.name}.before-restore-{stamp}')
        _snapshot(target, safety)
        _private(safety)
    target.parent.mkdir(parents=True, exist_ok=True)
    incoming = target.with_name(f'.{target.name}.restoring')
    try:
        shutil.copyfile(backup_file, incoming)
        for suffix in ('-wal', '-shm'):
            Path(f'{target}{suffix}').unlink(missing_ok=True)
        os.replace(incoming, target)
    finally:
        incoming.unlink(missing_ok=True)
    _private(target)
    verify_database(target)
    return safety
