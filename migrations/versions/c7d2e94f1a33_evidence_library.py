"""evidence library: evidence_item + criterion_evidence (T5)

Revision ID: c7d2e94f1a33
Revises: a91c4e77d208
Create Date: 2026-08-07 09:00:00.000000
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = 'c7d2e94f1a33'
down_revision = 'a91c4e77d208'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'evidence_item',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('kind', sa.String(length=24), nullable=False),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('issuer', sa.String(length=255), nullable=True),
        sa.Column('attributes', postgresql.JSONB(astext_type=sa.Text()),
                  nullable=False),
        sa.Column('valid_from', sa.DateTime(timezone=True), nullable=True),
        sa.Column('valid_until', sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column('issued_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('file_path', sa.String(length=512), nullable=True),
        sa.Column('contact_person', sa.String(length=255), nullable=True),
        sa.Column('redacted_at', sa.DateTime(timezone=True),
                  nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('replaces', postgresql.UUID(as_uuid=True),
                  nullable=True),
        sa.CheckConstraint(
            "kind IN ('zertifikat', 'registrierung', 'versicherung', "
            "'referenz', 'eigenerklaerung', 'hersteller-zertifikat', "
            "'sonstig')", name='ck_evidence_item_kind'),
        sa.ForeignKeyConstraint(['replaces'], ['evidence_item.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_evidence_item_valid_until'), 'evidence_item',
                    ['valid_until'], unique=False)
    # a renewal FORK (two rows replacing the same old row) would make
    # 'current' ambiguous — partial unique index forbids it
    op.create_index('uq_evidence_item_replaces', 'evidence_item',
                    ['replaces'], unique=True,
                    postgresql_where=sa.text('replaces IS NOT NULL'))
    op.create_table(
        'criterion_evidence',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True),
                  server_default=sa.text('now()'), nullable=False),
        sa.Column('procedure_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('criterion_id', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('evidence_id', postgresql.UUID(as_uuid=True),
                  nullable=True),
        sa.Column('match_run', postgresql.UUID(as_uuid=True),
                  nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('reasons', sa.Text(), nullable=False),
        sa.CheckConstraint(
            "status IN ('gedeckt', 'beschaffbar', 'fehlt', 'unklar')",
            name='ck_criterion_evidence_status'),
        sa.ForeignKeyConstraint(['procedure_id'],
                                ['tender_procedure.id']),
        sa.ForeignKeyConstraint(['criterion_id'],
                                ['tender_criterion.id']),
        sa.ForeignKeyConstraint(['evidence_id'], ['evidence_item.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_criterion_evidence_procedure_id'),
                    'criterion_evidence', ['procedure_id'], unique=False)
    op.create_index(op.f('ix_criterion_evidence_criterion_id'),
                    'criterion_evidence', ['criterion_id'], unique=False)
    op.create_index(op.f('ix_criterion_evidence_match_run'),
                    'criterion_evidence', ['match_run'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_criterion_evidence_match_run'),
                  table_name='criterion_evidence')
    op.drop_index(op.f('ix_criterion_evidence_criterion_id'),
                  table_name='criterion_evidence')
    op.drop_index(op.f('ix_criterion_evidence_procedure_id'),
                  table_name='criterion_evidence')
    op.drop_table('criterion_evidence')
    op.drop_index('uq_evidence_item_replaces',
                  table_name='evidence_item')
    op.drop_index(op.f('ix_evidence_item_valid_until'),
                  table_name='evidence_item')
    op.drop_table('evidence_item')
