# tests/check_sum/test_registers_services_vs_writeoff_model.py
"""Регистр взаиморасчётов ↔ распределения платежей по начислениям (FIFO).

Правило учёта: платёж закрывает самые старые начисления; распределение хранится в
`payment_allocations`, а строки `accounts_register.expense` — его производное.
Тест проверяет на реальных данных:

1. разбивка `expense` по услугам в регистре совпадает с распределениями;
2. распределения воспроизводятся FIFO-моделью из первичных регистров
   (`accruals_register` + `cash_register`, с учётом отрицательных корректировок);
3. долг по услугам + аванс = баланс счёта;
4. ни одно начисление не «переплачено».

Расхождение означает, что счёт не пересчитан после изменения данных — нужен
`rebuild_accounts_register`/`auto_recalculate_writeoffs` (оба используют FIFO).
Тест только читает БД.
"""

import pytest
from sqlalchemy import text

from allocations import compute, load_charges_with_credit, load_payments


@pytest.fixture
def checker(db):
    has_acc = db.execute(text("SELECT EXISTS (SELECT 1 FROM accruals_register)")).scalar()
    has_cash = db.execute(text("SELECT EXISTS (SELECT 1 FROM cash_register)")).scalar()
    if not (has_acc and has_cash):
        pytest.skip("БД без начислений/кассы — модель распределения не применима")
    return db


def _register_by_service(db) -> dict[int, dict[int, float]]:
    """Фактический expense по (счёт, услуга)."""
    out: dict[int, dict[int, float]] = {}
    for acc, sid, v in db.execute(
        text(
            "SELECT account_id, services_type_id, COALESCE(SUM(expense), 0) "
            "FROM accounts_register WHERE expense > 0 AND services_type_id IS NOT NULL "
            "GROUP BY 1, 2"
        )
    ).fetchall():
        out.setdefault(int(acc), {})[int(sid)] = round(float(v or 0), 2)
    return out


def _allocations_by_service(db) -> dict[int, dict[int, float]]:
    """Суммы распределений по (счёт, услуга начисления)."""
    out: dict[int, dict[int, float]] = {}
    for acc, sid, v in db.execute(
        text(
            "SELECT pa.account_id, ar.services_type_id, SUM(pa.amount) "
            "FROM payment_allocations pa "
            "JOIN accounts_register ar ON ar.id = pa.charge_id "
            "GROUP BY 1, 2"
        )
    ).fetchall():
        out.setdefault(int(acc), {})[int(sid)] = round(float(v or 0), 2)
    return out


def test_register_expense_matches_allocations(db, checker):
    actual = _register_by_service(db)
    allocated = _allocations_by_service(db)
    bad = []
    for acc in sorted(set(actual) | set(allocated)):
        f, a = actual.get(acc, {}), allocated.get(acc, {})
        for sid in sorted(set(f) | set(a)):
            if abs(f.get(sid, 0.0) - a.get(sid, 0.0)) > 0.01:
                bad.append((acc, sid, a.get(sid, 0.0), f.get(sid, 0.0)))
    assert not bad, (
        f"expense по услугам расходится с payment_allocations ({len(bad)}):\n"
        + "\n".join(f"  счёт {a} услуга {s}: распределено {v:,.2f}, в регистре {f:,.2f}"
                    for a, s, v, f in bad[:30])
    )


def test_allocations_reproduce_fifo_model(db, checker):
    accounts = [int(r[0]) for r in db.execute(text("SELECT id FROM accounts ORDER BY id")).fetchall()]
    actual = _register_by_service(db)
    bad = []
    for acc in accounts:
        charges, credit_left = load_charges_with_credit(db, acc)
        result = compute(charges, load_payments(db, acc), advance_credit=credit_left)
        model: dict[int, float] = {}
        for a in result.allocations:
            if a.charge.service_id is None:
                continue
            model[a.charge.service_id] = round(
                model.get(a.charge.service_id, 0.0) + a.amount, 2
            )
        fact = actual.get(acc, {})
        for sid in sorted(set(model) | set(fact)):
            if abs(model.get(sid, 0.0) - fact.get(sid, 0.0)) > 0.01:
                bad.append((acc, sid, model.get(sid, 0.0), fact.get(sid, 0.0)))
    assert not bad, (
        f"распределение в регистре не воспроизводится FIFO-моделью ({len(bad)}):\n"
        + "\n".join(f"  счёт {a} услуга {s}: модель {m:,.2f}, факт {f:,.2f}"
                    for a, s, m, f in bad[:30])
    )


def test_debt_by_service_plus_advance_equals_balance(db, checker):
    accounts = [int(r[0]) for r in db.execute(text("SELECT id FROM accounts ORDER BY id")).fetchall()]
    bad = []
    for acc in accounts:
        charges, credit_left = load_charges_with_credit(db, acc)
        result = compute(charges, load_payments(db, acc), advance_credit=credit_left)
        debt = round(sum(result.debt_by_service().values()), 2)
        balance = round(debt - result.advance, 2)
        register = float(
            db.execute(
                text("SELECT COALESCE(SUM(income - expense), 0) FROM accounts_register "
                     "WHERE account_id = :a"),
                {"a": acc},
            ).scalar()
            or 0.0
        )
        if abs(balance - register) > 0.01:
            bad.append((acc, balance, register))
    assert not bad, f"долг+аванс ≠ баланс счёта: {bad[:10]}"


def test_no_charge_is_overpaid(db, checker):
    rows = db.execute(
        text(
            """
            SELECT ar.account_id, ar.id, ar.income - COALESCE(SUM(pa.amount), 0) AS rest
            FROM accounts_register ar
            LEFT JOIN payment_allocations pa ON pa.charge_id = ar.id
            WHERE ar.income > 0
            GROUP BY ar.account_id, ar.id, ar.income
            HAVING ar.income - COALESCE(SUM(pa.amount), 0) < -0.005
            """
        )
    ).fetchall()
    assert not rows, f"переплаченные начисления: {rows[:10]}"
