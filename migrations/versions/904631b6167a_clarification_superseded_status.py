"""clarification 'superseded' status (abandoned unsent rounds)

A draft or approved round whose wait ended without it being sent (a
customer mail or a captured answer re-entered extraction first) stayed
'draft' and became approvable and sendable again as soon as the inquiry
was waiting once more — the customer got outdated questions next to the
current ones, and the dead row used up a round of the cap. Such rounds
now close as 'superseded': terminal, never sent, not counted.

Existing rows are settled by the same rule the application applies: an
unsent round whose inquiry is no longer waiting, or that a newer round
of its inquiry follows, can never be the round the inquiry waits on.

Revision ID: 904631b6167a
Revises: c5f7a9b1d3e4
Create Date: 2026-09-26 18:00:00.000000
"""
from alembic import op


revision = '904631b6167a'
down_revision = 'c5f7a9b1d3e4'
branch_labels = None
depends_on = None

OLD = "'draft', 'approved', 'sending', 'sent', 'answered', 'expired'"
NEW = ("'draft', 'approved', 'sending', 'sent', 'answered', 'expired', "
       "'superseded'")


def upgrade() -> None:
    op.drop_constraint('ck_clarification_status', 'clarification',
                       type_='check')
    op.create_check_constraint('ck_clarification_status', 'clarification',
                               f"status IN ({NEW})")
    op.execute("""
        UPDATE clarification c
           SET status = 'superseded', closed_at = now()
         WHERE c.status IN ('draft', 'approved')
           AND (EXISTS (SELECT 1 FROM clarification n
                         WHERE n.inquiry_id = c.inquiry_id
                           AND n.round_no > c.round_no)
                OR (SELECT i.status FROM inquiry i
                     WHERE i.id = c.inquiry_id)
                   NOT IN ('gap_check', 'awaiting_clarification'))
    """)


def downgrade() -> None:
    op.drop_constraint('ck_clarification_status', 'clarification',
                       type_='check')
    # 'expired' is the old vocabulary's closed-and-never-answered state:
    # mapping back to 'draft' would make the rows sendable again
    op.execute("UPDATE clarification SET status = 'expired' "
               "WHERE status = 'superseded'")
    op.create_check_constraint('ck_clarification_status', 'clarification',
                               f"status IN ({OLD})")
