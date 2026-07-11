"""initial base schema (customer, appointment)

Revision ID: a0b1c2d3e4f5
Revises:
Create Date: 2026-07-11 10:45:00.000000

Creates the base ``customer`` and ``appointment`` tables as they existed
before the incremental ALTER migrations (``6bca7ca82e54`` adds
group_id/service_code/block_index, ``355d777ad154`` adds assignee). The
original application bootstrapped these tables via ``db.create_all()`` rather
than an Alembic migration, so a fresh database (e.g. the empty Fly volume at
``/data/app.db``) had no migration to create them. This root migration makes
``flask db upgrade`` self-sufficient on an empty database.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a0b1c2d3e4f5'
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'customer',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        sa.Column('phone', sa.String(length=15), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_table(
        'appointment',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('customer_id', sa.Integer(), nullable=False),
        sa.Column('date', sa.DateTime(), nullable=False),
        sa.Column('duration_minutes', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['customer_id'], ['customer.id']),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade():
    op.drop_table('appointment')
    op.drop_table('customer')
