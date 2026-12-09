"""add performance budgets to tracked URLs

Revision ID: c4e6a8b0d2f5
Revises: b3d5f7a9c1e4
Create Date: 2026-12-09 14:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c4e6a8b0d2f5'
down_revision = 'b3d5f7a9c1e4'
branch_labels = None
depends_on = None


def upgrade():
    # A brand new database already has the column (create_all() runs before migrations), so only add what is missing.
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('tracked_url')}
    if 'budget_json' not in existing:
        with op.batch_alter_table('tracked_url', schema=None) as batch_op:
            batch_op.add_column(sa.Column('budget_json', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('tracked_url', schema=None) as batch_op:
        batch_op.drop_column('budget_json')
