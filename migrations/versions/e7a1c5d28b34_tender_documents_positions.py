"""tender documents and positions

Revision ID: e7a1c5d28b34
Revises: d4e8b3a91c22
Create Date: 2026-08-03 10:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = 'e7a1c5d28b34'
down_revision = 'd4e8b3a91c22'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'tender_document',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('notice_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('kind', sa.String(length=8), nullable=False),
        sa.Column('url', sa.String(length=1024), nullable=True),
        sa.Column('filename', sa.String(length=255), nullable=True),
        sa.Column('content_type', sa.String(length=128), nullable=True),
        sa.Column('local_path', sa.String(length=512), nullable=True),
        sa.Column('fmt', sa.String(length=16), nullable=True),
        sa.Column('fetched_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('note', sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(['notice_id'], ['tender_notice.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_tender_document_notice_id'), 'tender_document',
                    ['notice_id'], unique=False)
    op.create_table(
        'tender_position',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('document_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('notice_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('rn', sa.String(length=64), nullable=True),
        sa.Column('quantity', sa.Numeric(precision=14, scale=3),
                  nullable=True),
        sa.Column('unit', sa.String(length=16), nullable=True),
        sa.Column('short_text', sa.Text(), nullable=True),
        sa.Column('long_text', sa.Text(), nullable=True),
        sa.Column('product_family', sa.String(length=64), nullable=True),
        sa.Column('specs', postgresql.JSONB(astext_type=sa.Text()),
                  nullable=False),
        sa.Column('harvest_reasons', sa.Text(), nullable=True),
        sa.Column('match', postgresql.JSONB(astext_type=sa.Text()),
                  nullable=False),
        sa.Column('match_batch_id', postgresql.UUID(as_uuid=True),
                  nullable=True),
        sa.Column('matched_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['document_id'], ['tender_document.id']),
        sa.ForeignKeyConstraint(['notice_id'], ['tender_notice.id']),
        sa.ForeignKeyConstraint(['match_batch_id'],
                                ['catalog_import_batch.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_tender_position_document_id'),
                    'tender_position', ['document_id'], unique=False)
    op.create_index(op.f('ix_tender_position_notice_id'),
                    'tender_position', ['notice_id'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_tender_position_notice_id'),
                  table_name='tender_position')
    op.drop_index(op.f('ix_tender_position_document_id'),
                  table_name='tender_position')
    op.drop_table('tender_position')
    op.drop_index(op.f('ix_tender_document_notice_id'),
                  table_name='tender_document')
    op.drop_table('tender_document')
