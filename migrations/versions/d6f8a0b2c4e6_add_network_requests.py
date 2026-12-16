"""add what the browser downloaded to analyses

Revision ID: d6f8a0b2c4e6
Revises: c4e6a8b0d2f5
Create Date: 2026-12-17 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'd6f8a0b2c4e6'
down_revision = 'c4e6a8b0d2f5'
branch_labels = None
depends_on = None


def upgrade():
    # A brand new database already has the column (create_all() runs before migrations), so only add what is missing.
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('website')}
    if 'network_json' not in existing:
        with op.batch_alter_table('website', schema=None) as batch_op:
            batch_op.add_column(sa.Column('network_json', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('website', schema=None) as batch_op:
        batch_op.drop_column('network_json')
