"""shadow_quote_line.redacted_at (customer_ref under the DSGVO scrub)

The shadow import stores the staff export's customer reference as given
— often the customer's e-mail address or name. Neither the retention
scrub nor the Art.-17 purge touched these INSERT-only rows, so the
address outlived both next to date, article and price. The redaction
job now blanks customer_ref (replacing it by the inquiry id it resolved
to, so the comparison report keeps pairing the line) and stamps this
column.

Revision ID: 6e3b9d8f2a04
Revises: 5d2a8c7e1f93
Create Date: 2026-09-27 11:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = '6e3b9d8f2a04'
down_revision = '5d2a8c7e1f93'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('shadow_quote_line', sa.Column(
        'redacted_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('shadow_quote_line', 'redacted_at')
