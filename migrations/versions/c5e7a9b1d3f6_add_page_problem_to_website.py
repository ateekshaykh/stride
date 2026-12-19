"""keep whether an analysis saw something other than the page asked for

Revision ID: c5e7a9b1d3f6
Revises: b4d6f8a0c2e5
Create Date: 2026-12-20 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c5e7a9b1d3f6'
down_revision = 'b4d6f8a0c2e5'
branch_labels = None
depends_on = None


def upgrade():
    # A brand new database already has the column (create_all() runs before migrations), so only add what is missing.
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('website')}
    if 'problem_json' not in existing:
        with op.batch_alter_table('website', schema=None) as batch_op:
            batch_op.add_column(sa.Column('problem_json', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('website', schema=None) as batch_op:
        batch_op.drop_column('problem_json')
