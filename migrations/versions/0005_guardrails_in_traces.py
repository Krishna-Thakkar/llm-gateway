"""topic check and repair in traces"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change. Older requests had no guardrails."""
    op.add_column("traces", sa.Column("topic_check", sa.Text()))
    repaired = sa.Column("repaired", sa.Boolean(), nullable=False, server_default=sa.false())
    op.add_column("traces", repaired)


def downgrade() -> None:
    """Undo the change."""
    op.drop_column("traces", "repaired")
    op.drop_column("traces", "topic_check")
