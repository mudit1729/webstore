"""add OAuth tables for the remote MCP server

Revision ID: c3d4e5f6a7b8
Revises: a1b2c3d4e5f6
Create Date: 2026-12-01 03:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c3d4e5f6a7b8'
down_revision = 'a1b2c3d4e5f6'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'mcp_oauth_clients',
        sa.Column('client_id', sa.String(length=64), nullable=False),
        sa.Column('client_info', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('client_id'),
    )
    op.create_table(
        'mcp_oauth_codes',
        sa.Column('code_hash', sa.String(length=64), nullable=False),
        sa.Column('client_id', sa.String(length=64), nullable=False),
        sa.Column('data', sa.JSON(), nullable=False),
        sa.Column('expires_at', sa.Float(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('code_hash'),
    )
    op.create_index('ix_mcp_oauth_codes_client_id', 'mcp_oauth_codes', ['client_id'])
    op.create_table(
        'mcp_oauth_tokens',
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('kind', sa.String(length=10), nullable=False),
        sa.Column('grant_id', sa.String(length=32), nullable=False),
        sa.Column('client_id', sa.String(length=64), nullable=False),
        sa.Column('scopes', sa.JSON(), nullable=False),
        sa.Column('resource', sa.String(length=512), nullable=True),
        sa.Column('subject', sa.String(length=64), nullable=True),
        sa.Column('expires_at', sa.Integer(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('token_hash'),
    )
    op.create_index('ix_mcp_oauth_tokens_grant_id', 'mcp_oauth_tokens', ['grant_id'])
    op.create_index('ix_mcp_oauth_tokens_client_id', 'mcp_oauth_tokens', ['client_id'])


def downgrade():
    op.drop_index('ix_mcp_oauth_tokens_client_id', table_name='mcp_oauth_tokens')
    op.drop_index('ix_mcp_oauth_tokens_grant_id', table_name='mcp_oauth_tokens')
    op.drop_table('mcp_oauth_tokens')
    op.drop_index('ix_mcp_oauth_codes_client_id', table_name='mcp_oauth_codes')
    op.drop_table('mcp_oauth_codes')
    op.drop_table('mcp_oauth_clients')
