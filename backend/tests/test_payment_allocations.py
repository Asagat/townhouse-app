"""Распределение платежей по начислениям (FIFO) и производный регистр."""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text

from allocations import Charge, Payment, compute, debt_snapshot
from app import create_accounts_register_entries_for_accruals
from models import (
    AccrualDocument,
    AccrualsRegister,
    ServiceType,
    Tariff,
    TariffType,
    Transaction,
    TransactionTypeEnum,
)
from writeoffs import calculate_write_offs, check_register_integrity


def _charge(id_: int, d: date, svc: int, amount: float) -> Charge:
    return Charge(id=id_, date=d, service_id=svc, accrual_id=None, amount=amount)


def _pay(tx: int, d: date, amount: float) -> Payment:
    return Payment(transaction_id=tx, date=d, amount=amount)


def test_fifo_closes_the_oldest_charge_first():
    res = compute(
        [_charge(1, date(2026, 1, 1), 10, 100.0), _charge(2, date(2026, 2, 1), 20, 200.0)],
        [_pay(100, date(2026, 2, 10), 150.0)],
    )
    assert [(a.charge.id, round(a.amount, 2)) for a in res.allocations] == [(1, 100.0), (2, 50.0)]
    assert res.debt_by_service() == {20: 150.0}
    assert res.advance == 0.0


def test_prepayment_offsets_a_later_charge():
    res = compute(
        [_charge(1, date(2026, 2, 1), 10, 80.0)],
        [_pay(100, date(2026, 1, 15), 100.0)],
    )
    assert round(res.allocations[0].amount, 2) == 80.0
    assert res.advance == 20.0
    assert res.debt_by_service() == {}


def test_partial_payments_split_across_one_charge():
    res = compute(
        [_charge(1, date(2026, 1, 1), 10, 100.0)],
        [_pay(100, date(2026, 1, 10), 30.0), _pay(101, date(2026, 1, 20), 40.0)],
    )
    assert [round(a.amount, 2) for a in res.allocations] == [30.0, 40.0]
    assert res.debt_by_service() == {10: 30.0}


def _svc(db, name: str):
    tt = db.query(TariffType).filter(TariffType.name == "Фиксированный").first()
    svc = ServiceType(services_type=name, priority=0, tariff_type_id=tt.id)
    db.add(svc)
    db.flush()
    tariff = Tariff(services_type_id=svc.id, price=Decimal("1"), valid_from=date(2000, 1, 1))
    db.add(tariff)
    db.flush()
    return svc, tariff


def _accrual(db, account_id: int, svc_id: int, tariff_id: int, amount, year: int, month: int):
    doc = AccrualDocument(accrual_date=date(year, month, 1), title="test")
    db.add(doc)
    db.flush()
    row = AccrualsRegister(
        accrual_document_id=doc.id,
        accrual_date=doc.accrual_date,
        account_id=account_id,
        tariff_id=tariff_id,
        services_type_id=svc_id,
        consumption=0,
        amount=amount,
    )
    db.add(row)
    db.flush()
    create_accounts_register_entries_for_accruals(db, [row])
    db.commit()


def _payment(db, account_id: int, cash_point_id: int, amount, day: int = 10):
    tx = Transaction(
        account_id=account_id,
        cash_point_id=cash_point_id,
        transaction_type=TransactionTypeEnum.in_cash,
        amount=amount,
        transaction_date=datetime(2026, 9, day, 10, 0),
    )
    db.add(tx)
    db.commit()
    return tx.id


