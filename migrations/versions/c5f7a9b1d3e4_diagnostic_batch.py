"""diagnostic_batch + inquiry.diagnostic_batch_id (the Diagnose)

The Diagnose workflow runs a redacted sample set through the
pipeline, has them labeled, and reports the measured accuracy. Each
run is a named batch; its inquiries carry the batch id (their mail only
ever goes to the sink). The final report sets report_date and
purge_after = report + 30 days; the weekly redaction job then purges
every inquiry of the batch (the Art.-17 path) and stamps purged_at.

Revision ID: c5f7a9b1d3e4
Revises: b4e6f8a0c2d3
Create Date: 2026-09-26 14:00:00.000000
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = 'c5f7a9b1d3e4'
down_revision = 'b4e6f8a0c2d3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'diagnostic_batch',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('name', sa.String(length=128), nullable=False),
        sa.Column('report_date', sa.DateTime(timezone=True), nullable=True),
        sa.Column('purge_after', sa.DateTime(timezone=True), nullable=True),
        sa.Column('purged_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name', name='uq_diagnostic_batch_name'),
    )
    op.add_column('inquiry', sa.Column(
        'diagnostic_batch_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key('fk_inquiry_diagnostic_batch', 'inquiry',
                          'diagnostic_batch', ['diagnostic_batch_id'], ['id'])
    op.create_index('ix_inquiry_diagnostic_batch_id', 'inquiry',
                    ['diagnostic_batch_id'])


def downgrade() -> None:
    op.drop_index('ix_inquiry_diagnostic_batch_id', table_name='inquiry')
    op.drop_constraint('fk_inquiry_diagnostic_batch', 'inquiry',
                       type_='foreignkey')
    op.drop_column('inquiry', 'diagnostic_batch_id')
    op.drop_table('diagnostic_batch')
