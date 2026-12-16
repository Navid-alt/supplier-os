"""tender notice

Revision ID: c1f2a9d47e03
Revises: bdba2dce5a74
Create Date: 2026-08-01 12:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = 'c1f2a9d47e03'
down_revision = 'bdba2dce5a74'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'tender_notice',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('source_notice_id', sa.String(length=128), nullable=False),
        sa.Column('procedure_id', sa.String(length=128), nullable=True),
        sa.Column('notice_type', sa.String(length=32), nullable=True),
        sa.Column('title', sa.Text(), nullable=True),
        sa.Column('buyer_name', sa.String(length=512), nullable=True),
        sa.Column('buyer_country', sa.String(length=2), nullable=True),
        sa.Column('buyer_main_activity', sa.String(length=64), nullable=True),
        sa.Column('cpv_codes', postgresql.JSONB(astext_type=sa.Text()),
                  nullable=False),
        sa.Column('contract_nature', sa.String(length=32), nullable=True),
        sa.Column('publication_date', sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column('deadline', sa.DateTime(timezone=True), nullable=True),
        sa.Column('framework', sa.Boolean(), nullable=True),
        sa.Column('estimated_value', sa.Numeric(precision=14, scale=2),
                  nullable=True),
        sa.Column('currency', sa.String(length=3), nullable=True),
        sa.Column('legal_basis', sa.String(length=32), nullable=True),
        sa.Column('source_url', sa.String(length=1024), nullable=True),
        sa.Column('relevance_score', sa.Float(), nullable=False),
        sa.Column('relevance_reasons', sa.Text(), nullable=False),
        sa.Column('relevant', sa.Boolean(), nullable=False),
        sa.Column('cross_source_duplicate_of', postgresql.UUID(as_uuid=True),
                  nullable=True),
        sa.Column('raw_ref', sa.String(length=512), nullable=True),
        sa.ForeignKeyConstraint(['cross_source_duplicate_of'],
                                ['tender_notice.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('source', 'source_notice_id',
                            name='uq_tender_notice_source_id'),
    )
    op.create_index(op.f('ix_tender_notice_procedure_id'), 'tender_notice',
                    ['procedure_id'], unique=False)
    op.create_index(op.f('ix_tender_notice_relevant'), 'tender_notice',
                    ['relevant'], unique=False)
    op.create_index(op.f('ix_tender_notice_publication_date'),
                    'tender_notice', ['publication_date'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_tender_notice_publication_date'),
                  table_name='tender_notice')
    op.drop_index(op.f('ix_tender_notice_relevant'),
                  table_name='tender_notice')
    op.drop_index(op.f('ix_tender_notice_procedure_id'),
                  table_name='tender_notice')
    op.drop_table('tender_notice')
