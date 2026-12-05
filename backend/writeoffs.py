"""Взаиморасчёты: FIFO-распределение платежей по начислениям.

Правило (единое для регистра, квитанций, ЛК и отчётов): платёж закрывает самые
старые начисления (открытые позиции). Хранится в `payment_allocations`; из него
строятся строки `accounts_register.expense`, поэтому разбивка по услугам в регистре
и в квитанции совпадает.

Пересчёт идемпотентен: распределения и производные строки списания удаляются и
строятся заново из первичных регистров (`accruals_register`, `cash_register`).
"""

from datetime import date

from sqlalchemy import text
from sqlalchemy.orm import Session

from allocations import (
    apply_register,
    compute,
    load_charges,
    load_payments,
    rebuild_allocations,
)
from models import (
    WriteoffDocument,
    WriteoffItem,
    recalculate_account_balance,
)
from services import build_writeoff_document_title


def _active_account_ids(db: Session) -> list[int]:
    rows = db.execute(text("SELECT id FROM accounts WHERE is_active = true")).fetchall()
    return [r[0] for r in rows]


def _cancel_active_documents_for_accounts(db: Session, account_ids: list[int]) -> None:
    """Помечает активные документы списания как отменённые (пересчёт их переопределяет).

    Распределения теперь отдельная таблица, поэтому строки регистра документом не
    владеют; отменяем только статус документа.
    """
    if not account_ids:
        return
    db.execute(
        text(
            """
            UPDATE writeoff_documents SET status = 'cancelled'
            WHERE status = 'new' AND id IN (
                SELECT DISTINCT wi.document_id FROM writeoff_items wi
                WHERE wi.account_id = ANY(:accs)
            )
            """
        ),
        {"accs": account_ids},
    )


def _account_summary(db: Session, account_id: int) -> dict:
    """Сводка по счёту: начислено, поступило, распределено, аванс."""
    charges = load_charges(db, account_id)
    payments = load_payments(db, account_id)
    result = compute(charges, payments)
    by_service: dict[int, float] = {}
    for a in result.allocations:
        svc = a.charge.service_id
        if svc is None:
            continue
        by_service[svc] = round(by_service.get(svc, 0.0) + a.amount, 2)
    return {
        "account_id": account_id,
        "accrued": round(sum(c.amount for c in charges), 2),
        "available": round(sum(p.amount for p in payments), 2),
        "written_off": result.allocated_total,
        "advance": result.advance,
        "allocations": [
            {"services_type_id": svc, "allocated": amount}
            for svc, amount in sorted(by_service.items())
        ],
    }


def calculate_write_offs(db: Session, account_ids: list[int] | None = None) -> dict:
    """Пересобирает распределения и производные строки списания для счетов."""
    if account_ids is None:
        account_ids = _active_account_ids(db)
    elif isinstance(account_ids, int):
        account_ids = [account_ids]

    rebuild_allocations(db, account_ids)
    apply_register(db, account_ids)
    return {
        "processed": [_account_summary(db, account_id) for account_id in account_ids]
    }


def auto_recalculate_writeoffs(
    db: Session, account_ids: list[int] | None, user_id: int | None = None
) -> None:
    """Автопересчёт после операции, повлиявшей на начисления/деньги.

    Документ в журнал не создаётся; пересобираются распределения и строки регистра.
    При ошибке — откат, исключение не пробрасывается.
    """
    if not account_ids:
        return
    try:
        _cancel_active_documents_for_accounts(db, account_ids)
        calculate_write_offs(db, account_ids)
        db.commit()
    except Exception:
        db.rollback()


def create_writeoff_document(
    db: Session,
    account_ids: list[int] | None = None,
    user_id: int | None = None,
) -> dict:
    """Фиксирует документ «Списание задолженностей» как снимок распределения.

    Сам пересчёт выполняется правилом FIFO (`calculate_write_offs`); документ хранит
    по-сервисные суммы распределения для журнала/аудита. Строки регистра владельцем
    документа больше не являются: их источник — `payment_allocations`.
    """
    if account_ids is None:
        account_ids = _active_account_ids(db)
    elif isinstance(account_ids, int):
        account_ids = [account_ids]

    _cancel_active_documents_for_accounts(db, account_ids)
    processed = calculate_write_offs(db, account_ids)["processed"]

    document = WriteoffDocument(
        writeoff_date=date.today(),
        status="new",
        created_by=user_id,
    )
    db.add(document)
    db.flush()
    document.title = build_writeoff_document_title(document.id, document.writeoff_date)
    db.add(document)

    items: list[WriteoffItem] = []
    for summary in processed:
        account_id = summary["account_id"]
        last_balance = db.execute(
            text(
                "SELECT balance_after FROM accounts_register WHERE account_id = :a "
                "ORDER BY operation_date DESC, id DESC LIMIT 1"
            ),
            {"a": account_id},
        ).scalar()
        for allocation in summary["allocations"]:
            item = WriteoffItem(
                document_id=document.id,
                account_id=account_id,
                services_type_id=allocation["services_type_id"],
                allocated=allocation["allocated"],
                balance_after=last_balance,
            )
            db.add(item)
            items.append(item)

    return {"document": document, "processed": processed, "items": items}


