"""semantic cache"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

TEAMS = [
    sa.Column("cache_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    sa.Column("cache_threshold", sa.Float(), nullable=False, server_default="0.7"),
    sa.Column("cache_ttl_seconds", sa.Integer(), nullable=False, server_default="3600"),
]
TRACES = [
    sa.Column("cache", sa.Text()),
    sa.Column("cache_similarity", sa.Float()),
    sa.Column("cache_trace_id", sa.Text()),
    sa.Column("saved_micro_inr", sa.BigInteger(), nullable=False, server_default="0"),
]


def upgrade() -> None:
    """Apply the change. Teams that exist get the same settings as new ones."""
    for column in TEAMS:
        op.add_column("teams", column)
    for column in TRACES:
        op.add_column("traces", column)


def downgrade() -> None:
    """Undo the change."""
    for column in TRACES:
        op.drop_column("traces", column.name)
    for column in TEAMS:
        op.drop_column("teams", column.name)
