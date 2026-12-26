"""shadow traffic"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change."""
    op.add_column("routes", sa.Column("shadow_config", JSONB()))
    op.create_table(
        "shadow_results",
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("route", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("candidate_trace_id", sa.Text(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("similarity", sa.Float()),
        sa.Column(
            "created_at", TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("trace_id", name="pk_shadow_results"),
    )
    op.create_index("ix_shadow_results_created_at", "shadow_results", ["created_at"])


def downgrade() -> None:
    """Undo the change."""
    op.drop_table("shadow_results")
    op.drop_column("routes", "shadow_config")
