"""add competitors

Revision ID: f2b4d6e8a0c1
Revises: e7a9b1c3d5f7
Create Date: 2026-11-27 16:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f2b4d6e8a0c1'
down_revision = 'e7a9b1c3d5f7'
branch_labels = None
depends_on = None


def upgrade():
    # create_all() runs before migrations and already makes new tables, so a table that exists needs nothing.
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('competitor'):
        op.create_table('competitor',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('tracked_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('url', sa.String(length=255), nullable=False),
        sa.Column('last_run_at', sa.DateTime(), nullable=True),
        sa.Column('last_status', sa.String(length=20), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['tracked_id'], ['tracked_url.id'], ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tracked_id', 'url', name='uq_competitor_tracked_url')
        )
        with op.batch_alter_table('competitor', schema=None) as batch_op:
            batch_op.create_index(batch_op.f('ix_competitor_tracked_id'), ['tracked_id'], unique=False)
            batch_op.create_index(batch_op.f('ix_competitor_user_id'), ['user_id'], unique=False)
    if not inspector.has_table('competitor_snapshot'):
        op.create_table('competitor_snapshot',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('competitor_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('seo_score', sa.Integer(), nullable=True),
        sa.Column('geo_score', sa.Integer(), nullable=True),
        sa.Column('pagespeed_score', sa.Integer(), nullable=True),
        sa.Column('lcp', sa.Float(), nullable=True),
        sa.Column('load_time', sa.Float(), nullable=True),
        sa.Column('checks_json', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['competitor_id'], ['competitor.id'], ),
        sa.PrimaryKeyConstraint('id')
        )
        with op.batch_alter_table('competitor_snapshot', schema=None) as batch_op:
            batch_op.create_index(batch_op.f('ix_competitor_snapshot_competitor_id'), ['competitor_id'], unique=False)
            batch_op.create_index(batch_op.f('ix_competitor_snapshot_user_id'), ['user_id'], unique=False)


def downgrade():
    op.drop_table('competitor_snapshot')
    op.drop_table('competitor')
