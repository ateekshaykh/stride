"""add the accessibility score to analyses

Revision ID: b3d5f7a9c1e4
Revises: a9c1e3f5b7d2
Create Date: 2026-12-09 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b3d5f7a9c1e4'
down_revision = 'a9c1e3f5b7d2'
branch_labels = None
depends_on = None


def upgrade():
    # A brand new database already has the column (create_all() runs before migrations), so only add what is missing.
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('website')}
    if 'a11y_score' not in existing:
        with op.batch_alter_table('website', schema=None) as batch_op:
            batch_op.add_column(sa.Column('a11y_score', sa.Integer(), nullable=True))


def downgrade():
    with op.batch_alter_table('website', schema=None) as batch_op:
        batch_op.drop_column('a11y_score')
