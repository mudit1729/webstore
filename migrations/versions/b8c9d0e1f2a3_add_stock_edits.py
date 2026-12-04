"""edits on the laptop: cancelled sales and a log of hand changes

The owner can change any piece and fix or cancel a saved sale from the
dashboard. A cancelled sale keeps its bill number; every change is kept as
plain lines in stock_edits.

Revision ID: b8c9d0e1f2a3
Revises: a7b8c9d0e1f2
Create Date: 2026-12-04 16:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b8c9d0e1f2a3'
down_revision = 'a7b8c9d0e1f2'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('stock_sales', schema=None) as batch_op:
        batch_op.add_column(sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True))

    op.create_table(
        'stock_edits',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('kind', sa.String(length=20), nullable=False),
        sa.Column('code', sa.String(length=20), nullable=False, server_default=''),
        sa.Column('piece_id', sa.Integer(), nullable=True),
        sa.Column('sale_id', sa.Integer(), nullable=True),
        sa.Column('changes', sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(['sale_id'], ['stock_sales.id'], name='fk_stock_edits_sale_id'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('stock_edits', schema=None) as batch_op:
        batch_op.create_index('ix_stock_edits_at', ['at'], unique=False)
        batch_op.create_index('ix_stock_edits_code', ['code'], unique=False)
        batch_op.create_index('ix_stock_edits_piece_id', ['piece_id'], unique=False)
        batch_op.create_index('ix_stock_edits_sale_id', ['sale_id'], unique=False)


def downgrade():
    with op.batch_alter_table('stock_edits', schema=None) as batch_op:
        batch_op.drop_index('ix_stock_edits_sale_id')
        batch_op.drop_index('ix_stock_edits_piece_id')
        batch_op.drop_index('ix_stock_edits_code')
        batch_op.drop_index('ix_stock_edits_at')
    op.drop_table('stock_edits')

    with op.batch_alter_table('stock_sales', schema=None) as batch_op:
        batch_op.drop_column('cancelled_at')
