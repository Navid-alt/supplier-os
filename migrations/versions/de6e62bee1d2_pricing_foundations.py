"""pricing foundations: catalog_product.rabattgruppe + unit, catalog_cost_price

Rabattgruppe discounts (precedence: MOST SPECIFIC WINS)
need the discount group on the article — DATANORM carries it in A-record
field 10 and ERP exports in their own column, but the importer used it
only to mine the group NAME for enrichment and then dropped it.

catalog_cost_price is the INSERT-only Einkaufspreis overlay keyed by
article_no: the real ARI batch carries 0/1827 cost prices, so the margin
floor never fired on a real catalog. Batches stay immutable and pinned;
EK lists arrive as their own versioned rows.

Revision ID: de6e62bee1d2
Revises: e468928e072a
Create Date: 2026-09-25 10:00:00.000000
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = 'de6e62bee1d2'
down_revision = 'e468928e072a'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('catalog_product',
                  sa.Column('rabattgruppe', sa.String(length=32),
                            nullable=True))
    op.add_column('catalog_product',
                  sa.Column('unit', sa.String(length=16), nullable=True))
    op.create_index(op.f('ix_catalog_product_rabattgruppe'),
                    'catalog_product', ['rabattgruppe'], unique=False)
    op.create_table(
        'catalog_cost_price',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('article_no', sa.String(length=64), nullable=False),
        sa.Column('cost_price', sa.Numeric(precision=12, scale=2),
                  nullable=False),
        sa.Column('currency', sa.String(length=3), nullable=False),
        sa.Column('valid_from', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('source_filename', sa.String(length=255), nullable=True),
        sa.Column('import_run', postgresql.UUID(as_uuid=True),
                  nullable=True),
        sa.CheckConstraint('cost_price >= 0',
                           name='ck_catalog_cost_price_nonneg'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_catalog_cost_price_article_no'),
                    'catalog_cost_price', ['article_no'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_catalog_cost_price_article_no'),
                  table_name='catalog_cost_price')
    op.drop_table('catalog_cost_price')
    op.drop_index(op.f('ix_catalog_product_rabattgruppe'),
                  table_name='catalog_product')
    op.drop_column('catalog_product', 'unit')
    op.drop_column('catalog_product', 'rabattgruppe')
