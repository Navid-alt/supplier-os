"""tender_award.renewal_note — renewal options next to the base end

eForms carries renewal options per lot (BT-58 MaximumNumberNumeric,
BT-57 description). Six of eight real Austrian award notices in our
niche (MA 31 Wien hydrant and valve contracts) end on 2027-12-31 BUT the
buyer may renew up to three times, to 2030. The watch list exists to
time re-tenders, and showed a definitive 2027 for a window that really
runs 2027-2030. contract_end stays the base term (what the notice
states as the end); the option is recorded next to it, never folded
into an invented later date.

Revision ID: a2c4e6f81b37
Revises: f8b3d27c4e61
Create Date: 2026-09-24 21:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = 'a2c4e6f81b37'
down_revision = 'f8b3d27c4e61'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('tender_award',
                  sa.Column('renewal_note', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('tender_award', 'renewal_note')
