"""redacted input and output in traces"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change. Older traces kept no text."""
    op.add_column("traces", sa.Column("input", sa.Text()))
    op.add_column("traces", sa.Column("output", sa.Text()))
    kinds = postgresql.ARRAY(sa.Text())
    redacted = sa.Column("redacted", kinds, nullable=False, server_default="{}")
    op.add_column("traces", redacted)


def downgrade() -> None:
    """Undo the change."""
    for name in ("redacted", "output", "input"):
        op.drop_column("traces", name)
