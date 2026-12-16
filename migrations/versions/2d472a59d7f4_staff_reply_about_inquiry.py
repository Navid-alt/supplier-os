"""inbound_message.about_inquiry_id (staff replies under the Art.-17 purge)

A D3/D20 staff notification names the customer (subject and body carry
the address); a staff member's reply to it is stored as an inquiry-less
staff_reply row with subject, quoted body and the raw .eml. Nothing
linked it to the inquiry, so purge_inquiry left it behind and reported
success. Internal Message-IDs now carry the inquiry id; intake records
the inquiry a staff reply (or a notification back in the inbox) is
about in this column, and the purge scrubs those rows. inquiry_id stays
NULL for them: a staff reply is never part of the customer conversation.
No foreign key: a second inbound_message -> inquiry key made every
implicit join between the two tables ambiguous.

Revision ID: 2d472a59d7f4
Revises: d861b706d303
Create Date: 2026-09-27 16:00:00.000000
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = '2d472a59d7f4'
down_revision = 'd861b706d303'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('inbound_message', sa.Column(
        'about_inquiry_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_index(op.f('ix_inbound_message_about_inquiry_id'),
                    'inbound_message', ['about_inquiry_id'])
    op.create_check_constraint(
        'ck_inbound_message_about_only_staff_reply', 'inbound_message',
        "about_inquiry_id IS NULL OR channel = 'staff_reply'")


def downgrade() -> None:
    op.drop_constraint('ck_inbound_message_about_only_staff_reply',
                       'inbound_message', type_='check')
    op.drop_index(op.f('ix_inbound_message_about_inquiry_id'),
                  table_name='inbound_message')
    op.drop_column('inbound_message', 'about_inquiry_id')
