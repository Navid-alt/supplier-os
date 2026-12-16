"""deadline_kind on tender_notice and tender_procedure

Two-stage procedures (neg-w-call, restricted) publish no tender deadline
in the notice — their only deadline is the one for REQUESTS TO
PARTICIPATE (BT-1311, eForms ParticipationRequestReceptionPeriod /
TED deadline-receipt-request). Reading only the tender deadline left
9 of 17 real Austrian competitions (and 15 of 25 relevant TED ones)
with no deadline at all — the operative date to act on, missed. The
deadline now takes the earliest of both; this column says which one
it is, because a Teilnahmeantrag (Eignungsnachweise) is a different
job from a priced Angebot. NULL = kind unknown (legacy sources).

Revision ID: f8b3d27c4e61
Revises: e6c1d84a2b53
Create Date: 2026-09-24 20:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = 'f8b3d27c4e61'
down_revision = 'e6c1d84a2b53'
branch_labels = None
depends_on = None

KINDS = "'angebot', 'teilnahme'"


def upgrade() -> None:
    for table in ('tender_notice', 'tender_procedure'):
        op.add_column(table, sa.Column('deadline_kind', sa.String(16),
                                       nullable=True))
        op.create_check_constraint(
            f'ck_{table}_deadline_kind', table,
            f"deadline_kind IS NULL OR deadline_kind IN ({KINDS})")


def downgrade() -> None:
    for table in ('tender_notice', 'tender_procedure'):
        op.drop_constraint(f'ck_{table}_deadline_kind', table,
                           type_='check')
        op.drop_column(table, 'deadline_kind')
