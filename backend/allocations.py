"""Распределение платежей по начислениям (открытые позиции, FIFO).

Единый источник истины для долга по услугам. Платёж закрывает **конкретные
начисления**, начиная с самых старых; нераспределённые деньги — переплата (аванс).
Из распределений строятся:

* `payment_allocations` — таблица распределений (платёж → начисление);
* `accounts_register.expense` — производные строки списания (одна на распределение),
  поэтому разбивка по услугам в регистре совпадает с квитанцией/ЛК;
* долг по услугам = сумма непогашенных начислений этой услуги.

Модуль ничего не решает «по приоритету услуг» — только FIFO по дате начисления
(начисления одного дня — по id). Даты берутся по первичным документам.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session

from models import PaymentAllocation, recalculate_account_balance


@dataclass
class Charge:
    """Начисление (income-строка регистра взаиморасчётов)."""

    id: int
    date: date
    service_id: int | None
    accrual_id: int | None
    amount: float
    remaining: float = 0.0

    def __post_init__(self) -> None:
        self.remaining = self.amount


@dataclass
class Payment:
    """Поступление на счёт (положительная строка денежного регистра)."""

    transaction_id: int
    date: date
    amount: float
    remaining: float = 0.0

    def __post_init__(self) -> None:
        self.remaining = self.amount


@dataclass
class Allocation:
    charge: Charge
    payment: Payment
    amount: float


@dataclass
class AllocationResult:
    allocations: list[Allocation] = field(default_factory=list)
    unpaid: list[Charge] = field(default_factory=list)
    advance: float = 0.0

    @property
    def allocated_total(self) -> float:
        return round(sum(a.amount for a in self.allocations), 2)

    def debt_by_service(self) -> dict[int, float]:
        result: dict[int, float] = {}
        for charge in self.unpaid:
            if charge.service_id is None or charge.remaining <= 0.004:
                continue
            result[charge.service_id] = round(
                result.get(charge.service_id, 0.0) + charge.remaining, 2
            )
        return result


def load_charges(
    db: Session, account_id: int, before: date | None = None
) -> list[Charge]:
    """Начисления счёта по дате первичного документа (accrual_date)."""
    sql = """
        SELECT ar.id,
               COALESCE(acc.accrual_date, ar.operation_date::date) AS d,
               ar.services_type_id, ar.accrual_id, ar.income
        FROM accounts_register ar
        LEFT JOIN accruals_register acc ON acc.id = ar.accrual_id
        WHERE ar.account_id = :a AND ar.income > 0
    """
    params: dict = {"a": account_id}
    if before is not None:
        sql += " AND COALESCE(acc.accrual_date, ar.operation_date::date) < :before"
        params["before"] = before
    sql += " ORDER BY d, ar.id"
    rows = db.execute(text(sql), params).fetchall()
    return [
        Charge(id=int(r[0]), date=r[1], service_id=r[2], accrual_id=r[3], amount=float(r[4]))
        for r in rows
    ]


def load_payments(
    db: Session, account_id: int, before: date | None = None
) -> list[Payment]:
    """Поступления на счёт (положительный нетто по кассе) по дате документа."""
    sql = """
        SELECT cr.transaction_id,
               COALESCE(t.transaction_date::date, cr.operation_date::date) AS d,
               cr.income - cr.expense AS net
        FROM cash_register cr
        LEFT JOIN transactions t ON t.id = cr.transaction_id
        WHERE cr.account_id = :a AND (cr.income - cr.expense) > 0
          AND cr.transaction_id IS NOT NULL
    """
    params: dict = {"a": account_id}
    if before is not None:
        sql += " AND COALESCE(t.transaction_date::date, cr.operation_date::date) < :before"
        params["before"] = before
    sql += " ORDER BY d, cr.id"
    rows = db.execute(text(sql), params).fetchall()
    return [
        Payment(transaction_id=int(r[0]), date=r[1], amount=float(r[2])) for r in rows
    ]


def load_charges_with_credit(
    db: Session, account_id: int, before: date | None = None
) -> tuple[list[Charge], float]:
    """Начисления и кредит от отрицательных корректировок.

    Отрицательное начисление (сторно/корректировка) уменьшает долг: сначала по своей
    услуге (самые старые позиции), затем по остальным (FIFO). Остаток кредита — аванс.
    Возвращает (положительные начисления с учётом неттинга, остаток кредита).
    """
    sql = """
        SELECT ar.id,
               COALESCE(acc.accrual_date, ar.operation_date::date) AS d,
               ar.services_type_id, ar.accrual_id, ar.income
        FROM accounts_register ar
        LEFT JOIN accruals_register acc ON acc.id = ar.accrual_id
        WHERE ar.account_id = :a AND ar.income <> 0
    """
    params: dict = {"a": account_id}
    if before is not None:
        sql += " AND COALESCE(acc.accrual_date, ar.operation_date::date) < :before"
        params["before"] = before
    sql += " ORDER BY d, ar.id"
    rows = db.execute(text(sql), params).fetchall()

    charges = [
        Charge(id=int(r[0]), date=r[1], service_id=r[2], accrual_id=r[3], amount=float(r[4]))
        for r in rows
        if float(r[4]) > 0
    ]
    credits = [
        (r[1], r[2], -float(r[4])) for r in rows if float(r[4]) < 0
    ]
    credit_left = 0.0
    for _d, svc_id, amount in credits:
        left = amount
        for ch in charges:
            if left <= 0.004:
                break
            if svc_id is not None and ch.service_id != svc_id:
                continue
            take = min(left, ch.remaining)
            ch.remaining = round(ch.remaining - take, 2)
            left = round(left - take, 2)
        if left > 0.004 and svc_id is not None:
            # Кредит больше начислений своей услуги — гасим остальные (FIFO).
            for ch in charges:
                if left <= 0.004:
                    break
                take = min(left, ch.remaining)
                ch.remaining = round(ch.remaining - take, 2)
                left = round(left - take, 2)
        credit_left = round(credit_left + left, 2)
    return [c for c in charges if c.remaining > 0.004], credit_left


def compute(
    charges: Iterable[Charge],
    payments: Iterable[Payment],
    advance_credit: float = 0.0,
) -> AllocationResult:
    """FIFO-распределение платежей по начислениям.

    События обрабатываются хронологически; начисления одного дня — раньше платежей.
    Аванс (платёж до появления начисления) переносится на будущие начисления и
    распределяется на них, когда они появляются.
    """
    events: list[tuple[date, int, object]] = []
    for ch in charges:
        events.append((ch.date, 0, ch))
    for pay in payments:
        events.append((pay.date, 1, pay))
    events.sort(key=lambda e: (e[0], e[1]))

    result = AllocationResult()
    outstanding: list[Charge] = []  # неразрешённые начисления, хронологически
    advance: list[Payment] = []  # платежи с остатком (аванс), хронологически

    for _d, kind, obj in events:
        if kind == 0:
            charge = obj  # type: ignore[assignment]
            amount = charge.remaining
            while amount > 0.004 and advance:
                pay = advance[0]
                take = round(min(amount, pay.remaining), 2)
                if take > 0:
                    result.allocations.append(Allocation(charge, pay, take))
                    amount = round(amount - take, 2)
                    pay.remaining = round(pay.remaining - take, 2)
                if pay.remaining <= 0.004:
                    advance.pop(0)
            charge.remaining = amount
            if amount > 0.004:
                outstanding.append(charge)
        else:
            pay = obj  # type: ignore[assignment]
            amount = pay.remaining
            while amount > 0.004 and outstanding:
                charge = outstanding[0]
                take = round(min(amount, charge.remaining), 2)
                if take > 0:
                    result.allocations.append(Allocation(charge, pay, take))
                    amount = round(amount - take, 2)
                    charge.remaining = round(charge.remaining - take, 2)
                if charge.remaining <= 0.004:
                    outstanding.pop(0)
            pay.remaining = amount
            if amount > 0.004:
                advance.append(pay)

    result.unpaid = [c for c in outstanding if c.remaining > 0.004]
    result.advance = round(sum(p.remaining for p in advance) + advance_credit, 2)
    return result


def debt_snapshot(
    db: Session,
    account_id: int,
    charge_before: date | None = None,
    payment_before: date | None = None,
) -> AllocationResult:
    """Срез долга: начисления до `charge_before`, платежи до `payment_before`."""
    charges, credit_left = load_charges_with_credit(db, account_id, before=charge_before)
    payments = load_payments(db, account_id, before=payment_before)
    return compute(charges, payments, advance_credit=credit_left)


def rebuild_allocations(db: Session, account_ids: list[int]) -> dict:
    """Пересоздаёт распределения для счетов из первичных регистров."""
    if not account_ids:
        return {"accounts": 0, "allocations": 0}
    db.execute(
        text("DELETE FROM payment_allocations WHERE account_id = ANY(:ids)"),
        {"ids": account_ids},
    )
    total = 0
    for account_id in account_ids:
        charges, credit_left = load_charges_with_credit(db, account_id)
        result = compute(charges, load_payments(db, account_id), advance_credit=credit_left)
        rows = [
            {
                "account_id": account_id,
                "charge_id": a.charge.id,
                "transaction_id": a.payment.transaction_id,
                "amount": a.amount,
            }
            for a in result.allocations
            if a.amount > 0.004
        ]
        if rows:
            db.execute(
                text(
                    "INSERT INTO payment_allocations "
                    "(account_id, charge_id, transaction_id, amount) "
                    "VALUES (:account_id, :charge_id, :transaction_id, :amount)"
                ),
                rows,
            )
        total += len(rows)
    return {"accounts": len(account_ids), "allocations": total}


def apply_register(db: Session, account_ids: list[int]) -> dict:
    """Пересобирает строки списания accounts_register из распределений.

    Одна строка expense на каждое распределение: услуга и accrual_id — от начисления,
    transaction_id и дата — от платежа. Итог по счёту не меняется (проверяется
    вызывающим кодом), меняется только разбивка по услугам/начислениям.
    """
    inserted = 0
    for account_id in account_ids:
        db.execute(
            text("DELETE FROM accounts_register WHERE account_id = :a AND expense > 0"),
            {"a": account_id},
        )
        rows = db.execute(
            text(
                """
                SELECT pa.charge_id, ar.services_type_id, ar.accrual_id,
                       pa.transaction_id,
                       COALESCE(t.transaction_date::date, cr.operation_date::date) AS d,
                       pa.amount
                FROM payment_allocations pa
                JOIN accounts_register ar ON ar.id = pa.charge_id
                LEFT JOIN transactions t ON t.id = pa.transaction_id
                LEFT JOIN cash_register cr ON cr.transaction_id = pa.transaction_id
                     AND cr.account_id = pa.account_id
                WHERE pa.account_id = :a
                ORDER BY d, pa.id
                """
            ),
            {"a": account_id},
        ).fetchall()
        if rows:
            db.execute(
                text(
                    # accrual_id НЕ заполняем: строка списания — про платёж, а связь
                    # с начислением хранится в payment_allocations (charge_id). Иначе
                    # сериализатор показывает «Документ» начисления вместо прихода.
                    "INSERT INTO accounts_register "
                    "(operation_date, account_id, transaction_id, "
                    " services_type_id, income, expense, balance_after) "
                    "VALUES (:d, :a, :tx, :svc, 0, :amount, 0)"
                ),
                [
                    {
                        "d": r[4],
                        "a": account_id,
                        "tx": r[3],
                        "svc": r[1],
                        "amount": float(r[5]),
                    }
                    for r in rows
                ],
            )
            inserted += len(rows)
        recalculate_account_balance(db, account_id)
    return {"accounts": len(account_ids), "expense_rows": inserted}
