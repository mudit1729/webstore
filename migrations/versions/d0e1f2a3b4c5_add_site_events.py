"""Website stats: what shoppers do on the public website.

One row per page opened, kind picked, design swiped to or WhatsApp tap.
No cookies and no IP address: `visitor` is a hash that changes every day.

Revision ID: d0e1f2a3b4c5
Revises: c9d0e1f2a3b4
Create Date: 2026-12-04
"""
from alembic import op
import sqlalchemy as sa


revision = 'd0e1f2a3b4c5'
down_revision = 'c9d0e1f2a3b4'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'site_events',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('visitor', sa.String(length=16), nullable=False),
        sa.Column('kind', sa.String(length=10), nullable=False),
        sa.Column('dress_id', sa.String(length=10), nullable=False, server_default=''),
        sa.Column('detail', sa.String(length=20), nullable=False, server_default=''),
        sa.Column('device', sa.String(length=10), nullable=False, server_default=''),
        sa.Column('source', sa.String(length=12), nullable=False, server_default=''),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_site_events_at', 'site_events', ['at'])
    op.create_index('ix_site_events_visitor_at', 'site_events', ['visitor', 'at'])


def downgrade():
    op.drop_index('ix_site_events_visitor_at', table_name='site_events')
    op.drop_index('ix_site_events_at', table_name='site_events')
    op.drop_table('site_events')
