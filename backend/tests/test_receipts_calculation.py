# backend/tests/test_receipts_calculation.py
"""Расчёт долга/переплаты в квитанции: срез баланса на КОНЕЦ ПЕРИОДА квитанции.

История:
  - раньше «долг» брался как состояние регистра НА НАЧАЛО месяца, поэтому платежи
    этого же месяца не уменьшали «К оплате» — квитанция задваивала уплаченное;
  - затем «К оплате» считали по балансу на «сейчас» (без фильтра по дате) — в
    квитанцию за август попадали сентябрьские приходы/начисления;
  - текущая модель: «К оплате» = баланс счёта на ПОСЛЕДНИЙ день периода квитанции
    по дате первичного документа (приходы и начисления самого месяца учтены,
    последующих — нет; внесённое задним числом считается по документной дате).

Сохраняется формула «К оплате = Сумма + Долг − Переплата»:
  - «Долг»      = задолженность за прошлые периоды (без начислений этого месяца);
  - «Переплата» = уже внесённое в счёт месяца сверх прошлого долга (или аванс).
"""

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import text

from app import create_accounts_register_entries_for_accruals
from models import (
    Account,
    AccrualDocument,
    AccrualsRegister,
    ServiceType,
    Tariff,
    TariffType,
    Transaction,
    TransactionTypeEnum,
)
from routers.receipts import generate_receipt_document
from writeoffs import calculate_write_offs


def _svc_with_tariff(db, name: str):
    """Тестовый вид услуги (префикс `__test_` — автоочистка) со своим тарифом."""
    tt = db.query(TariffType).filter(TariffType.name == "Фиксированный").first()
    svc = ServiceType(services_type=name, priority=0, tariff_type_id=tt.id)
    db.add(svc)
    db.flush()
    tariff = Tariff(services_type_id=svc.id, price=Decimal("1"), valid_from=date(2000, 1, 1))
    db.add(tariff)
    db.flush()
    return svc, tariff


def _accrual(db, account_id: int, svc_id: int, tariff_id: int, amount, year: int, month: int):
    """Начисление реальным путём: документ → accruals_register → accounts_register."""
    doc = AccrualDocument(
        accrual_date=date(year, month, 1), title="test accruals"
    )
    db.add(doc)
    db.flush()
    ar = AccrualsRegister(
        accrual_document_id=doc.id,
        accrual_date=doc.accrual_date,
        account_id=account_id,
        tariff_id=tariff_id,
        services_type_id=svc_id,
        consumption=0,
        amount=amount,
    )
    db.add(ar)
    db.flush()
    create_accounts_register_entries_for_accruals(db, [ar])
    db.commit()


def _payment(db, account_id: int, cash_point_id: int, amount, day: int = 10) -> None:
    tx = Transaction(
        account_id=account_id,
        cash_point_id=cash_point_id,
        transaction_type=TransactionTypeEnum.in_cash,
        amount=amount,
        transaction_date=datetime(2026, 9, day, 10, 0),
    )
    db.add(tx)
    db.commit()


def _drop_receipts(db, account_id: int) -> None:
    """Убирает квитанции теста (иначе автоочистка счёта упрётся в FK RESTRICT)."""
    db.execute(text("DELETE FROM receipt_documents WHERE account_id = :a"), {"a": account_id})
    db.commit()


def test_receipt_payable_accounts_for_payment_in_the_same_month(db, account_factory):
    rec = account_factory("rcptpay")
    svc, tariff = _svc_with_tariff(db, "__test_Квитанция1")
    try:
        _accrual(db, rec["account_id"], svc.id, tariff.id, Decimal("10000"), 2026, 9)
        _payment(db, rec["account_id"], rec["cash_point_id"], Decimal("4000"))
        calculate_write_offs(db, [rec["account_id"]])
        db.commit()

        acc = db.get(Account, rec["account_id"])
        receipt = generate_receipt_document(db, acc, 2026, 9)
        db.commit()

        assert receipt is not None
        assert float(receipt.total_amount) == 10000.0
        # К оплате — долг на конец сентября (10000 − 4000); платёж месяца учтён.
        assert float(receipt.payable_amount) == 6000.0
        assert float(receipt.debt) == 0.0
        # Внесённое в счёт месяца — «остаток на л/с» (переплата), отдельно от услуг.
        assert float(receipt.overpayment) == 4000.0

        # Долг по услугам — в строках квитанции (сейчас 0): сумма строк = начислено.
        rows_sum = db.execute(
            text("SELECT COALESCE(SUM(payable),0) FROM receipt_items WHERE receipt_id = :r"),
            {"r": receipt.id},
        ).scalar()
        assert float(rows_sum) == 10000.0

        rows_debt = db.execute(
            text("SELECT COALESCE(SUM(debt),0) FROM receipt_items WHERE receipt_id = :r"),
            {"r": receipt.id},
        ).scalar()
        assert float(rows_debt) == 0.0
    finally:
        _drop_receipts(db, rec["account_id"])


