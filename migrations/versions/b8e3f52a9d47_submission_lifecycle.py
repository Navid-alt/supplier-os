"""submission lifecycle statuses (T6)

Revision ID: b8e3f52a9d47
Revises: c7d2e94f1a33
Create Date: 2026-08-09 10:00:00.000000
"""
from alembic import op


revision = 'b8e3f52a9d47'
down_revision = 'c7d2e94f1a33'
branch_labels = None
depends_on = None

OLD = ("'discovered', 'screened', 'docs_pending', 'assessed', "
       "'decided_bid', 'decided_pass', 'closed'")
NEW = ("'discovered', 'screened', 'docs_pending', 'assessed', "
       "'decided_bid', 'decided_pass', 'package_draft', "
       "'package_ready', 'submitted', 'closed'")


def upgrade() -> None:
    op.drop_constraint('ck_tender_procedure_status', 'tender_procedure',
                       type_='check')
    op.create_check_constraint('ck_tender_procedure_status',
                               'tender_procedure',
                               f"status IN ({NEW})")


def downgrade() -> None:
    op.drop_constraint('ck_tender_procedure_status', 'tender_procedure',
                       type_='check')
    # rows sitting in the T6 statuses would violate the restored CHECK
    # mid-way — map them onto their nearest pre-T6 state first
    op.execute("UPDATE tender_procedure SET status = 'decided_bid' "
               "WHERE status IN ('package_draft', 'package_ready')")
    op.execute("UPDATE tender_procedure SET status = 'closed' "
               "WHERE status = 'submitted'")
    op.create_check_constraint('ck_tender_procedure_status',
                               'tender_procedure',
                               f"status IN ({OLD})")
