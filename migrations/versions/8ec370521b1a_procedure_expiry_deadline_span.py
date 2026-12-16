"""procedure expiry status + deadline span/anomaly

Verdict reasons like 'Frist läuft noch 11 Tage ✓' went stale: every
real procedure sat in 'assessed' for weeks after its deadline passed.
The daily chain now re-assesses open procedures, and a procedure whose
EVERY deadline passed without a bid decision moves to 'expired' — a
worker-legal, reversible status (a Fristerstreckung reopens it), never
a bid decision. 'closed' was not reused: it is terminal, so a deadline
extension ingested after the close could never bring the procedure
back.

deadline_latest: the last lot's deadline (expiry needs the last door,
the earliest-lot rule answers 'act by when'). deadline_anomaly: a
published date that cannot be a deadline (Prüfsystem validity end in
2059, 2099 placeholders) is named here and the deadline stays unknown.

Revision ID: 8ec370521b1a
Revises: 16b7b846ceef
Create Date: 2026-09-25 12:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = '8ec370521b1a'
down_revision = '16b7b846ceef'
branch_labels = None
depends_on = None

OLD = ("'discovered', 'screened', 'docs_pending', 'assessed', "
       "'decided_bid', 'decided_pass', 'package_draft', "
       "'package_ready', 'submitted', 'closed'")
NEW = ("'discovered', 'screened', 'docs_pending', 'assessed', "
       "'expired', 'decided_bid', 'decided_pass', 'package_draft', "
       "'package_ready', 'submitted', 'closed'")


def upgrade() -> None:
    op.drop_constraint('ck_tender_procedure_status', 'tender_procedure',
                       type_='check')
    op.create_check_constraint('ck_tender_procedure_status',
                               'tender_procedure',
                               f"status IN ({NEW})")
    op.add_column('tender_procedure',
                  sa.Column('deadline_latest', sa.DateTime(timezone=True),
                            nullable=True))
    op.add_column('tender_procedure',
                  sa.Column('deadline_anomaly', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('tender_procedure', 'deadline_anomaly')
    op.drop_column('tender_procedure', 'deadline_latest')
    op.drop_constraint('ck_tender_procedure_status', 'tender_procedure',
                       type_='check')
    # expired rows would violate the restored CHECK — back to the state
    # the expiry was computed from
    op.execute("UPDATE tender_procedure SET status = 'assessed' "
               "WHERE status = 'expired'")
    op.create_check_constraint('ck_tender_procedure_status',
                               'tender_procedure',
                               f"status IN ({OLD})")
