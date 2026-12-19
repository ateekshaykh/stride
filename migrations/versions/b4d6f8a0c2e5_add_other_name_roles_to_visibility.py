"""keep how each AI visibility answer treats the other names in it

Revision ID: b4d6f8a0c2e5
Revises: a1c3e5b7d9f2
Create Date: 2026-12-19 22:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b4d6f8a0c2e5'
down_revision = 'a1c3e5b7d9f2'
branch_labels = None
depends_on = None


def upgrade():
    # A brand new database already has the column (create_all() runs before migrations), so only add what is missing.
    existing = {column['name'] for column in sa.inspect(op.get_bind()).get_columns('visibility_answer')}
    if 'others_roles_json' not in existing:
        with op.batch_alter_table('visibility_answer', schema=None) as batch_op:
            batch_op.add_column(sa.Column('others_roles_json', sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table('visibility_answer', schema=None) as batch_op:
        batch_op.drop_column('others_roles_json')
