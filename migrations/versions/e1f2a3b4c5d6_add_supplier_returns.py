"""returns to suppliers: pieces sent back, off the stock list

A return sends pieces from one supplier back to them. It is numbered like the
shop's bills (RT/26-27/0001) and lists each piece with what it cost. Its
pieces get the status RETURNED and a TO_SUPPLIER stock move; both are plain
strings, so the columns need no change. A return undone on the day it was
made keeps its number and is marked cancelled.

Downgrading drops the returns. Pieces already returned keep the status
RETURNED, which code from before this migration doesn't know.

Revision ID: e1f2a3b4c5d6
Revises: d0e1f2a3b4c5
Create Date: 2026-12-04 22:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e1f2a3b4c5d6'
down_revision = 'd0e1f2a3b4c5'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'supplier_returns',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('return_no', sa.String(length=30), nullable=False),
        sa.Column('client_ref', sa.String(length=40), nullable=False),
        sa.Column('supplier_id', sa.Integer(), nullable=False),
        sa.Column('returned_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('note', sa.String(length=200), nullable=False, server_default=''),
        sa.Column('total_cost_paise', sa.Integer(), nullable=False),
        sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['supplier_id'], ['suppliers.id'], name='fk_supplier_returns_supplier_id'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('return_no', name='uq_supplier_returns_return_no'),
        sa.UniqueConstraint('client_ref', name='uq_supplier_returns_client_ref'),
    )
    with op.batch_alter_table('supplier_returns', schema=None) as batch_op:
        batch_op.create_index('ix_supplier_returns_supplier_id', ['supplier_id'], unique=False)
        batch_op.create_index('ix_supplier_returns_returned_at', ['returned_at'], unique=False)

    op.create_table(
        'supplier_return_items',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('return_id', sa.Integer(), nullable=False),
        sa.Column('piece_id', sa.Integer(), nullable=True),
        sa.Column('code', sa.String(length=20), nullable=False),
        sa.Column('description', sa.String(length=255), nullable=False),
        sa.Column('size', sa.String(length=20), nullable=False),
        sa.Column('cost_paise', sa.Integer(), nullable=False),
        sa.Column('cost_gst_rate', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ['return_id'], ['supplier_returns.id'], name='fk_supplier_return_items_return_id', ondelete='CASCADE'
        ),
        sa.ForeignKeyConstraint(['piece_id'], ['stock_pieces.id'], name='fk_supplier_return_items_piece_id'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('supplier_return_items', schema=None) as batch_op:
        batch_op.create_index('ix_supplier_return_items_return_id', ['return_id'], unique=False)
        batch_op.create_index('ix_supplier_return_items_piece_id', ['piece_id'], unique=False)


def downgrade():
    with op.batch_alter_table('supplier_return_items', schema=None) as batch_op:
        batch_op.drop_index('ix_supplier_return_items_piece_id')
        batch_op.drop_index('ix_supplier_return_items_return_id')
    op.drop_table('supplier_return_items')

    with op.batch_alter_table('supplier_returns', schema=None) as batch_op:
        batch_op.drop_index('ix_supplier_returns_returned_at')
        batch_op.drop_index('ix_supplier_returns_supplier_id')
    op.drop_table('supplier_returns')
