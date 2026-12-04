"""configurable slots per period: matches/tournaments.slots_per_period + squads.advanced_slots

Revision ID: b6e2c8f4a1d3
Revises: d2a7f4c9e1b6
Create Date: 2026-12-04 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b6e2c8f4a1d3'
down_revision: Union[str, Sequence[str], None] = 'd2a7f4c9e1b6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Additive and defaulted, so every existing match/tournament keeps exactly
    today's 2 slots per period and every squad keeps the toggle off. Guarded so
    it coexists with SQLModel.metadata.create_all() regardless of order."""
    bind = op.get_bind()
    insp = sa.inspect(bind)
    for table in ("matches", "tournaments"):
        cols = {c["name"] for c in insp.get_columns(table)}
        if "slots_per_period" not in cols:
            op.add_column(
                table,
                sa.Column("slots_per_period", sa.Integer(), server_default="2", nullable=False),
            )
    cols = {c["name"] for c in insp.get_columns("squads")}
    if "advanced_slots" not in cols:
        op.add_column(
            "squads",
            sa.Column("advanced_slots", sa.Boolean(), server_default=sa.false(), nullable=False),
        )


def downgrade() -> None:
    op.drop_column("squads", "advanced_slots")
    op.drop_column("tournaments", "slots_per_period")
    op.drop_column("matches", "slots_per_period")
