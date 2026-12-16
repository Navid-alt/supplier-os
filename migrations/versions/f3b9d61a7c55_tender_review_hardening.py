"""tender review hardening: document ingested_at + kind check

Revision ID: f3b9d61a7c55
Revises: e7a1c5d28b34
Create Date: 2026-08-05 16:30:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = 'f3b9d61a7c55'
down_revision = 'e7a1c5d28b34'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ingested_at marks a TERMINAL --ingest attempt on a file document
    # (success, zero positions, or unsupported format). Without it, a
    # document that legitimately yields zero positions (a road LV) was
    # re-parsed on every run — the selection could only ask "has
    # positions?".
    op.add_column('tender_document',
                  sa.Column('ingested_at', sa.DateTime(timezone=True),
                            nullable=True))
    # documents that already have positions were ingested before this
    # column existed — stamp them with their positions' creation time
    op.execute("""
        UPDATE tender_document d
        SET ingested_at = p.first_created
        FROM (SELECT document_id, MIN(created_at) AS first_created
              FROM tender_position GROUP BY document_id) p
        WHERE p.document_id = d.id AND d.ingested_at IS NULL
    """)
    # kind was convention-only; a typo'd kind would silently fall out
    # of every lifecycle query
    op.create_check_constraint(
        'ck_tender_document_kind', 'tender_document',
        "kind IN ('link', 'file', 'none')")


def downgrade() -> None:
    op.drop_constraint('ck_tender_document_kind', 'tender_document',
                       type_='check')
    op.drop_column('tender_document', 'ingested_at')
