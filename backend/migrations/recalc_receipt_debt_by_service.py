"""Пересчёт уже выпущенных квитанций: раскладка долга по услугам.

Зачем
-----
Раньше «Долг» и «Переплата» квитанции садились на одну строку «Фонд развития»,
а долг по услугам не раскладывался. Теперь квитанция считает долг прошлых периодов
по услугам (платежи гасят самые старые начисления — FIFO, см. `allocations.py`),
а переплата показывается отдельной строкой «Остаток на лицевом счёте».

ВАЖНО: квитанция — выданный документ. Скрипт НЕ меняет её итоги
(`debt`, `overpayment`, `payable_amount`) — только раскладывает уже зафиксированный
«Долг» по услугам и убирает «Переплату» из строк в итоговую строку. Так исправляется
представление, но суммы в квитанциях остаются теми, что были выданы жителям.

Раскладка:
  * если FIFO-долг совпадает с итогом квитанции — берётся как есть;
  * если отличается — распределяется пропорционально FIFO-долгу (сумма = итог);
  * если FIFO-долга нет, а в квитанции долг есть (исторические снимки) — раскладка
    не трогается, чтобы не выдумывать данные.

Регистры (accounts_register/cash_register) НЕ меняются — пересчёт производный,
перепроводка регистров не требуется.

Запуск из каталога backend:
    python migrations/recalc_receipt_debt_by_service.py             # dry-run
    python migrations/recalc_receipt_debt_by_service.py --apply     # применить
    python migrations/recalc_receipt_debt_by_service.py --apply --receipt-id 1837
"""

from __future__ import annotations

import argparse
import calendar
import os
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text  # noqa: E402

from database import SessionLocal  # noqa: E402
from allocations import compute, load_charges_with_credit, load_payments  # noqa: E402
from models import ReceiptDocument, ReceiptItem  # noqa: E402

CHANGE_DESCRIPTION = "долг по услугам (FIFO); переплата — остаток на лицевом счёте"
TOLERANCE = 0.01


def _f(value) -> float:
    return float(value or 0)


def _service_name(db, service_id: int) -> str:
    name = db.execute(
        text("SELECT services_type FROM services_type WHERE id = :s"), {"s": service_id}
    ).scalar()
    return name or ""


def _migration_user_id(db) -> int | None:
    value = db.execute(
        text("SELECT id FROM users WHERE username = 'migration' ORDER BY id LIMIT 1")
    ).scalar()
    return int(value) if value else None


def _scale_to_target(base: dict[int, float], target: float) -> dict[int, float]:
    base_total = round(sum(base.values()), 2)
    scale = target / base_total
    scaled = {k: round(v * scale, 2) for k, v in base.items() if v > 0}
    diff = round(target - sum(scaled.values()), 2)
    if abs(diff) > 0 and scaled:
        key = max(scaled, key=lambda k: scaled[k])
        scaled[key] = round(scaled[key] + diff, 2)
    return scaled


def prior_accrued_by_service(charges) -> dict[int, float]:
    """Начислено по услугам до начала периода (запасная база для раскладки)."""
    result: dict[int, float] = {}
    for charge in charges:
        if charge.service_id is None:
            continue
        result[charge.service_id] = result.get(charge.service_id, 0.0) + charge.amount
    return result


def fit_debt(
    computed: dict[int, float],
    target: float,
    fallback: dict[int, float] | None = None,
) -> tuple[dict[int, float], str]:
    """Приводит FIFO-долг к итогу квитанции. Возвращает (карта, режим)."""
    target = round(target, 2)
    computed_total = round(sum(computed.values()), 2)
    if target <= TOLERANCE:
        return {}, "zero"
    if abs(computed_total - target) <= TOLERANCE:
        return {k: round(v, 2) for k, v in computed.items()}, "exact"
    if computed_total > TOLERANCE:
        return _scale_to_target(computed, target), "scaled"
    # FIFO-долга нет (исторический снимок), но в квитанции долг есть:
    # раскладываем пропорционально начислениям прошлых периодов по услугам.
    base = {k: v for k, v in (fallback or {}).items() if v > 0}
    if base:
        return _scale_to_target(base, target), "scaled_accrued"
    return {}, "keep"


