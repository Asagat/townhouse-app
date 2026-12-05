"""Построение распределений платежей по начислениям и пересборка регистра.

Разовая миграция данных: переводит `accounts_register` с распределения «по приоритету
услуг» на FIFO по начислениям (`payment_allocations`). Сумма списаний и баланс счёта
не меняются — меняется только разбивка по услугам/начислениям.

Проверки:
  * для каждого счёта новая сумма списаний равна прежней (иначе счёт пропускается,
    пока не указан --force);
  * после записи — `check_register_integrity` (начисления, распределения, баланс,
    разбивка по услугам).

Запуск из каталога backend:
    python migrations/build_payment_allocations.py             # dry-run
    python migrations/build_payment_allocations.py --apply     # применить
    python migrations/build_payment_allocations.py --apply --account-id 4
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from allocations import (  # noqa: E402
    apply_register,
    compute,
    load_charges_with_credit,
    load_payments,
    rebuild_allocations,
)
from database import SessionLocal  # noqa: E402
from models import recalculate_account_balance  # noqa: E402
from writeoffs import check_register_integrity  # noqa: E402

TOLERANCE = 0.01


def _sum_expense(db, account_id: int) -> float:
    return float(
        db.execute(
            text(
                "SELECT COALESCE(SUM(expense), 0) FROM accounts_register "
                "WHERE account_id = :a"
            ),
            {"a": account_id},
        ).scalar()
        or 0.0
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="FIFO-распределение платежей по начислениям")
    parser.add_argument("--apply", action="store_true", help="применить изменения")
    parser.add_argument("--account-id", type=int, default=None, help="только один счёт")
    parser.add_argument("--force", action="store_true", help="применять даже при изменении суммы")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        if args.account_id:
            account_ids = [args.account_id]
        else:
            account_ids = [
                int(r[0])
                for r in db.execute(text("SELECT id FROM accounts ORDER BY id")).fetchall()
            ]

        plans = []
        skipped = []
        for account_id in account_ids:
            charges, credit_left = load_charges_with_credit(db, account_id)
            payments = load_payments(db, account_id)
            result = compute(charges, payments, advance_credit=credit_left)
            old_expense = round(_sum_expense(db, account_id), 2)
            new_expense = result.allocated_total
            plan = {
                "account_id": account_id,
                "old_expense": old_expense,
                "new_expense": new_expense,
                "allocations": len(result.allocations),
                "advance": result.advance,
                "debt": round(sum(result.debt_by_service().values()), 2),
            }
            if abs(old_expense - new_expense) > TOLERANCE and not args.force:
                skipped.append(plan)
            else:
                plans.append(plan)

        print(f"Счетов: {len(account_ids)}; к переносу: {len(plans)}; пропущено: {len(skipped)}")
        print(f"Распределений будет создано: {sum(p['allocations'] for p in plans)}")
        print(f"Списания (было): {round(sum(p['old_expense'] for p in plans), 2)}")
        print(f"Списания (станет): {round(sum(p['new_expense'] for p in plans), 2)}")
        for p in skipped:
            print(
                f"  ПРОПУСК счёт {p['account_id']}: было {p['old_expense']:.2f}, "
                f"станет {p['new_expense']:.2f} (нужен --force)"
            )
        for p in plans[:5]:
            print(
                f"  счёт {p['account_id']}: списания {p['old_expense']:.2f} -> "
                f"{p['new_expense']:.2f}, распределений {p['allocations']}, "
                f"долг {p['debt']:.2f}, аванс {p['advance']:.2f}"
            )

        if not args.apply:
            print("Режим: dry-run (ничего не записано)")
            return 0

        ids = [p["account_id"] for p in plans]
        rebuild_allocations(db, ids)
        apply_register(db, ids)
        for account_id in ids:
            recalculate_account_balance(db, account_id)
        db.commit()

        bad = []
        for account_id in ids:
            integrity = check_register_integrity(db, account_id)
            if not integrity["consistent"]:
                bad.append((account_id, integrity))
        print(f"Применено счетов: {len(ids)}; несогласованных: {len(bad)}")
        for account_id, integrity in bad[:5]:
            print(f"  счёт {account_id}: {integrity}")
        return 0 if not bad else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