def test_receipt_payable_without_payments_is_charges_plus_prior_debt(db, account_factory):
    """Без приходов поведение прежнее: «К оплате» = долг прошлых месяцев + начисления."""
    rec = account_factory("rcptdebt")
    svc, tariff = _svc_with_tariff(db, "__test_Квитанция2")
    try:
        _accrual(db, rec["account_id"], svc.id, tariff.id, Decimal("10000"), 2026, 8)
        _accrual(db, rec["account_id"], svc.id, tariff.id, Decimal("5000"), 2026, 9)

        acc = db.get(Account, rec["account_id"])
        receipt = generate_receipt_document(db, acc, 2026, 9)
        db.commit()

        assert receipt is not None
        assert float(receipt.total_amount) == 5000.0
        assert float(receipt.debt) == 10000.0  # долг за август
        assert float(receipt.overpayment) == 0.0
        assert float(receipt.payable_amount) == 15000.0
    finally:
        _drop_receipts(db, rec["account_id"])


def test_receipt_payable_ignores_movements_after_the_period(db, account_factory):
    """Квитанция за период не учитывает приходы/начисления ПОСЛЕ его конца.

    Регрессия: «К оплате» брался по балансу на «сейчас» (без фильтра по дате),
    поэтому сентябрьский приход уменьшал долг в августовской квитанции, а
    сентябрьское начисление — увеличивало.
    """
    rec = account_factory("rcptlate")
    svc, tariff = _svc_with_tariff(db, "__test_Квитанция3")
    try:
        # Август — период квитанции: начислено 10 000.
        _accrual(db, rec["account_id"], svc.id, tariff.id, Decimal("10000"), 2026, 8)
        # Сентябрь (позже периода): приход 4 000 и начисление 5 000.
        _payment(db, rec["account_id"], rec["cash_point_id"], Decimal("4000"), day=10)
        _accrual(db, rec["account_id"], svc.id, tariff.id, Decimal("5000"), 2026, 9)
        calculate_write_offs(db, [rec["account_id"]])
        db.commit()

        acc = db.get(Account, rec["account_id"])
        receipt = generate_receipt_document(db, acc, 2026, 8)
        db.commit()

        assert receipt is not None
        assert float(receipt.total_amount) == 10000.0
        # Ни сентябрьский приход, ни сентябрьское начисление в август не попали.
        assert float(receipt.payable_amount) == 10000.0
        assert float(receipt.debt) == 0.0
        assert float(receipt.overpayment) == 0.0
    finally:
        _drop_receipts(db, rec["account_id"])

def test_receipt_debt_is_split_by_service_fifo(db, account_factory):
    """Долг прошлых периодов раскладывается по услугам (FIFO), а не уходит в «Фонд».

    Август: 1000 (услуга А) + 2000 (услуга Б). В сентябре платёж 500 — он гасит
    самую старую строку (услугу А), остаток — долг по услугам. В квитанции за
    сентябрь «Долг» стоит в строках услуг, переплаты нет.
    """
    rec = account_factory("rcptsvc")
    svc_a, tariff_a = _svc_with_tariff(db, "__test_Квитанция4")
    svc_b, tariff_b = _svc_with_tariff(db, "__test_Квитанция5")
    try:
        _accrual(db, rec["account_id"], svc_a.id, tariff_a.id, Decimal("1000"), 2026, 8)
        _accrual(db, rec["account_id"], svc_b.id, tariff_b.id, Decimal("2000"), 2026, 8)
        _payment(db, rec["account_id"], rec["cash_point_id"], Decimal("500"))
        calculate_write_offs(db, [rec["account_id"]])
        db.commit()

        _accrual(db, rec["account_id"], svc_a.id, tariff_a.id, Decimal("100"), 2026, 9)
        _accrual(db, rec["account_id"], svc_b.id, tariff_b.id, Decimal("200"), 2026, 9)

        acc = db.get(Account, rec["account_id"])
        receipt = generate_receipt_document(db, acc, 2026, 9)
        db.commit()

        assert receipt is not None
        assert float(receipt.total_amount) == 300.0
        assert float(receipt.debt) == 2500.0
        assert float(receipt.overpayment) == 0.0
        assert float(receipt.payable_amount) == 2800.0

        detail = {
            row[0]: (float(row[1]), float(row[2]))
            for row in db.execute(
                text("SELECT services_type_id, debt, payable FROM receipt_items "
                     "WHERE receipt_id = :r"),
                {"r": receipt.id},
            ).fetchall()
        }
        # Платёж 500 погасил часть августа по услуге А.
        assert detail[svc_a.id] == (500.0, 600.0)
        assert detail[svc_b.id] == (2000.0, 2200.0)
    finally:
        _drop_receipts(db, rec["account_id"])