def test_register_is_built_from_allocations(db, account_factory):
    rec = account_factory("alloc0")
    svc_a, tariff_a = _svc(db, "__test_AllocA")
    svc_b, tariff_b = _svc(db, "__test_AllocB")
    _accrual(db, rec["account_id"], svc_a.id, tariff_a.id, Decimal("1000"), 2026, 8)
    _accrual(db, rec["account_id"], svc_b.id, tariff_b.id, Decimal("2000"), 2026, 8)
    _payment(db, rec["account_id"], rec["cash_point_id"], Decimal("500"))

    result = calculate_write_offs(db, [rec["account_id"]])
    db.commit()

    # Платёж 500 закрыл часть самого старого начисления (услуга А).
    rows = db.execute(
        text(
            "SELECT ar.services_type_id, SUM(pa.amount) FROM payment_allocations pa "
            "JOIN accounts_register ar ON ar.id = pa.charge_id "
            "WHERE pa.account_id = :a GROUP BY ar.services_type_id"
        ),
        {"a": rec["account_id"]},
    ).fetchall()
    assert {r[0]: float(r[1]) for r in rows} == {svc_a.id: 500.0}

    # Долг по услугам — из открытых позиций, а не «в Фонде».
    snap = debt_snapshot(db, rec["account_id"])
    assert snap.debt_by_service() == {svc_a.id: 500.0, svc_b.id: 2000.0}
    assert snap.advance == 0.0

    # Регистр согласован с распределениями.
    integrity = check_register_integrity(db, rec["account_id"])
    assert integrity["consistent"] is True
    assert integrity["allocated"] == 500.0

    assert result["processed"][0]["written_off"] == 500.0


def test_overpayment_is_not_written_off(db, account_factory):
    rec = account_factory("alloc1")
    svc, tariff = _svc(db, "__test_AllocC")
    _accrual(db, rec["account_id"], svc.id, tariff.id, Decimal("1000"), 2026, 8)
    _payment(db, rec["account_id"], rec["cash_point_id"], Decimal("1400"))

    calculate_write_offs(db, [rec["account_id"]])
    db.commit()

    expense = db.execute(
        text("SELECT COALESCE(SUM(expense),0) FROM accounts_register WHERE account_id = :a"),
        {"a": rec["account_id"]},
    ).scalar()
    assert float(expense) == 1000.0

    snap = debt_snapshot(db, rec["account_id"])
    assert snap.debt_by_service() == {}
    assert snap.advance == 400.0
    assert check_register_integrity(db, rec["account_id"])["consistent"] is True


def test_rebuild_is_idempotent(db, account_factory):
    rec = account_factory("alloc2")
    svc, tariff = _svc(db, "__test_AllocD")
    _accrual(db, rec["account_id"], svc.id, tariff.id, Decimal("900"), 2026, 8)
    _payment(db, rec["account_id"], rec["cash_point_id"], Decimal("400"))

    calculate_write_offs(db, [rec["account_id"]])
    db.commit()
    first = db.execute(
        text("SELECT COUNT(*) FROM payment_allocations WHERE account_id = :a"),
        {"a": rec["account_id"]},
    ).scalar()
    expense = db.execute(
        text("SELECT COALESCE(SUM(expense),0) FROM accounts_register WHERE account_id = :a"),
        {"a": rec["account_id"]},
    ).scalar()

    calculate_write_offs(db, [rec["account_id"]])
    db.commit()
    second = db.execute(
        text("SELECT COUNT(*) FROM payment_allocations WHERE account_id = :a"),
        {"a": rec["account_id"]},
    ).scalar()
    expense2 = db.execute(
        text("SELECT COALESCE(SUM(expense),0) FROM accounts_register WHERE account_id = :a"),
        {"a": rec["account_id"]},
    ).scalar()

    assert first == second
    assert float(expense) == float(expense2) == 400.0

def test_negative_correction_reduces_debt(db, account_factory):
    """Отрицательное начисление (корректировка) уменьшает долг по своей услуге."""
    rec = account_factory("alloc3")
    svc, tariff = _svc(db, "__test_AllocE")
    _accrual(db, rec["account_id"], svc.id, tariff.id, Decimal("500"), 2026, 8)
    # Корректировка −100 в следующем месяце.
    doc = AccrualDocument(accrual_date=date(2026, 9, 1), title="correction")
    db.add(doc)
    db.flush()
    row = AccrualsRegister(
        accrual_document_id=doc.id,
        accrual_date=doc.accrual_date,
        account_id=rec["account_id"],
        tariff_id=tariff.id,
        services_type_id=svc.id,
        consumption=0,
        amount=Decimal("-100"),
    )
    db.add(row)
    db.flush()
    create_accounts_register_entries_for_accruals(db, [row])
    db.commit()
    _payment(db, rec["account_id"], rec["cash_point_id"], Decimal("200"))

    calculate_write_offs(db, [rec["account_id"]])
    db.commit()

    snap = debt_snapshot(db, rec["account_id"])
    assert snap.debt_by_service() == {svc.id: 200.0}
    assert check_register_integrity(db, rec["account_id"])["consistent"] is True
