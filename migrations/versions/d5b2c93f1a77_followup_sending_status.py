"""follow_up 'sending' status (at-most-once customer mail)

send_followup_job handed the mail to SMTP and only then committed
status='sent'. SMTP is not transactional, so any failure in between left
the row at 'approved' and RQ's retry delivered a SECOND copy of the same
nudge to the customer. The job now claims the touch as 'sending' and
commits that before sending; a row still in 'sending' means one attempt
was made with an unknown outcome and is left for a human.

Revision ID: d5b2c93f1a77
Revises: c3a7f81b9e40
Create Date: 2026-08-23 12:30:00.000000
"""
from alembic import op


revision = 'd5b2c93f1a77'
down_revision = 'c3a7f81b9e40'
branch_labels = None
depends_on = None

OLD = "'scheduled', 'drafted', 'approved', 'sent', 'cancelled'"
NEW = "'scheduled', 'drafted', 'approved', 'sending', 'sent', 'cancelled'"


def upgrade() -> None:
    op.drop_constraint('ck_follow_up_status', 'follow_up', type_='check')
    op.create_check_constraint('ck_follow_up_status', 'follow_up',
                               f"status IN ({NEW})")


def downgrade() -> None:
    op.drop_constraint('ck_follow_up_status', 'follow_up', type_='check')
    # remap live 'sending' rows BEFORE recreating the old CHECK — with
    # any such row present the constraint add itself failed and the
    # downgrade died half-applied. 'approved' is the conservative
    # mapping: a human re-inspects, the worker re-checks status anyway.
    op.execute("UPDATE follow_up SET status = 'approved' "
               "WHERE status = 'sending'")
    op.create_check_constraint('ck_follow_up_status', 'follow_up',
                               f"status IN ({OLD})")
