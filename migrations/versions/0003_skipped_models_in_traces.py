"""skipped models in traces"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change. Older traces did not note this, so they get an empty list."""
    skipped = sa.Column("skipped", postgresql.ARRAY(sa.Text()), nullable=False, server_default="{}")
    op.add_column("traces", skipped)


def downgrade() -> None:
    """Undo the change."""
    op.drop_column("traces", "skipped")
