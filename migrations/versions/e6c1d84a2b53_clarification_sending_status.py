"""clarification 'sending' status (at-most-once customer mail)

send_clarification_job handed the mail to SMTP inside send_clarification
and only then committed. SMTP is not transactional, so a failure in
between left the row at 'approved' and RQ's retry sent the customer a
SECOND clarification. Same fix as follow-ups (d5b2c93f1a77): the job
claims the row as 'sending' and commits that before the send; a row left
in 'sending' means one attempt was made with an unknown outcome and is
left for a human.

Revision ID: e6c1d84a2b53
Revises: d5b2c93f1a77
Create Date: 2026-08-23 14:00:00.000000
"""
from alembic import op


revision = 'e6c1d84a2b53'
down_revision = 'd5b2c93f1a77'
branch_labels = None
depends_on = None

OLD = "'draft', 'approved', 'sent', 'answered', 'expired'"
NEW = "'draft', 'approved', 'sending', 'sent', 'answered', 'expired'"


def upgrade() -> None:
    op.drop_constraint('ck_clarification_status', 'clarification',
                       type_='check')
    op.create_check_constraint('ck_clarification_status', 'clarification',
                               f"status IN ({NEW})")


def downgrade() -> None:
    op.drop_constraint('ck_clarification_status', 'clarification',
                       type_='check')
    # remap live 'sending' rows BEFORE recreating the old CHECK — with
    # any such row present the constraint add itself failed and the
    # downgrade died half-applied. 'approved' is the conservative
    # mapping: a human re-inspects, the worker re-checks status anyway.
    op.execute("UPDATE clarification SET status = 'approved' "
               "WHERE status = 'sending'")
    op.create_check_constraint('ck_clarification_status', 'clarification',
                               f"status IN ({OLD})")
