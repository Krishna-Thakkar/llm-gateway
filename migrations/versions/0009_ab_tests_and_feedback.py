"""a/b tests and feedback"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change."""
    op.add_column("routes", sa.Column("ab_config", JSONB()))
    op.add_column("traces", sa.Column("variant", sa.Text()))
    op.create_table(
        "feedback",
        sa.Column("team_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Text(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("comment", sa.Text()),
        sa.Column("created_at", TIMESTAMP(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("team_id", "trace_id", name="pk_feedback"),
    )


def downgrade() -> None:
    """Undo the change."""
    op.drop_table("feedback")
    op.drop_column("traces", "variant")
    op.drop_column("routes", "ab_config")
