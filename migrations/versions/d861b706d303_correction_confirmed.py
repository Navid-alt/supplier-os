"""correction.confirmed (a confirmation survives the DSGVO scrub)

A reviewer confirms an 'Unsicher erkannt' reading by re-submitting the
stored value; the KPIs told that apart from a correction by comparing
old_value with new_value. The redaction job blanks both, so every
scrubbed correction read as a confirmation: an Art.-17 purge or the
retention scrub raised field accuracy and lowered the touch rate and the
correction total after the fact. The fact is now recorded when the row
is written, and the redaction job stamps it from the values it is about
to blank on rows written before this column existed. NULL = written
before the column (inferred from the values while they exist).

Revision ID: d861b706d303
Revises: 6e3b9d8f2a04
Create Date: 2026-09-27 15:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = 'd861b706d303'
down_revision = '6e3b9d8f2a04'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('correction', sa.Column(
        'confirmed', sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column('correction', 'confirmed')
