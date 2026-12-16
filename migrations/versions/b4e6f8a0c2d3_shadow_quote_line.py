"""shadow_quote_line: the staff's actually-sent quotes (shadow operation)

Pilot weeks 2-3 run the system in shadow: it drafts, the staff keep
their old process and nothing is mailed (SHADOW_MODE forces the mail
sink). The quotes the staff really sent are imported line by line from
their export (scripts.shadow import) and compared with the system's
drafts (scripts.shadow report). INSERT-only; references are stored as
given and resolved at report time.

Revision ID: b4e6f8a0c2d3
Revises: a3d5e7f9b1c2
Create Date: 2026-09-26 12:00:00.000000
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = 'b4e6f8a0c2d3'
down_revision = 'a3d5e7f9b1c2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'shadow_quote_line',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('import_run', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('source_filename', sa.String(length=255), nullable=False),
        sa.Column('source_sha256', sa.String(length=64), nullable=False),
        sa.Column('row_no', sa.Integer(), nullable=False),
        sa.Column('inquiry_ref', sa.String(length=255), nullable=True),
        sa.Column('customer_ref', sa.String(length=255), nullable=True),
        sa.Column('inquiry_date', sa.Date(), nullable=True),
        sa.Column('article_no', sa.String(length=64), nullable=False),
        sa.Column('quantity', sa.Numeric(12, 3), nullable=False),
        sa.Column('unit_price', sa.Numeric(14, 4), nullable=False),
        sa.Column('sent_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('sent_at_precision', sa.String(length=8), nullable=False),
        sa.CheckConstraint("sent_at_precision IN ('minute', 'day')",
                           name='ck_shadow_quote_line_precision'),
        sa.CheckConstraint('quantity > 0', name='ck_shadow_quote_line_qty'),
        sa.CheckConstraint('unit_price >= 0',
                           name='ck_shadow_quote_line_price'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_shadow_quote_line_import_run', 'shadow_quote_line',
                    ['import_run'])
    op.create_index('ix_shadow_quote_line_source_sha256',
                    'shadow_quote_line', ['source_sha256'])


def downgrade() -> None:
    op.drop_index('ix_shadow_quote_line_source_sha256',
                  table_name='shadow_quote_line')
    op.drop_index('ix_shadow_quote_line_import_run',
                  table_name='shadow_quote_line')
    op.drop_table('shadow_quote_line')
