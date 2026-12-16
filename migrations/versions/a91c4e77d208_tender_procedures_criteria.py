"""tender procedures, events, criteria + eforms_ref (T4)

Revision ID: a91c4e77d208
Revises: f3b9d61a7c55
Create Date: 2026-08-06 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = 'a91c4e77d208'
down_revision = 'f3b9d61a7c55'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('tender_notice', sa.Column(
        'eforms_ref', sa.String(length=512), nullable=True))
    op.create_table(
        'tender_procedure',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('procedure_key', sa.String(length=160), nullable=False),
        sa.Column('title', sa.Text(), nullable=True),
        sa.Column('buyer_name', sa.String(length=512), nullable=True),
        sa.Column('buyer_country', sa.String(length=2), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('deadline', sa.DateTime(timezone=True), nullable=True),
        sa.Column('verdict', sa.String(length=16), nullable=True),
        sa.Column('verdict_reasons', sa.Text(), nullable=True),
        sa.Column('assessed_at', sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('discovered', 'screened', 'docs_pending', "
            "'assessed', 'decided_bid', 'decided_pass', 'closed')",
            name='ck_tender_procedure_status'),
        sa.CheckConstraint(
            "verdict IN ('go', 'no-go', 'conditional', 'unknown')",
            name='ck_tender_procedure_verdict'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('procedure_key',
                            name='uq_tender_procedure_key'),
    )
    op.create_index(op.f('ix_tender_procedure_deadline'),
                    'tender_procedure', ['deadline'], unique=False)
    op.create_table(
        'tender_event',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('procedure_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('actor', sa.String(length=255), nullable=False),
        sa.Column('event', sa.String(length=64), nullable=False),
        sa.Column('from_status', sa.String(length=16), nullable=True),
        sa.Column('to_status', sa.String(length=16), nullable=True),
        sa.Column('detail', postgresql.JSONB(astext_type=sa.Text()),
                  nullable=False),
        sa.ForeignKeyConstraint(['procedure_id'], ['tender_procedure.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_tender_event_procedure_id'), 'tender_event',
                    ['procedure_id'], unique=False)
    op.create_table(
        'tender_criterion',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('procedure_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('notice_id', postgresql.UUID(as_uuid=True),
                  nullable=True),
        sa.Column('document_id', postgresql.UUID(as_uuid=True),
                  nullable=True),
        sa.Column('extraction_run', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('family', sa.String(length=24), nullable=False),
        sa.Column('code', sa.String(length=64), nullable=True),
        sa.Column('binds', sa.String(length=8), nullable=False),
        sa.Column('verbatim_quote', sa.Text(), nullable=True),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('source_tier', sa.String(length=16), nullable=False),
        sa.Column('curable', sa.Boolean(), nullable=True),
        sa.Column('extraction', sa.String(length=16), nullable=False),
        sa.Column('confidence', sa.Float(), nullable=True),
        sa.CheckConstraint(
            "family IN ('ausschluss', 'eignung-befugt', "
            "'eignung-wirtschaftlich', 'eignung-technisch', "
            "'formal', 'produkt', 'sonstig')", name='ck_tender_criterion_family'),
        sa.CheckConstraint("binds IN ('bidder', 'product')",
                           name='ck_tender_criterion_binds'),
        sa.CheckConstraint(
            "source_tier IN ('structured', 'notice-prose', 'document')",
            name='ck_tender_criterion_tier'),
        sa.CheckConstraint("extraction IN ('deterministic', 'llm')",
                           name='ck_tender_criterion_extraction'),
        sa.ForeignKeyConstraint(['procedure_id'], ['tender_procedure.id']),
        sa.ForeignKeyConstraint(['notice_id'], ['tender_notice.id']),
        sa.ForeignKeyConstraint(['document_id'], ['tender_document.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_tender_criterion_procedure_id'),
                    'tender_criterion', ['procedure_id'], unique=False)
    op.create_index(op.f('ix_tender_criterion_extraction_run'),
                    'tender_criterion', ['extraction_run'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_tender_criterion_extraction_run'),
                  table_name='tender_criterion')
    op.drop_index(op.f('ix_tender_criterion_procedure_id'),
                  table_name='tender_criterion')
    op.drop_table('tender_criterion')
    op.drop_index(op.f('ix_tender_event_procedure_id'),
                  table_name='tender_event')
    op.drop_table('tender_event')
    op.drop_index(op.f('ix_tender_procedure_deadline'),
                  table_name='tender_procedure')
    op.drop_table('tender_procedure')
    op.drop_column('tender_notice', 'eforms_ref')
