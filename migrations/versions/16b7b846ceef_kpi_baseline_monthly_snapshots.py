"""kpi_baseline + monthly kpi snapshots

The pilot contract judges time-to-quote against a DIAGNOSTIC BASELINE
measured before the pilot ("halbiert?"). It had nowhere to live: the
baseline is now an INSERT-only row per setting (metric, value,
measured_on, actor) — the newest row is current, the table is its own
audit trail.

kpi_snapshot gains kind ('cumulative' = the existing weekly chain whose
period starts at the first inquiry ever; 'monthly' = one calendar month
with its archived PDF one-pager, report_ref) and a partial unique index:
one monthly snapshot per month, so a retried chain job cannot write two.

Revision ID: 16b7b846ceef
Revises: 1b20e1d792f1
Create Date: 2026-09-25 12:00:00.000000
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = '16b7b846ceef'
down_revision = '1b20e1d792f1'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'kpi_baseline',
        sa.Column('metric', sa.String(length=64), nullable=False),
        sa.Column('value', sa.Numeric(precision=12, scale=2),
                  nullable=False),
        sa.Column('measured_on', sa.Date(), nullable=False),
        sa.Column('note', sa.Text(), nullable=True),
        sa.Column('actor', sa.String(length=255), nullable=False),
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint('value > 0', name='ck_kpi_baseline_value'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_kpi_baseline_metric', 'kpi_baseline', ['metric'])

    op.add_column('kpi_snapshot', sa.Column(
        'kind', sa.String(length=16), server_default='cumulative',
        nullable=False))
    op.add_column('kpi_snapshot', sa.Column(
        'report_ref', sa.String(length=512), nullable=True))
    op.create_check_constraint(
        'ck_kpi_snapshot_kind', 'kpi_snapshot',
        "kind IN ('cumulative', 'monthly')")
    op.create_index(
        'uq_kpi_snapshot_monthly_period', 'kpi_snapshot', ['period_start'],
        unique=True, postgresql_where=sa.text("kind = 'monthly'"))


def downgrade() -> None:
    op.drop_index('uq_kpi_snapshot_monthly_period',
                  table_name='kpi_snapshot')
    op.drop_constraint('ck_kpi_snapshot_kind', 'kpi_snapshot',
                       type_='check')
    op.drop_column('kpi_snapshot', 'report_ref')
    op.drop_column('kpi_snapshot', 'kind')
    op.drop_index('ix_kpi_baseline_metric', table_name='kpi_baseline')
    op.drop_table('kpi_baseline')
