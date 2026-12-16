"""customer_contact + customer_domain — customer matching foundation

Intake bound customers by sender DOMAIN only, via one
customer.default_email_domain per customer. Two gaps for a real pilot:
small trade customers write from freemail addresses (gmx.at, web.de,
t-online.de ...), which a domain rule can never identify — and must
never bind, or every gmx sender inherits one customer's Stammrabatt;
and a customer may own several company domains. customer_contact maps
an exact address to its customer (matched first); customer_domain maps
company domains (UNIQUE — one domain names one customer, no silent
pick between two). Both lower-cased by CHECK so matching is an index
lookup. customer.erp_customer_no gains a partial unique index: it is
the natural key scripts/import_customers.py upserts on.

Revision ID: e468928e072a
Revises: 99fe5233084c
Create Date: 2026-09-25 12:00:00.000000
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = 'e468928e072a'
down_revision = '99fe5233084c'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'customer_contact',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('customer_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('name', sa.String(length=255), nullable=True),
        sa.CheckConstraint('email = lower(email)',
                           name='ck_customer_contact_email_lower'),
        sa.ForeignKeyConstraint(['customer_id'], ['customer.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('email'),
    )
    op.create_index(op.f('ix_customer_contact_customer_id'),
                    'customer_contact', ['customer_id'], unique=False)
    op.create_table(
        'customer_domain',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('customer_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('domain', sa.String(length=255), nullable=False),
        sa.CheckConstraint('domain = lower(domain)',
                           name='ck_customer_domain_lower'),
        sa.ForeignKeyConstraint(['customer_id'], ['customer.id']),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('domain'),
    )
    op.create_index(op.f('ix_customer_domain_customer_id'),
                    'customer_domain', ['customer_id'], unique=False)
    op.create_index('uq_customer_erp_customer_no', 'customer',
                    ['erp_customer_no'], unique=True,
                    postgresql_where=sa.text('erp_customer_no IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('uq_customer_erp_customer_no', table_name='customer')
    op.drop_index(op.f('ix_customer_domain_customer_id'),
                  table_name='customer_domain')
    op.drop_table('customer_domain')
    op.drop_index(op.f('ix_customer_contact_customer_id'),
                  table_name='customer_contact')
    op.drop_table('customer_contact')
