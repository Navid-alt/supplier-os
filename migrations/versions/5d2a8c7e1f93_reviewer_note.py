"""reviewer_note: reviewer free text outside the append-only event trail

The optional outcome note, the clarification-request note and the reject
reason were stored in inquiry_event.detail. Events are append-only and
outlive the DSGVO scrub, so a note naming a person ("Herr Huber, Tel.
...") survived both the retention scrub and the Art.-17 purge. The text
now lives in this table (the event keeps only note_id), where the
redaction job blanks it and stamps redacted_at.

Events written before this migration keep their note: inquiry_event is
never updated.

Revision ID: 5d2a8c7e1f93
Revises: 904631b6167a
Create Date: 2026-09-27 10:00:00.000000
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = '5d2a8c7e1f93'
down_revision = '904631b6167a'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'reviewer_note',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('inquiry_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('kind', sa.String(length=16), nullable=False),
        sa.Column('actor', sa.String(length=255), nullable=False),
        sa.Column('text', sa.Text(), nullable=True),
        sa.Column('redacted_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('outcome', 'clarification', 'reject')",
            name='ck_reviewer_note_kind'),
        sa.ForeignKeyConstraint(['inquiry_id'], ['inquiry.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_reviewer_note_inquiry_id', 'reviewer_note',
                    ['inquiry_id'])


def downgrade() -> None:
    op.drop_index('ix_reviewer_note_inquiry_id', table_name='reviewer_note')
    op.drop_table('reviewer_note')