def main() -> int:
    parser = argparse.ArgumentParser(description="Раскладка долга квитанций по услугам")
    parser.add_argument("--apply", action="store_true", help="применить изменения (иначе dry-run)")
    parser.add_argument("--receipt-id", type=int, default=None, help="только одна квитанция")
    parser.add_argument("--account-id", type=int, default=None, help="только квитанции счёта")
    parser.add_argument("--limit", type=int, default=None, help="ограничить число квитанций")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        user_id = _migration_user_id(db)
        query = db.query(ReceiptDocument).order_by(ReceiptDocument.id)
        if args.receipt_id:
            query = query.filter(ReceiptDocument.id == args.receipt_id)
        if args.account_id:
            query = query.filter(ReceiptDocument.account_id == args.account_id)
        if args.limit:
            query = query.limit(args.limit)
        receipts = query.all()

        events_cache: dict[int, list] = {}
        changed_receipts = 0
        changed_items = 0
        created_items = 0
        modes = {"exact": 0, "scaled": 0, "scaled_accrued": 0, "keep": 0, "zero": 0}
        examples: list[str] = []

        for receipt in receipts:
            if receipt.account_id not in events_cache:
                charges_cached, credit_cached = load_charges_with_credit(db, receipt.account_id)
                events_cache[receipt.account_id] = (
                    charges_cached,
                    credit_cached,
                    load_payments(db, receipt.account_id),
                )

            year, month = int(receipt.period_year), int(receipt.period_month)
            start = date(year, month, 1)
            end = date(year, month, calendar.monthrange(year, month)[1])
            charges_all, credit_left, payments_all = events_cache[receipt.account_id]
            # Копии: compute() уменьшает remaining у объектов, кэш переиспользуется.
            charges = [replace(c) for c in charges_all if c.date < start]
            payments = [replace(p) for p in payments_all if p.date < end + timedelta(days=1)]
            allocation = compute(charges, payments, advance_credit=credit_left)
            debt_map, mode = fit_debt(
                allocation.debt_by_service(),
                _f(receipt.debt),
                prior_accrued_by_service(charges),
            )
            modes[mode] += 1
            keep_existing = mode == "keep"

            items = (
                db.query(ReceiptItem)
                .filter(ReceiptItem.receipt_id == receipt.id)
                .order_by(ReceiptItem.id)
                .all()
            )
            seen: set[int | None] = set()
            item_changes = 0
            new_rows = 0

            for item in items:
                svc_id = item.services_type_id
                if keep_existing:
                    new_debt = round(_f(item.debt), 2)
                elif svc_id in seen:
                    new_debt = 0.0
                else:
                    new_debt = round(debt_map.get(svc_id, 0.0), 2)
                    seen.add(svc_id)
                new_payable = round(_f(item.amount) + new_debt, 2)
                if (
                    abs(_f(item.debt) - new_debt) > TOLERANCE
                    or abs(_f(item.overpayment)) > TOLERANCE
                    or abs(_f(item.payable) - new_payable) > TOLERANCE
                ):
                    item_changes += 1
                    if args.apply:
                        item.debt = Decimal(str(new_debt))
                        item.overpayment = Decimal("0")
                        item.payable = Decimal(str(new_payable))

            if not keep_existing:
                for svc_id, debt_value in debt_map.items():
                    if svc_id in seen or debt_value <= TOLERANCE:
                        continue
                    new_rows += 1
                    if args.apply:
                        db.add(
                            ReceiptItem(
                                receipt_id=receipt.id,
                                services_type_id=svc_id,
                                service_name=_service_name(db, svc_id),
                                reading_prev=None,
                                reading_curr=None,
                                quantity=0,
                                tariff=0,
                                amount=Decimal("0"),
                                debt=Decimal(str(round(debt_value, 2))),
                                overpayment=Decimal("0"),
                                payable=Decimal(str(round(debt_value, 2))),
                            )
                        )

            if item_changes or new_rows:
                changed_receipts += 1
                changed_items += item_changes
                created_items += new_rows
                if len(examples) < 10:
                    examples.append(
                        f"  №{receipt.id} ({year}-{month:02d}, счёт {receipt.account_id}): "
                        f"долг {_f(receipt.debt):.2f} ({mode}), строк изменено "
                        f"{item_changes}, добавлено {new_rows}"
                    )
                if args.apply:
                    receipt.change_description = CHANGE_DESCRIPTION
                    receipt.updated_by = user_id
                    receipt.updated_at = datetime.now()

        if args.apply:
            db.commit()

        print(f"Квитанций проверено: {len(receipts)}")
        print(f"Требуют изменений: {changed_receipts}")
        print(f"Строк обновлено: {changed_items}, добавлено: {created_items}")
        print(
            "Режимы раскладки: точная {exact}, пропорциональная {scaled}, "
            "по начислениям {scaled_accrued}, без изменений {keep}, "
            "долга нет {zero}".format(**modes)
        )
        if examples:
            print("Примеры:")
            print("\n".join(examples))
        print("Режим:", "ПРИМЕНЕНО" if args.apply else "dry-run (ничего не записано)")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
