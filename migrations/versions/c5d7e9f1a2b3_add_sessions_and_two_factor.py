"""add login sessions and two-factor sign-in

Revision ID: c5d7e9f1a2b3
Revises: a3c1d2e4f5b6
Create Date: 2026-10-12 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c5d7e9f1a2b3'
down_revision = 'a3c1d2e4f5b6'
branch_labels = None
depends_on = None


def upgrade():
    # create_all() runs before migrations and already makes new tables, and a brand new database already has the
    # new columns, so each step only does what is still missing (and is safe to run twice).
    inspector = sa.inspect(op.get_bind())
    existing = {column['name'] for column in inspector.get_columns('user')}
    with op.batch_alter_table('user', schema=None) as batch_op:
        if 'totp_secret' not in existing:
            batch_op.add_column(sa.Column('totp_secret', sa.String(length=64), nullable=True))
        if 'totp_last_step' not in existing:
            batch_op.add_column(sa.Column('totp_last_step', sa.Integer(), nullable=True))
    if not inspector.has_table('login_session'):
        op.create_table('login_session',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('last_seen_at', sa.DateTime(), nullable=True),
        sa.Column('user_agent', sa.String(length=200), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
        sa.PrimaryKeyConstraint('id')
        )
        with op.batch_alter_table('login_session', schema=None) as batch_op:
            batch_op.create_index(batch_op.f('ix_login_session_user_id'), ['user_id'], unique=False)
    if not inspector.has_table('recovery_code'):
        op.create_table('recovery_code',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('code_hash', sa.String(length=64), nullable=False),
        sa.Column('used_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
        sa.PrimaryKeyConstraint('id')
        )
        with op.batch_alter_table('recovery_code', schema=None) as batch_op:
            batch_op.create_index(batch_op.f('ix_recovery_code_user_id'), ['user_id'], unique=False)


def downgrade():
    op.drop_table('recovery_code')
    op.drop_table('login_session')
    with op.batch_alter_table('user', schema=None) as batch_op:
        batch_op.drop_column('totp_last_step')
        batch_op.drop_column('totp_secret')
