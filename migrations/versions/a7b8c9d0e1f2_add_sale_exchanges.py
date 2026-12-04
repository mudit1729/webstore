"""exchanges: a bill can undo pieces of an earlier bill

An exchange is a new bill. Its first lines are the pieces brought back, each
pointing at the line of the earlier bill it undoes (amounts negative), then
the pieces taken instead. Bills made before this are unchanged.

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-12-03 21:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a7b8c9d0e1f2'
down_revision = 'f6a7b8c9d0e1'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('stock_sales', schema=None) as batch_op:
        batch_op.add_column(sa.Column('exchange_of_id', sa.Integer(), nullable=True))
        batch_op.create_index('ix_stock_sales_exchange_of_id', ['exchange_of_id'], unique=False)
        batch_op.create_foreign_key('fk_stock_sales_exchange_of_id', 'stock_sales', ['exchange_of_id'], ['id'])

    with op.batch_alter_table('stock_sale_items', schema=None) as batch_op:
        batch_op.add_column(sa.Column('returned_item_id', sa.Integer(), nullable=True))
        batch_op.create_unique_constraint('uq_stock_sale_items_returned_item_id', ['returned_item_id'])
        batch_op.create_foreign_key(
            'fk_stock_sale_items_returned_item_id', 'stock_sale_items', ['returned_item_id'], ['id']
        )


def downgrade():
    with op.batch_alter_table('stock_sale_items', schema=None) as batch_op:
        batch_op.drop_constraint('fk_stock_sale_items_returned_item_id', type_='foreignkey')
        batch_op.drop_constraint('uq_stock_sale_items_returned_item_id', type_='unique')
        batch_op.drop_column('returned_item_id')

    with op.batch_alter_table('stock_sales', schema=None) as batch_op:
        batch_op.drop_constraint('fk_stock_sales_exchange_of_id', type_='foreignkey')
        batch_op.drop_index('ix_stock_sales_exchange_of_id')
        batch_op.drop_column('exchange_of_id')
