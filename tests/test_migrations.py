"""Alembic migrations (migrations/), layered on top of the hand-rolled schema steps in schema.py.

A database with no alembic_version table yet — every install from before this existed, and every
brand new one, since db.create_all() already ran it there too — is stamped at BASELINE_REVISION
instead of replayed, because its tables already match that revision exactly. Anything added after
baseline is then applied for real, on that database and on one already being tracked alike.
"""
import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text


@pytest.fixture(autouse=True)
def no_alembic_version_table(app_ctx):
    # alembic_version isn't one of the ORM models app_ctx's own cleanup clears between tests, and
    # it persists in the shared test database once any test (in this file or another) stamps it.
    with app_ctx.db.engine.begin() as conn:
        conn.execute(text('DROP TABLE IF EXISTS alembic_version'))


def head_revision(app_ctx):
    from alembic.script import ScriptDirectory
    return ScriptDirectory.from_config(app_ctx.migrate.get_config()).get_current_head()


def version_rows(app_ctx):
    return app_ctx.db.session.execute(text('SELECT version_num FROM alembic_version')).all()


def test_a_database_with_no_alembic_version_table_is_stamped_at_the_baseline(app_ctx):
    assert not sa_inspect(app_ctx.db.engine).has_table('alembic_version')
    app_ctx._run_migrations()
    assert version_rows(app_ctx) == [(head_revision(app_ctx),)]  # stamped at baseline, then upgraded to the newest


def test_running_migrations_twice_is_a_safe_no_op(app_ctx):
    app_ctx._run_migrations()
    app_ctx._run_migrations()
    assert version_rows(app_ctx) == [(head_revision(app_ctx),)]


def test_a_database_already_stamped_is_not_restamped(app_ctx, monkeypatch):
    app_ctx._run_migrations()
    stamped = []
    monkeypatch.setattr(app_ctx.alembic_command, 'stamp', lambda *a, **kw: stamped.append(a))
    app_ctx._run_migrations()  # alembic_version already exists: upgrade() only, no re-stamp
    assert stamped == []


def test_prepare_database_runs_migrations_too(app_ctx):
    app_ctx.prepare_database()
    assert sa_inspect(app_ctx.db.engine).has_table('alembic_version')
    assert version_rows(app_ctx) == [(head_revision(app_ctx),)]


def test_manage_db_migrate_calls_flask_migrate_with_the_message(app_ctx, monkeypatch):
    import manage
    calls = []
    monkeypatch.setattr('flask_migrate.migrate', lambda **kw: calls.append(kw))
    assert manage.main(['db-migrate', 'add favorite_color to user']) == 0
    assert calls == [{'directory': 'migrations', 'message': 'add favorite_color to user'}]


def test_a_database_from_before_open_sign_up_gets_its_table_from_the_migration(app_ctx):
    """An install that already ran the baseline has no signup_request table; upgrading adds it."""
    with app_ctx.db.engine.begin() as conn:
        conn.execute(text('DROP TABLE signup_request'))
    app_ctx.alembic_command.stamp(app_ctx.migrate.get_config(), app_ctx.BASELINE_REVISION)
    app_ctx._run_migrations()
    inspector = sa_inspect(app_ctx.db.engine)
    assert inspector.has_table('signup_request')
    assert {c['name'] for c in inspector.get_columns('signup_request')} == {
        'id', 'email', 'password_hash', 'token_hash', 'created_at', 'expires_at', 'used_at'}



def test_a_database_from_before_two_factor_gets_its_columns_and_tables_from_the_migration(app_ctx):
    """An install that already ran the earlier revisions has none of the sessions or two-factor storage."""
    with app_ctx.db.engine.begin() as conn:
        conn.execute(text('DROP TABLE login_session'))
        conn.execute(text('DROP TABLE recovery_code'))
        conn.execute(text('ALTER TABLE "user" DROP COLUMN totp_secret'))
        conn.execute(text('ALTER TABLE "user" DROP COLUMN totp_last_step'))
    app_ctx.alembic_command.stamp(app_ctx.migrate.get_config(), 'a3c1d2e4f5b6')
    app_ctx._run_migrations()
    inspector = sa_inspect(app_ctx.db.engine)
    assert {'totp_secret', 'totp_last_step'} <= {c['name'] for c in inspector.get_columns('user')}
    assert {c['name'] for c in inspector.get_columns('login_session')} == {
        'id', 'user_id', 'token_hash', 'created_at', 'last_seen_at', 'user_agent'}
    assert {c['name'] for c in inspector.get_columns('recovery_code')} == {'id', 'user_id', 'code_hash', 'used_at'}
    assert version_rows(app_ctx) == [(head_revision(app_ctx),)]
