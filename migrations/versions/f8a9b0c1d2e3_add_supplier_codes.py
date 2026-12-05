"""add suppliers.code, the short code printed on a supplier's tags

Every supplier gets the first letter of each word of its name (Mangalam M,
Manya Fashions MF, Divya Fashion DF). The supplier with the latest bill is
given its code first, so when two names make the same letters the busier
one keeps them and the other takes more of its first word (Shree Creation
SC, Sneha Creation SNC). The owner can change any code in Master.

Revision ID: f8a9b0c1d2e3
Revises: e1f2a3b4c5d6
Create Date: 2026-12-04 18:30:00.000000

"""
import re
from datetime import date

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f8a9b0c1d2e3'
down_revision = 'e1f2a3b4c5d6'
branch_labels = None
depends_on = None


_DROP = {"pvt", "ltd", "private", "limited", "llp"}
LETTERS = 4


def _words(name):
    """Same rule as stock_service._code_words (copied so this file never changes)."""
    text = re.sub(r"\(.*?\)", " ", (name or "").upper())
    text = re.sub(r"^\s*(M\s*/\s*S|MESSRS)\.?\s+", "", text)
    words = (re.sub(r"[^A-Z0-9]", "", w) for w in re.split(r"[\s.]+", text))
    return [w for w in words if w and w.lower() not in _DROP]


def _code(name, taken):
    """Same rule as stock_service.suggest_code."""
    words = _words(name) or ["S"]
    first, rest = words[0], "".join(w[0] for w in words[1:])
    for n in range(1, len(first) + 1):
        code = (first[:n] + rest)[:LETTERS]
        if code not in taken:
            return code
    number = 2
    while True:
        code = (first[0] + rest)[: LETTERS - len(str(number))] + str(number)
        if code not in taken:
            return code
        number += 1


def upgrade():
    with op.batch_alter_table('suppliers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('code', sa.String(length=4), nullable=False, server_default=''))

    conn = op.get_bind()
    suppliers = conn.execute(sa.text("SELECT id, name, last_bill_date FROM suppliers")).fetchall()
    latest = {
        row[0]: row[1]
        for row in conn.execute(sa.text(
            "SELECT supplier_id, MAX(bill_date) FROM supplier_bills "
            "WHERE status = 'SAVED' AND supplier_id IS NOT NULL GROUP BY supplier_id"
        ))
    }

    def last_bill(row):
        days = [d for d in (row[2], latest.get(row[0])) if d]
        # SQLite hands dates back as text
        return max(date.fromisoformat(str(d)[:10]) for d in days) if days else date.min

    taken = set()
    for row in sorted(suppliers, key=lambda r: (-last_bill(r).toordinal(), r[0])):
        code = _code(row[1], taken)
        taken.add(code)
        conn.execute(sa.text("UPDATE suppliers SET code = :code WHERE id = :id"), {"code": code, "id": row[0]})


def downgrade():
    with op.batch_alter_table('suppliers', schema=None) as batch_op:
        batch_op.drop_column('code')
