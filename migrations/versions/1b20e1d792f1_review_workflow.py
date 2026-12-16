"""review workflow: loss reasons + internal follow-up touches

quote.loss_reason existed since #001 but nothing wrote it; the outcome
endpoint now requires one of six reasons for 'lost', pinned here by a
CHECK. follow_up gains kind (customer | reminder | escalation —
D3 internal reminder, D5/D12 customer touches, D20 internal escalation), recipient (the staff address of an internal
notification, recorded with the 'sending' claim) and the internal
statuses due/done. Every pre-existing touch was a customer mail, which
is exactly what the server default says.

Revision ID: 1b20e1d792f1
Revises: de6e62bee1d2
Create Date: 2026-09-25 18:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = '1b20e1d792f1'
down_revision = 'de6e62bee1d2'
branch_labels = None
depends_on = None

REASONS = ("'preis', 'lieferzeit', 'spezifikation', 'wettbewerber', "
           "'keine_antwort', 'sonstiges'")
OLD = "'scheduled', 'drafted', 'approved', 'sending', 'sent', 'cancelled'"
NEW = ("'scheduled', 'drafted', 'approved', 'sending', 'sent', 'due', "
       "'done', 'cancelled'")


def upgrade() -> None:
    op.create_check_constraint(
        'ck_quote_loss_reason', 'quote',
        f"loss_reason IS NULL OR loss_reason IN ({REASONS})")
    op.add_column('follow_up', sa.Column(
        'kind', sa.String(length=16), nullable=False,
        server_default='customer'))
    op.add_column('follow_up', sa.Column(
        'recipient', sa.String(length=255), nullable=True))
    op.create_check_constraint(
        'ck_follow_up_kind', 'follow_up',
        "kind IN ('customer', 'reminder', 'escalation')")
    op.drop_constraint('ck_follow_up_status', 'follow_up', type_='check')
    op.create_check_constraint('ck_follow_up_status', 'follow_up',
                               f"status IN ({NEW})")


def downgrade() -> None:
    op.drop_constraint('ck_follow_up_status', 'follow_up', type_='check')
    # internal rows have no place in the old model, which only knew
    # customer mails: once kind is gone a still-scheduled reminder would
    # be DRAFTED AS A CUSTOMER MAIL. Cancel them all, and remap the new
    # states before the old CHECK returns (else the constraint add fails
    # and the downgrade dies half-applied).
    op.execute("UPDATE follow_up SET status = 'cancelled', "
               "outcome = 'downgrade: interner Kontakt' "
               "WHERE kind <> 'customer'")
    op.execute("UPDATE follow_up SET status = 'cancelled' "
               "WHERE status IN ('due', 'done')")
    op.create_check_constraint('ck_follow_up_status', 'follow_up',
                               f"status IN ({OLD})")
    op.drop_constraint('ck_follow_up_kind', 'follow_up', type_='check')
    op.drop_column('follow_up', 'recipient')
    op.drop_column('follow_up', 'kind')
    op.drop_constraint('ck_quote_loss_reason', 'quote', type_='check')
