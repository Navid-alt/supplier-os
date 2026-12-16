"""tender award

Revision ID: d4e8b3a91c22
Revises: c1f2a9d47e03
Create Date: 2026-08-01 18:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = 'd4e8b3a91c22'
down_revision = 'c1f2a9d47e03'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'tender_award',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('notice_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('buyer_name', sa.String(length=512), nullable=True),
        sa.Column('title', sa.Text(), nullable=True),
        sa.Column('lot_id', sa.String(length=64), nullable=True),
        sa.Column('winner_name', sa.Text(), nullable=True),
        sa.Column('winner_key', sa.String(length=255), nullable=True),
        sa.Column('value', sa.Numeric(precision=14, scale=2),
                  nullable=True),
        sa.Column('currency', sa.String(length=3), nullable=True),
        sa.Column('award_date', sa.DateTime(timezone=True), nullable=True),
        sa.Column('contract_start', sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column('contract_end', sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column('duration_months', sa.Integer(), nullable=True),
        sa.Column('framework', sa.Boolean(), nullable=True),
        sa.Column('expiry_basis', sa.String(length=16), nullable=True),
        sa.ForeignKeyConstraint(['notice_id'], ['tender_notice.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_tender_award_notice_id'), 'tender_award',
                    ['notice_id'], unique=False)
    op.create_index(op.f('ix_tender_award_winner_key'), 'tender_award',
                    ['winner_key'], unique=False)
    op.create_index(op.f('ix_tender_award_award_date'), 'tender_award',
                    ['award_date'], unique=False)
    op.create_index(op.f('ix_tender_award_contract_end'), 'tender_award',
                    ['contract_end'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_tender_award_contract_end'),
                  table_name='tender_award')
    op.drop_index(op.f('ix_tender_award_award_date'),
                  table_name='tender_award')
    op.drop_index(op.f('ix_tender_award_winner_key'),
                  table_name='tender_award')
    op.drop_index(op.f('ix_tender_award_notice_id'),
                  table_name='tender_award')
    op.drop_table('tender_award')
