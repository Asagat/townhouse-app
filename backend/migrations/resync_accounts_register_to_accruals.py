"""Сверка «регистр ↔ первичка ↔ распределения» и пересборка при расхождении.

Правило учёта — FIFO: платёж закрывает самые старые начисления, распределения хранятся
в `payment_allocations`, строки `accounts_register.expense` — их производное.

Что делает скрипт:
  1. dry-run: по каждому счёту запускает `check_register_integrity` (начисления,
     распределения, разбивка по услугам, баланс) и печатает несогласованные;
  2. --apply: для несогласованных счетов выполняет `rebuild_accounts_register`
     (начисления из accruals_register + распределения FIFO + строки регистра),
     затем повторяет проверку.

Запуск из каталога backend:
    python migrations/resync_accounts_register_to_accruals.py             # dry-run
    python migrations/resync_accounts_register_to_accruals.py --apply     # применить
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from database import SessionLocal  # noqa: E402
from writeoffs import check_register_integrity, rebuild_accounts_register  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Сверка и пересборка регистра взаиморасчётов")
    parser.add_argument("--apply", action="store_true", help="пересобрать несогласованные счета")
    parser.add_argument("--account-id", type=int, default=None, help="только один счёт")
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

        bad = []
        for account_id in account_ids:
            result = check_register_integrity(db, account_id)
            if not result["consistent"]:
                bad.append((account_id, result))

        print(f"Счетов проверено: {len(account_ids)}; несогласованных: {len(bad)}")
        for account_id, result in bad[:20]:
            print(
                f"  счёт {account_id}: начислено {result['accrued_settlement']:.2f}, "
                f"списано {result['written_off']:.2f}, распределено {result['allocated']:.2f}, "
                f"баланс {result['balance']:.2f}, переплачено начислений "
                f"{result['overpaid_charges']}, расхождение по услугам "
                f"{result['service_mismatch']}"
            )

        if not args.apply:
            print("Режим: dry-run (ничего не записано)")
            return 0

        if bad:
            rebuild_accounts_register(db, [a for a, _ in bad])
            db.commit()

        remaining = [
            account_id
            for account_id in account_ids
            if not check_register_integrity(db, account_id)["consistent"]
        ]
        print(f"Пересобрано: {len(bad)}; осталось несогласованных: {len(remaining)} {remaining[:10]}")
        return 0 if not remaining else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
