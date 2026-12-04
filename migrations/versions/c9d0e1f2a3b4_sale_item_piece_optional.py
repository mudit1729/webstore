"""A cancelled bill's line can outlive its piece.

Removing a piece (added by mistake) used to be refused once it had been on
any bill. A bill that was cancelled no longer stops it: the cancelled bill
keeps the line (code, name, size, price) and its piece_id becomes empty.

Revision ID: c9d0e1f2a3b4
Revises: b8c9d0e1f2a3
Create Date: 2026-12-04
"""
from alembic import op
import sqlalchemy as sa


revision = 'c9d0e1f2a3b4'
down_revision = 'b8c9d0e1f2a3'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('stock_sale_items', schema=None) as batch_op:
        batch_op.alter_column('piece_id', existing_type=sa.Integer(), nullable=True)


def downgrade():
    # Fails if a removed piece left an empty line on a cancelled bill.
    with op.batch_alter_table('stock_sale_items', schema=None) as batch_op:
        batch_op.alter_column('piece_id', existing_type=sa.Integer(), nullable=False)
