"""Payments table — Founders Club ₹199 gate fee (Razorpay).

One row per submission payment intent. The submission's `paid` flag (added in
0010) is what the pipeline reads; this table is the provider-facing audit
record. Never delete rows.

Revision ID: 0011
Revises: 0010
Create Date: 2026-06-01 00:10:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: Union[str, None] = "0010"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "payments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("submission_id", sa.Uuid(), sa.ForeignKey("submissions.id"), nullable=False),
        sa.Column("founder_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("amount_inr", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="INR"),
        sa.Column("provider", sa.String(length=16), nullable=False, server_default="razorpay"),
        sa.Column("provider_order_id", sa.String(length=64), nullable=True),
        sa.Column("provider_payment_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="CREATED"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_payments_submission", "payments", ["submission_id"])
    op.create_index("ix_payments_order", "payments", ["provider_order_id"])


def downgrade() -> None:
    op.drop_index("ix_payments_order", table_name="payments")
    op.drop_index("ix_payments_submission", table_name="payments")
    op.drop_table("payments")
