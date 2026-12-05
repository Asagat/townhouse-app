"""payment_allocations — распределение платежей по начислениям (FIFO)

Единый источник истины для долга по услугам: платёж закрывает конкретные начисления
(самые старые первыми), а не «услугу по приоритету». Из распределений строится
производный слой accounts_register (expense) и считаются квитанции/ЛК.

Revision ID: 0028_payment_allocations
Revises: 0027_rename_prefixes
Create Date: 2026-12-05
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0028_payment_allocations"
down_revision: Union[str, Sequence[str], None] = "0027_rename_prefixes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return name in inspect(op.get_bind()).get_table_names()


def upgrade() -> None:
    # На «свежей» БД таблицу уже создал шаг 0002 (create_all по актуальным моделям) —
    # здесь гарантируем её наличие на ранее развёрнутых БД.
    if _has_table("payment_allocations"):
        return
    op.create_table(
        "payment_allocations",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("charge_id", sa.Integer(), sa.ForeignKey("accounts_register.id", ondelete="CASCADE"), nullable=False),
        sa.Column("transaction_id", sa.Integer(), sa.ForeignKey("transactions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("amount", sa.Numeric(15, 2), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(), server_default=sa.func.now()),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.UniqueConstraint("charge_id", "transaction_id", name="uq_payment_allocations_charge_tx"),
    )
    op.create_index("ix_payment_allocations_account", "payment_allocations", ["account_id"])
    op.create_index("ix_payment_allocations_charge", "payment_allocations", ["charge_id"])
    op.create_index("ix_payment_allocations_transaction", "payment_allocations", ["transaction_id"])


def downgrade() -> None:
    op.drop_index("ix_payment_allocations_transaction", table_name="payment_allocations")
    op.drop_index("ix_payment_allocations_charge", table_name="payment_allocations")
    op.drop_index("ix_payment_allocations_account", table_name="payment_allocations")
    op.drop_table("payment_allocations")
