"""Creating and upgrading the database schema at startup (hand-rolled steps, then Alembic)."""
import os
import secrets

from alembic import command as alembic_command
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.schema import AddConstraint

import jobs
import maintenance
from core import app, db, migrate
from models import AppSetting, TrackedUrl

# The revision that migrations/versions/*_baseline.py was generated as: the schema every database
# already reaches via create_all()/_add_missing_columns()/_make_tracked_urls_unique_per_user()
# below, with nothing left to actually apply. A database that has never been stamped (every
# install from before Alembic existed, and every brand new one) is stamped here, not migrated
# through, since its tables already match this revision exactly.
BASELINE_REVISION = '6ffbe10f2f1e'


# Columns added after the first release. create_all() creates missing tables but never alters
# existing ones, so databases made by an older version get these added at startup.
ADDED_COLUMNS = {
    'website': [('report_id', 'VARCHAR(24)'), ('user_id', 'INTEGER')],
    'job': [('stage', 'VARCHAR(200)'), ('public_id', 'VARCHAR(24)'), ('url', 'VARCHAR(500)'), ('user_id', 'INTEGER'),
            ('updated_at', 'TIMESTAMP')],  # not DATETIME: Postgres has no such type (SQLite treats them alike)
    'tracked_url': [('last_status', 'VARCHAR(20)'), ('last_error', 'TEXT'), ('user_id', 'INTEGER')],
}


def _add_missing_columns(engine):
    inspector = sa_inspect(engine)
    for table, columns in ADDED_COLUMNS.items():
        if not inspector.has_table(table):
            continue
        existing = {c['name'] for c in inspector.get_columns(table)}
        for name, column_type in columns:
            if name in existing:
                continue
            try:
                with engine.begin() as connection:
                    connection.execute(text(f'ALTER TABLE {table} ADD COLUMN {name} {column_type}'))
            except (OperationalError, ProgrammingError) as exc:
                # Two processes can start together (the debug reloader restarts quickly when
                # several files change) and both see the column as missing; the loser of that
                # race has nothing left to do. Any other database error is real. SQLite says
                # "duplicate column", Postgres "already exists".
                message = str(exc).lower()
                if 'duplicate column' not in message and 'already exists' not in message:
                    raise


def _make_tracked_urls_unique_per_user(engine):
    """Databases from before accounts forbid two rows with the same url; accounts need each user to
    be able to track the same site. SQLite cannot drop a constraint, so its table is rebuilt; other
    databases (tested against Postgres) can just drop the old one."""
    if not sa_inspect(engine).has_table('tracked_url'):
        return
    if engine.dialect.name == 'sqlite':
        _rebuild_sqlite_tracked_url_table(engine)
    else:
        _drop_old_tracked_url_unique_constraint(engine)


def _rebuild_sqlite_tracked_url_table(engine):
    with engine.begin() as connection:
        # A UNIQUE (url) constraint shows up as a unique index (sqlite_autoindex_...) on that one column.
        unique_on_url = False
        for index in connection.execute(text('PRAGMA index_list(tracked_url)')).mappings():
            if index['unique']:
                columns = [r['name'] for r in connection.execute(text(f"PRAGMA index_info('{index['name']}')")).mappings()]
                unique_on_url = unique_on_url or columns == ['url']
        if not unique_on_url:
            return
        old_columns = [r['name'] for r in connection.execute(text('PRAGMA table_info(tracked_url)')).mappings()]
        connection.execute(text('ALTER TABLE tracked_url RENAME TO tracked_url_old'))
        TrackedUrl.__table__.create(connection)
        shared = ', '.join(c.name for c in TrackedUrl.__table__.columns if c.name in old_columns)
        # `shared` is column names taken from the model, never user input.
        connection.execute(text(f'INSERT INTO tracked_url ({shared}) SELECT {shared} FROM tracked_url_old'))  # noqa: S608
        connection.execute(text('DROP TABLE tracked_url_old'))


def _drop_old_tracked_url_unique_constraint(engine):
    # Unlike SQLite, a server database can alter a constraint in place: find one covering exactly
    # the url column (not the (user_id, url) pair the current model declares) and replace it.
    constraints = sa_inspect(engine).get_unique_constraints('tracked_url')
    old_unique = [c['name'] for c in constraints if c['column_names'] == ['url'] and c['name']]
    if not old_unique:
        return
    has_new_constraint = any(set(c['column_names']) == {'user_id', 'url'} for c in constraints)
    new_constraint = next(c for c in TrackedUrl.__table__.constraints if isinstance(c, db.UniqueConstraint))
    with engine.begin() as connection:
        for name in old_unique:
            # `name` is a constraint name read back from the database's own catalog, never user input.
            connection.execute(text(f'ALTER TABLE tracked_url DROP CONSTRAINT "{name}"'))
        if not has_new_constraint:
            connection.execute(AddConstraint(new_constraint))


def _use_stored_secret_key():
    """Sessions need a key that survives restarts. APP_SECRET_KEY wins; otherwise a random one is
    generated once and kept in the database."""
    if os.environ.get('APP_SECRET_KEY'):
        return
    setting = db.session.get(AppSetting, 'secret_key')
    if setting is None:
        try:
            db.session.add(AppSetting(key='secret_key', value=secrets.token_hex(32)))
            db.session.commit()
        except IntegrityError:  # another process starting at the same moment stored one first
            db.session.rollback()
        setting = db.session.get(AppSetting, 'secret_key')
    app.secret_key = setting.value


def _run_migrations():
    """Brings the schema to the latest Alembic revision (see migrations/). A database with no
    alembic_version table yet — every install from before Alembic existed, and every brand new
    one — is stamped at BASELINE_REVISION first, since create_all()/_add_missing_columns()/
    _make_tracked_urls_unique_per_user() above already brought it to exactly that schema; any
    revision added after baseline is then applied for real, the same as on a database that was
    already being tracked.

    Calls `alembic.command` directly rather than flask_migrate's own stamp()/upgrade(): those
    wrap every error (including a race against another process, which prepare_database() below
    is built to tolerate) in a bare sys.exit(1), which is right for a CLI but would take the
    whole server down here."""
    config = migrate.get_config()
    if not sa_inspect(db.engine).has_table('alembic_version'):
        alembic_command.stamp(config, BASELINE_REVISION)
    alembic_command.upgrade(config, 'head')


def prepare_database():
    """Creates and upgrades the schema. Safe to run in several processes starting together: a step
    another process has just done is tolerated rather than failing the start."""
    with app.app_context():
        for step in (db.create_all, lambda: _add_missing_columns(db.engine),
                     lambda: _make_tracked_urls_unique_per_user(db.engine), _run_migrations):
            try:
                step()
            except (OperationalError, IntegrityError, ProgrammingError) as exc:
                message = str(exc).lower()
                if not any(phrase in message for phrase in
                           ('already exists', 'no such table', 'duplicate', 'unique constraint')):
                    raise
                app.logger.info('Schema step already done by another process: %s', exc)
        _use_stored_secret_key()
        jobs._fail_stalled_jobs()  # whatever a previous run of the server left half done
        maintenance._prune_old_data()
