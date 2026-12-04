"""add the customer's name to sales

The Sale screen takes the customer's name next to the WhatsApp number. It
goes on the bill and in the dashboard's customer list. Sales made before
this have no name.

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-03 18:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f6a7b8c9d0e1'
down_revision = 'e5f6a7b8c9d0'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('stock_sales', schema=None) as batch_op:
        batch_op.add_column(sa.Column('customer_name', sa.String(length=80), nullable=False, server_default=''))


def downgrade():
    with op.batch_alter_table('stock_sales', schema=None) as batch_op:
        batch_op.drop_column('customer_name')
