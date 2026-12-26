"""shop of the refund agent"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply the change."""
    op.execute("CREATE SCHEMA shop")
    op.execute("CREATE SEQUENCE shop.order_number START 1001")
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("messages", JSONB(), nullable=False),
        sa.Column("escalation", sa.Text()),
        sa.Column(
            "created_at", TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_conversations"),
        schema="shop",
    )
    op.create_table(
        "orders",
        sa.Column(
            "id",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'TOM-' || nextval('shop.order_number')"),
        ),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("items", JSONB(), nullable=False),
        sa.Column("amount_micro_inr", sa.BigInteger(), nullable=False),
        sa.Column("delivered_at", TIMESTAMP(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_orders"),
        sa.ForeignKeyConstraint(
            ["conversation_id"], ["shop.conversations.id"], name="fk_orders_conversation_id"
        ),
        schema="shop",
    )
    op.create_index("ix_orders_conversation_id", "orders", ["conversation_id"], schema="shop")
    op.create_table(
        "refunds",
        sa.Column("order_id", sa.Text(), nullable=False),
        sa.Column("amount_micro_inr", sa.BigInteger(), nullable=False),
        sa.Column("issue", sa.Text(), nullable=False),
        sa.Column(
            "created_at", TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("order_id", name="pk_refunds"),
        sa.ForeignKeyConstraint(["order_id"], ["shop.orders.id"], name="fk_refunds_order_id"),
        schema="shop",
    )


def downgrade() -> None:
    """Undo the change."""
    op.execute("DROP SCHEMA shop CASCADE")