def cancel_writeoff_document(db: Session, document_id: int) -> WriteoffDocument | None:
    """Отменяет документ-снимок. Распределения (взаиморасчёты) не затрагиваются."""
    document = db.get(WriteoffDocument, document_id)
    if not document:
        return None
    document.status = "cancelled"
    return document


def rebuild_accounts_register(db: Session, account_ids: list[int] | None = None) -> dict:
    """Полностью пересоздаёт accounts_register из первичных регистров.

    Начисления восстанавливаются из `accruals_register`, списания — из
    `payment_allocations` (FIFO). `payment_allocations` при удалении строк
    начислений очищаются каскадом и строятся заново.
    """
    if account_ids is None:
        account_ids = _active_account_ids(db)
    elif isinstance(account_ids, int):
        account_ids = [account_ids]

    rebuilt: list[dict] = []
    for account_id in account_ids:
        db.execute(
            text("DELETE FROM accounts_register WHERE account_id = :a"),
            {"a": account_id},
        )
        db.execute(
            text(
                """
                INSERT INTO accounts_register
                    (operation_date, account_id, accrual_id, services_type_id,
                     income, expense, balance_after)
                SELECT accrual_date, account_id, id, services_type_id, amount, 0, 0
                FROM accruals_register
                WHERE account_id = :a
                """
            ),
            {"a": account_id},
        )
        result = calculate_write_offs(db, [account_id])
        rebuilt.append({"account_id": account_id, **result["processed"][0]})

    return {"processed": rebuilt}


def check_register_integrity(db: Session, account_id: int) -> dict:
    """Сверяет производный срез с первичкой и распределениями.

    Проверяется:
      * начислено в срезе == начислено в accruals_register;
      * строка списания соответствует распределению (сумма и разбивка по услугам);
      * ни одно начисление не «переплачено» (распределений не больше суммы);
      * balance_after == начислено − списано; списано не больше доступных денег.
    """

    def _one(sql: str) -> float:
        return float(db.execute(text(sql), {"a": account_id}).scalar() or 0.0)

    accrued_register = _one(
        "SELECT COALESCE(SUM(amount), 0) FROM accruals_register WHERE account_id = :a"
    )
    accrued_settlement = _one(
        "SELECT COALESCE(SUM(income), 0) FROM accounts_register "
        "WHERE account_id = :a AND accrual_id IS NOT NULL"
    )
    written_off = _one(
        "SELECT COALESCE(SUM(expense), 0) FROM accounts_register WHERE account_id = :a"
    )
    available = _one(
        "SELECT COALESCE(SUM(income - expense), 0) FROM cash_register WHERE account_id = :a"
    )
    allocated = _one(
        "SELECT COALESCE(SUM(amount), 0) FROM payment_allocations WHERE account_id = :a"
    )
    balance = _one(
        "SELECT COALESCE(balance_after, 0) FROM accounts_register WHERE account_id = :a "
        "ORDER BY operation_date DESC, id DESC LIMIT 1"
    )
    overpaid_charges = int(
        db.execute(
            text(
                """
                SELECT COUNT(*) FROM (
                    SELECT ar.id, ar.income - COALESCE(SUM(pa.amount), 0) AS rest
                    FROM accounts_register ar
                    LEFT JOIN payment_allocations pa ON pa.charge_id = ar.id
                    WHERE ar.account_id = :a AND ar.income > 0
                    GROUP BY ar.id, ar.income
                ) x WHERE rest < -0.005
                """
            ),
            {"a": account_id},
        ).scalar()
        or 0
    )

    expense_by_service = {
        r[0]: round(float(r[1] or 0), 2)
        for r in db.execute(
            text(
                "SELECT services_type_id, SUM(expense) FROM accounts_register "
                "WHERE account_id = :a AND expense > 0 GROUP BY services_type_id"
            ),
            {"a": account_id},
        ).fetchall()
    }
    alloc_by_service = {
        r[0]: round(float(r[1] or 0), 2)
        for r in db.execute(
            text(
                "SELECT ar.services_type_id, SUM(pa.amount) "
                "FROM payment_allocations pa "
                "JOIN accounts_register ar ON ar.id = pa.charge_id "
                "WHERE pa.account_id = :a GROUP BY ar.services_type_id"
            ),
            {"a": account_id},
        ).fetchall()
    }
    service_keys = set(expense_by_service) | set(alloc_by_service)
    service_mismatch = any(
        abs(expense_by_service.get(k, 0.0) - alloc_by_service.get(k, 0.0)) > 0.005
        for k in service_keys
    )

    accrued_match = abs(accrued_settlement - accrued_register) < 0.005
    balance_match = abs(balance - (accrued_settlement - written_off)) < 0.005
    no_over_writeoff = written_off <= available + 0.005
    allocation_match = abs(allocated - written_off) < 0.005

    return {
        "account_id": account_id,
        "accrued_register": round(accrued_register, 2),
        "accrued_settlement": round(accrued_settlement, 2),
        "written_off": round(written_off, 2),
        "allocated": round(allocated, 2),
        "available": round(available, 2),
        "balance": round(balance, 2),
        "overpaid_charges": overpaid_charges,
        "service_mismatch": service_mismatch,
        "consistent": bool(
            accrued_match
            and balance_match
            and no_over_writeoff
            and allocation_match
            and overpaid_charges == 0
            and not service_mismatch
        ),
    }
