"""add signup_request

Revision ID: a3c1d2e4f5b6
Revises: 6ffbe10f2f1e
Create Date: 2026-10-10 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a3c1d2e4f5b6'
down_revision = '6ffbe10f2f1e'
branch_labels = None
depends_on = None


def upgrade():
    # A brand new database already has this table (create_all() runs before migrations and the baseline
    # is stamped, not replayed), so only a database from before open sign-up needs it created.
    if sa.inspect(op.get_bind()).has_table('signup_request'):
        return
    op.create_table('signup_request',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('email', sa.String(length=255), nullable=False),
    sa.Column('password_hash', sa.String(length=255), nullable=False),
    sa.Column('token_hash', sa.String(length=64), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=True),
    sa.Column('expires_at', sa.DateTime(), nullable=False),
    sa.Column('used_at', sa.DateTime(), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('token_hash')
    )
    with op.batch_alter_table('signup_request', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_signup_request_email'), ['email'], unique=False)


def downgrade():
    with op.batch_alter_table('signup_request', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_signup_request_email'))
    op.drop_table('signup_request')
