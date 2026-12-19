"""keep what the site's own page said about each AI visibility question

Revision ID: f8b0c2d4e6a9
Revises: d6f8a0b2c4e6
Create Date: 2026-12-19 18:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f8b0c2d4e6a9'
down_revision = 'd6f8a0b2c4e6'
branch_labels = None
depends_on = None


def upgrade():
    # A brand new database already has the column (create_all() runs before migrations), so only add what is missing.
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('visibility_answer')}
    if 'page_json' not in existing:
        with op.batch_alter_table('visibility_answer', schema=None) as batch_op:
            batch_op.add_column(sa.Column('page_json', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('visibility_answer', schema=None) as batch_op:
        batch_op.drop_column('page_json')
