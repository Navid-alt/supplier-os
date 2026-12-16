"""widen follow_up.outcome for real reviewer addresses

The approve endpoint writes "approved by <reviewer email>" into
follow_up.outcome, which was varchar(32). The test allowlist address
("approved by chef@example.com" = 28 chars) fits, so the suite stayed
green — an ordinary real-world address ("approved by
vorname.nachname@outlook.com" = 40) does not, and every real follow-up
approval would have failed with StringDataRightTruncation. Widened to
255, matching correction.actor, which stores the same kind of value.

Revision ID: c3a7f81b9e40
Revises: b8e3f52a9d47
Create Date: 2026-08-23 12:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = 'c3a7f81b9e40'
down_revision = 'b8e3f52a9d47'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column('follow_up', 'outcome',
                    existing_type=sa.String(length=32),
                    type_=sa.String(length=255),
                    existing_nullable=True)


def downgrade() -> None:
    op.alter_column('follow_up', 'outcome',
                    existing_type=sa.String(length=255),
                    type_=sa.String(length=32),
                    existing_nullable=True)
