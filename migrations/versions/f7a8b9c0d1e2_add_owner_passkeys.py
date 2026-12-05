"""Face ID for Master: the owner's passkeys

One row per phone or laptop where the owner set up Face ID (or Touch ID) for
Master. Only the passkey's public key is kept. `owner_fingerprint` is the
owner password's fingerprint when it was set up: once STOCK_OWNER_PASSWORD
changes, the passkey no longer opens Master.

Downgrading drops the table; Master then opens with the owner password only.

Revision ID: f7a8b9c0d1e2
Revises: f8a9b0c1d2e3
Create Date: 2026-12-04 23:30:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f7a8b9c0d1e2'
down_revision = 'f8a9b0c1d2e3'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'owner_passkeys',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('credential_id', sa.String(length=1400), nullable=False),
        sa.Column('public_key', sa.LargeBinary(), nullable=False),
        sa.Column('sign_count', sa.BigInteger(), nullable=False, server_default='0'),
        sa.Column('transports', sa.Text(), nullable=False, server_default=''),
        sa.Column('name', sa.String(length=60), nullable=False, server_default=''),
        sa.Column('owner_fingerprint', sa.String(length=64), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('credential_id', name='uq_owner_passkeys_credential_id'),
    )
    op.create_index('ix_owner_passkeys_owner_fingerprint', 'owner_passkeys', ['owner_fingerprint'])


def downgrade():
    op.drop_index('ix_owner_passkeys_owner_fingerprint', table_name='owner_passkeys')
    op.drop_table('owner_passkeys')
