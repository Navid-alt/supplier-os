"""llm_call.provider: which provider answered the call

LLM_PROVIDER=recorded (demo box) answers from recordings of earlier live
runs. Those rows must stay distinguishable from real model calls — in
cost statistics, in the calibration data and for anyone reading the
registry — so every call now records the provider it went to. Existing
rows stay NULL (they predate the column; all were live calls).

Revision ID: a3d5e7f9b1c2
Revises: cb1ef001b9a2
Create Date: 2026-09-26 10:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = 'a3d5e7f9b1c2'
down_revision = 'cb1ef001b9a2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('llm_call', sa.Column('provider', sa.String(length=32),
                                        nullable=True))


def downgrade() -> None:
    op.drop_column('llm_call', 'provider')
