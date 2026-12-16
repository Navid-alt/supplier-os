"""inbound_message: staff replies are recorded without an inquiry

Internal notifications (D3 follow-up reminder, D20 escalation, magic
links) go out from the intake mailbox without an outbound_message row.
A staff member answering one of them used to become a NEW customer
inquiry at intake. Such a reply is now recognised by the tagged
Message-ID it references and stored as an inbound_message with channel
'staff_reply' and NO inquiry — recorded (flag-never-drop), never routed
into a customer conversation. The CHECK keeps every other inbound row
bound to its inquiry.

Revision ID: cb1ef001b9a2
Revises: 8ec370521b1a
Create Date: 2026-09-25 22:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = 'cb1ef001b9a2'
down_revision = '8ec370521b1a'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column('inbound_message', 'inquiry_id', nullable=True)
    op.create_check_constraint(
        'ck_inbound_message_inquiry_or_staff_reply', 'inbound_message',
        "inquiry_id IS NOT NULL OR channel = 'staff_reply'")


def downgrade() -> None:
    # inquiry-less staff replies cannot satisfy NOT NULL. Never delete
    # records silently: refuse, the operator decides what happens to them
    orphans = op.get_bind().execute(sa.text(
        "SELECT count(*) FROM inbound_message WHERE inquiry_id IS NULL"
    )).scalar()
    if orphans:
        raise RuntimeError(
            f"{orphans} staff-reply row(s) without an inquiry exist — "
            "export or delete them deliberately before downgrading")
    op.drop_constraint('ck_inbound_message_inquiry_or_staff_reply',
                       'inbound_message', type_='check')
    op.alter_column('inbound_message', 'inquiry_id', nullable=False)
