"""add YouPI payment orders

Revision ID: f4a17c2d9b60
Revises: ecbdad42974e
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f4a17c2d9b60"
down_revision: Union[str, Sequence[str], None] = "ecbdad42974e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "youpi_payment_orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_id", sa.String(length=100), nullable=False, unique=True),
        sa.Column("payment_id", sa.String(length=100), nullable=True, unique=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("amount_total", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=10), nullable=False, server_default="INR"),
        sa.Column("status", sa.String(length=30), nullable=False, server_default="pending"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_youpi_payment_orders_order_id", "youpi_payment_orders", ["order_id"], unique=True)
    op.create_index("ix_youpi_payment_orders_payment_id", "youpi_payment_orders", ["payment_id"], unique=True)
    op.create_index("ix_youpi_payment_orders_user_id", "youpi_payment_orders", ["user_id"])
    op.create_index("ix_youpi_payment_orders_status", "youpi_payment_orders", ["status"])


def downgrade() -> None:
    op.drop_table("youpi_payment_orders")
