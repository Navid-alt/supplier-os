"""inquiry.delivery_address + position.uncertain

Extraction contract v4 (ratified 2026-09-25) reads an inquiry-level
delivery address: verbatim text plus the street/PLZ/Ort/Land parts
normalization could split deterministically, with the reading
confidence. It is INQUIRY-level data, not a position spec, so it does not
live in position.specs (whose keys equal field_requirement names).

position.uncertain holds the fields whose reading confidence fell below
the configured threshold at extraction time ({field: confidence}). Such a
field is NOT a gap (the customer stated it; asking would be over-asking)
but the matcher never auto-chooses on it; a reviewer correction clears
the entry. Decided at creation time, like match reasoning.

Revision ID: 99fe5233084c
Revises: a2c4e6f81b37
Create Date: 2026-09-25 12:00:00.000000
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = '99fe5233084c'
down_revision = 'a2c4e6f81b37'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('inquiry',
                  sa.Column('delivery_address',
                            postgresql.JSONB(astext_type=sa.Text()),
                            nullable=True))
    op.add_column('position',
                  sa.Column('uncertain',
                            postgresql.JSONB(astext_type=sa.Text()),
                            nullable=False,
                            server_default=sa.text("'{}'::jsonb")))


def downgrade() -> None:
    op.drop_column('position', 'uncertain')
    op.drop_column('inquiry', 'delivery_address')
