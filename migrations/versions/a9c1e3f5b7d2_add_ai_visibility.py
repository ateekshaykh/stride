"""add AI visibility tracking

Revision ID: a9c1e3f5b7d2
Revises: f2b4d6e8a0c1
Create Date: 2026-12-03 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a9c1e3f5b7d2'
down_revision = 'f2b4d6e8a0c1'
branch_labels = None
depends_on = None


def _index(table, column):
    with op.batch_alter_table(table, schema=None) as batch_op:
        batch_op.create_index(batch_op.f(f'ix_{table}_{column}'), [column], unique=False)


def upgrade():
    # create_all() runs before migrations and already makes new tables, so a table that exists needs nothing.
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table('visibility_brand'):
        op.create_table('visibility_brand',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('url', sa.String(length=500), nullable=False),
        sa.Column('domain', sa.String(length=255), nullable=False),
        sa.Column('aliases', sa.Text(), nullable=True),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('last_run_at', sa.DateTime(), nullable=True),
        sa.Column('last_status', sa.String(length=10), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint('id')
        )
        _index('visibility_brand', 'user_id')
    if not inspector.has_table('visibility_question'):
        op.create_table('visibility_question',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('brand_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('text', sa.String(length=300), nullable=False),
        sa.ForeignKeyConstraint(['brand_id'], ['visibility_brand.id'], ),
        sa.PrimaryKeyConstraint('id')
        )
        _index('visibility_question', 'brand_id')
        _index('visibility_question', 'user_id')
    if not inspector.has_table('visibility_run'):
        op.create_table('visibility_run',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('brand_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('asked', sa.Integer(), nullable=False),
        sa.Column('answered', sa.Integer(), nullable=False),
        sa.Column('mentioned', sa.Integer(), nullable=False),
        sa.Column('cited', sa.Integer(), nullable=False),
        sa.Column('names_ok', sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(['brand_id'], ['visibility_brand.id'], ),
        sa.PrimaryKeyConstraint('id')
        )
        _index('visibility_run', 'brand_id')
        _index('visibility_run', 'user_id')
    if not inspector.has_table('visibility_answer'):
        op.create_table('visibility_answer',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('run_id', sa.Integer(), nullable=False),
        sa.Column('brand_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=True),
        sa.Column('question', sa.String(length=300), nullable=False),
        sa.Column('model', sa.String(length=100), nullable=True),
        sa.Column('answer', sa.Text(), nullable=True),
        sa.Column('error', sa.Text(), nullable=True),
        sa.Column('mentioned', sa.Boolean(), nullable=False),
        sa.Column('cited', sa.Boolean(), nullable=False),
        sa.Column('sources_json', sa.Text(), nullable=True),
        sa.Column('others_json', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['brand_id'], ['visibility_brand.id'], ),
        sa.ForeignKeyConstraint(['run_id'], ['visibility_run.id'], ),
        sa.PrimaryKeyConstraint('id')
        )
        _index('visibility_answer', 'run_id')
        _index('visibility_answer', 'brand_id')
        _index('visibility_answer', 'user_id')


def downgrade():
    for table in ('visibility_answer', 'visibility_run', 'visibility_question', 'visibility_brand'):
        op.drop_table(table)
