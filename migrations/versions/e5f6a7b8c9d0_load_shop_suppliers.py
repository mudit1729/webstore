"""load the shop's suppliers from the FY 2026-27 purchase sheet

Adds suppliers.last_bill_date and loads the 14 suppliers on the shop's
purchase bills (Apr-Oct 2026) so the Stock in picker lists them before
any bill is saved in the app. A supplier already in the table (same GSTIN,
or the same name once "M/S", brackets and "Pvt. Ltd." are set aside) keeps
its name; it only gains a missing GSTIN and the last bill date.

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-12-01 21:40:00.000000

"""
import re
from datetime import date, datetime, timezone

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e5f6a7b8c9d0'
down_revision = 'd4e5f6a7b8c9'
branch_labels = None
depends_on = None


# Name, GSTIN, newest bill on the purchase sheet. Divya Fashion's GSTIN has
# an unreadable character there; the first Divya bill read in the app fills it.
SUPPLIERS = [
    ("K.C. Designer Suits", "19AAHCA8312P1Z6", date(2026, 10, 31)),
    ("Manya Fashions", "19AILPM5298D1ZS", date(2026, 10, 17)),
    ("Brinda Fashions", "19AMZPA6081G1ZL", date(2026, 10, 17)),
    ("Siddhi Vinayak", "19HATPS7640E1ZW", date(2026, 10, 14)),
    ("Mangalam", "19AFPPC6802A1ZR", date(2026, 10, 6)),
    ("Yogyata Creation", "19AHGPA6001N1ZG", date(2026, 10, 1)),
    ("Rajshree Creations", "19AADCR4223Q1ZX", date(2026, 9, 4)),
    ("Shree Creation", "19ABUPL9914D1Z4", date(2026, 9, 4)),
    ("Divya Fashion", "", date(2026, 9, 3)),
    ("Durgeshwari", "19AAQFD7159M1ZJ", date(2026, 8, 26)),
    ("Sneha Creation", "19AEOPA6428E1ZI", date(2026, 8, 21)),
    ("Dev Attires", "19AJMPA5150E1ZG", date(2026, 8, 20)),
    ("Amrit Studio", "19CFQPS9578J1Z2", date(2026, 8, 8)),
    ("AD Designer", "", date(2026, 8, 7)),
]

_DROP = {"pvt", "ltd", "private", "limited", "llp"}


def _key(name):
    """Same rule as stock_service.supplier_key (copied so this file never changes)."""
    text = re.sub(r"\(.*?\)", " ", (name or "").lower())
    text = re.sub(r"^\s*(m\s*/\s*s|messrs)\.?\s+", "", text)
    words = []
    for word in text.split():
        word = re.sub(r"[^a-z0-9]", "", word)
        if not word or word in _DROP:
            continue
        words.append(word[:-1] if len(word) > 3 and word.endswith("s") else word)
    return " ".join(words)


def upgrade():
    with op.batch_alter_table('suppliers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('last_bill_date', sa.Date(), nullable=True))

    suppliers = sa.table(
        'suppliers',
        sa.column('id', sa.Integer),
        sa.column('name', sa.String),
        sa.column('gstin', sa.String),
        sa.column('last_bill_date', sa.Date),
        sa.column('created_at', sa.DateTime(timezone=True)),
    )
    conn = op.get_bind()
    existing = conn.execute(sa.select(suppliers.c.id, suppliers.c.name, suppliers.c.gstin)).fetchall()
    now = datetime.now(timezone.utc)
    for name, gstin, last in SUPPLIERS:
        match = next((row for row in existing if gstin and (row.gstin or "").upper() == gstin), None)
        match = match or next((row for row in existing if _key(row.name) == _key(name)), None)
        if match:
            values = {"last_bill_date": last}
            if gstin and not match.gstin:
                values["gstin"] = gstin
            conn.execute(suppliers.update().where(suppliers.c.id == match.id).values(**values))
        else:
            conn.execute(suppliers.insert().values(name=name, gstin=gstin, last_bill_date=last, created_at=now))


def downgrade():
    # The loaded suppliers stay: bills may point at them by now.
    with op.batch_alter_table('suppliers', schema=None) as batch_op:
        batch_op.drop_column('last_bill_date')
