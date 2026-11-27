"""add digest_setting

Revision ID: e7a9b1c3d5f7
Revises: c5d7e9f1a2b3
Create Date: 2026-11-27 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e7a9b1c3d5f7'
down_revision = 'c5d7e9f1a2b3'
branch_labels = None
depends_on = None


def upgrade():
    # create_all() runs before migrations and already makes new tables, so a database that has it needs nothing.
    if sa.inspect(op.get_bind()).has_table('digest_setting'):
        return
    op.create_table('digest_setting',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('frequency', sa.String(length=10), nullable=False),
    sa.Column('by_email', sa.Boolean(), nullable=False),
    sa.Column('webhook_url', sa.String(length=500), nullable=True),
    sa.Column('last_sent_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['user_id'], ['user.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('user_id')
    )


def downgrade():
    op.drop_table('digest_setting')
