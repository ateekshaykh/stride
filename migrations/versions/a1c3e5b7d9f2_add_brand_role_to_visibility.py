"""keep how each AI visibility answer treats the brand it names

Revision ID: a1c3e5b7d9f2
Revises: f8b0c2d4e6a9
Create Date: 2026-12-19 20:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a1c3e5b7d9f2'
down_revision = 'f8b0c2d4e6a9'
branch_labels = None
depends_on = None


def upgrade():
    # A brand new database already has the column (create_all() runs before migrations), so only add what is missing.
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('visibility_answer')}
    if 'role_json' not in existing:
        with op.batch_alter_table('visibility_answer', schema=None) as batch_op:
            batch_op.add_column(sa.Column('role_json', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('visibility_answer', schema=None) as batch_op:
        batch_op.drop_column('role_json')
