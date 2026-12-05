"""Wrong tries at the stock app's sign-ins, in the database

The shop password, the owner password and Face ID counted wrong tries in each
server process's memory, and the site runs two, so each limit allowed about
twice as many tries. One row per wrong try, kept 15 minutes; `who` is a hash of
the address, never the address.

Downgrading drops the table; the counts start again from nothing.

Revision ID: f9a0b1c2d3e4
Revises: f7a8b9c0d1e2
Create Date: 2026-12-05 04:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f9a0b1c2d3e4'
down_revision = 'f7a8b9c0d1e2'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'sign_in_failures',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('scope', sa.String(length=10), nullable=False),
        sa.Column('who', sa.String(length=64), nullable=False),
        sa.Column('at', sa.Float(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_sign_in_failures_who', 'sign_in_failures', ['who'])
    op.create_index('ix_sign_in_failures_at', 'sign_in_failures', ['at'])


def downgrade():
    op.drop_index('ix_sign_in_failures_at', table_name='sign_in_failures')
    op.drop_index('ix_sign_in_failures_who', table_name='sign_in_failures')
    op.drop_table('sign_in_failures')
