"""客户累计消费：已付收费单净额。全站只使用这一套计算。

主人名下业务收费单里，已经成功入账的收款净额。
- 不含钱包充值单：明细 ref_type 为 wallet_recharge，以及挂过充值流水的历史收费单。
- 已取消、已整单退款的收费单不计入。
- 未付款且没有任何成功收款的，计 0。部分收款只计已经成功入账的金额，不按收费单总额。
- 部分退款按净额：成功收款减去已撤销的收款。整单退款为 0。
- 现金、微信、支付宝、收钱吧、美团、第三方、钱包、套餐、押金、优惠券，
  只要记在业务收费单的成功收款上，都计入。钱包余额、未核销套餐、未抵扣押金不计入。
- 不读取客户备注里的老系统累计消费。
两店默认合计。东环店与横岗店都有金额时才给出分店。收款流水上的门店优先，否则用收费单门店。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import Customer, Invoice, InvoiceItem, Payment, WalletTransaction

LABEL = "累计消费"
HINT = "已付收费单净额，不含充值，退款按净额"
OWNER_NOTE = "按主人统计，含名下全部宠物"
WALLET_CONSUME_LABEL = "钱包累计扣款"
STORES = ("东环店", "横岗店")
_CHUNK = 400
_EXCLUDED_STATUS = {"cancelled", "refunded"}


def canonical_store(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    mapped = {
        "东环店": "东环店",
        "横岗店": "横岗店",
        "大风动物医院（东环店）": "东环店",
        "大风动物医院（横岗店）": "横岗店",
        "大风动物医院(东环店)": "东环店",
        "大风动物医院(横岗店)": "横岗店",
        "龙华店": "东环店",
    }
    if text in mapped:
        return mapped[text]
    if "横岗" in text:
        return "横岗店"
    if "东环" in text or "龙华" in text:
        return "东环店"
    return ""


def empty_spend() -> dict:
    return {
        "total": 0.0,
        "by_store": {},
        "split": [],
        "label": LABEL,
        "hint": HINT,
        "owner_note": OWNER_NOTE,
    }


def split_rows(by_store: dict) -> list[dict]:
    rows = []
    for name in STORES:
        amount = round(float(by_store.get(name) or 0), 2)
        if amount > 0:
            rows.append({"store": name, "amount": amount})
    if len(rows) < 2:
        return []
    return rows


def invoice_contribution(invoice: Invoice, payments: list, *, is_recharge: bool) -> tuple[float, dict]:
    """一张收费单计入累计消费的净额，以及能归到两家门店的金额。"""
    if is_recharge:
        return 0.0, {}
    status = (invoice.payment_status or "").strip()
    if status in _EXCLUDED_STATUS:
        return 0.0, {}
    if payments:
        total = 0.0
        buckets: dict[str, float] = {}
        for pay in payments:
            if (pay.status or "") != "success":
                continue
            amount = round(float(pay.amount or 0), 2)
            total = round(total + amount, 2)
            store = canonical_store(getattr(pay, "store", "") or "") or canonical_store(invoice.store or "")
            if store:
                buckets[store] = round(buckets.get(store, 0.0) + amount, 2)
        if total < 0:
            total = 0.0
        buckets = {key: value for key, value in buckets.items() if value > 0}
        return total, buckets
    if status == "paid":
        amount = round(float(invoice.total_amount or 0), 2)
        if amount <= 0:
            return 0.0, {}
        store = canonical_store(invoice.store or "")
        return amount, ({store: amount} if store else {})
    return 0.0, {}


def _chunks(ids: list[int]):
    clean = [int(i) for i in ids if i]
    for offset in range(0, len(clean), _CHUNK):
        yield clean[offset:offset + _CHUNK]


def _recharge_invoice_ids(db: Session, invoice_ids: list[int]) -> set[int]:
    found: set[int] = set()
    if not invoice_ids:
        return found
    for chunk in _chunks(invoice_ids):
        for (invoice_id,) in db.query(InvoiceItem.invoice_id).filter(
            InvoiceItem.invoice_id.in_(chunk),
            InvoiceItem.ref_type == "wallet_recharge",
        ).distinct():
            if invoice_id:
                found.add(int(invoice_id))
        for (invoice_id,) in db.query(WalletTransaction.invoice_id).filter(
            WalletTransaction.invoice_id.in_(chunk),
            WalletTransaction.type == "recharge",
        ).distinct():
            if invoice_id:
                found.add(int(invoice_id))
    return found


def compute_many(db: Session, customer_ids: list[int]) -> dict[int, dict]:
    wanted = []
    seen = set()
    for raw in customer_ids:
        if not raw:
            continue
        cid = int(raw)
        if cid in seen:
            continue
        seen.add(cid)
        wanted.append(cid)
    result = {cid: empty_spend() for cid in wanted}
    if not wanted:
        return result

    invoices: list[Invoice] = []
    for chunk in _chunks(wanted):
        invoices.extend(db.query(Invoice).filter(Invoice.customer_id.in_(chunk)).all())
    if not invoices:
        return result

    by_customer: dict[int, list[Invoice]] = {}
    invoice_ids = []
    for inv in invoices:
        if not inv.customer_id:
            continue
        by_customer.setdefault(int(inv.customer_id), []).append(inv)
        invoice_ids.append(int(inv.id))

    recharge_ids = _recharge_invoice_ids(db, invoice_ids)
    payments_by_invoice: dict[int, list] = {}
    for chunk in _chunks(invoice_ids):
        for pay in db.query(Payment).filter(Payment.invoice_id.in_(chunk)).all():
            payments_by_invoice.setdefault(int(pay.invoice_id), []).append(pay)

    for cid, rows in by_customer.items():
        if cid not in result:
            continue
        total = 0.0
        buckets: dict[str, float] = {}
        for inv in rows:
            part, part_stores = invoice_contribution(
                inv,
                payments_by_invoice.get(int(inv.id), []),
                is_recharge=int(inv.id) in recharge_ids,
            )
            total = round(total + part, 2)
            for store, amount in part_stores.items():
                buckets[store] = round(buckets.get(store, 0.0) + amount, 2)
        if total < 0:
            total = 0.0
        buckets = {key: value for key, value in buckets.items() if value > 0}
        view = empty_spend()
        view["total"] = total
        view["by_store"] = buckets
        view["split"] = split_rows(buckets)
        result[cid] = view
    return result


def compute_customer_spend(db: Session, customer_id: int | None) -> dict:
    if not customer_id:
        return empty_spend()
    return compute_many(db, [int(customer_id)]).get(int(customer_id), empty_spend())


def _write_spend(customer: Customer, view: dict) -> None:
    customer.lifetime_spend = round(float(view["total"] or 0), 2)
    customer.lifetime_spend_stores = json.dumps(view["by_store"], ensure_ascii=False, sort_keys=True)


def refresh_customer_spend(db: Session, customer_id: int | None) -> dict:
    view = compute_customer_spend(db, customer_id)
    if not customer_id:
        return view
    customer = db.get(Customer, int(customer_id))
    if customer is not None:
        _write_spend(customer, view)
    return view


def refresh_customer_ids(db: Session, customer_ids) -> None:
    ids = []
    seen = set()
    for raw in customer_ids or []:
        if not raw or int(raw) in seen:
            continue
        seen.add(int(raw))
        ids.append(int(raw))
    if not ids:
        return
    views = compute_many(db, ids)
    for cid in ids:
        customer = db.get(Customer, cid)
        if customer is not None:
            _write_spend(customer, views.get(cid, empty_spend()))


def backfill_uncomputed(db: Session) -> int:
    """给尚未计算过的客户写入累计消费。新列第一次加上时为 NULL。"""
    ids = [
        int(row[0])
        for row in db.query(Customer.id).filter(Customer.lifetime_spend.is_(None)).all()
    ]
    if not ids:
        return 0
    views = compute_many(db, ids)
    for chunk in _chunks(ids):
        for customer in db.query(Customer).filter(Customer.id.in_(chunk)).all():
            _write_spend(customer, views.get(int(customer.id), empty_spend()))
    return len(ids)


def beijing_year(moment: datetime | None = None) -> int:
    current = moment or datetime.utcnow()
    return (current + timedelta(hours=8)).year


def beijing_year_bounds(year: int) -> tuple[datetime, datetime]:
    start = datetime(year, 1, 1) - timedelta(hours=8)
    end = datetime(year + 1, 1, 1) - timedelta(hours=8)
    return start, end


def _internal_ids(db: Session) -> set[int]:
    return {
        int(row[0])
        for row in db.query(Customer.id).filter(Customer.is_internal.is_(True)).all()
    }


def _load_names(db: Session, customer_ids: list[int]) -> dict[int, str]:
    names = {}
    for chunk in _chunks(customer_ids):
        for customer in db.query(Customer).filter(Customer.id.in_(chunk)).all():
            names[int(customer.id)] = (customer.name or "").strip() or "未命名"
    return names


def rank_lifetime(db: Session, store: str = "", limit: int = 30) -> list[dict]:
    store_name = canonical_store(store)
    internal = _internal_ids(db)
    rows = db.query(Customer).filter(
        Customer.lifetime_spend.isnot(None),
        Customer.lifetime_spend > 0,
        or_(Customer.is_internal.is_(False), Customer.is_internal.is_(None)),
    ).all()
    ranked = []
    for customer in rows:
        if int(customer.id) in internal:
            continue
        try:
            by_store = json.loads(customer.lifetime_spend_stores or "{}")
        except (TypeError, ValueError):
            by_store = {}
        if not isinstance(by_store, dict):
            by_store = {}
        if store_name:
            amount = round(float(by_store.get(store_name) or 0), 2)
            split = []
        else:
            amount = round(float(customer.lifetime_spend or 0), 2)
            split = split_rows(by_store)
        if amount <= 0:
            continue
        ranked.append({
            "customer_id": int(customer.id),
            "name": (customer.name or "").strip() or "未命名",
            "amount": amount,
            "split": split,
        })
    ranked.sort(key=lambda row: (-row["amount"], row["customer_id"]))
    return ranked[:limit]


def rank_year(db: Session, year: int, store: str = "", limit: int = 30) -> list[dict]:
    """按收款时间的北京日历年汇总。门店筛选只计该店的净额。"""
    store_name = canonical_store(store)
    start, end = beijing_year_bounds(year)
    internal = _internal_ids(db)
    totals: dict[int, float] = {}
    buckets: dict[int, dict[str, float]] = {}

    def add(customer_id: int, amount: float, store_raw: str) -> None:
        if not customer_id or customer_id in internal or amount == 0:
            return
        named = canonical_store(store_raw)
        if store_name and named != store_name:
            return
        totals[customer_id] = round(totals.get(customer_id, 0.0) + amount, 2)
        if named:
            box = buckets.setdefault(customer_id, {})
            box[named] = round(box.get(named, 0.0) + amount, 2)

    payment_rows = (
        db.query(Payment, Invoice)
        .join(Invoice, Invoice.id == Payment.invoice_id)
        .filter(
            Payment.status == "success",
            Payment.created_at.isnot(None),
            Payment.created_at >= start,
            Payment.created_at < end,
            Invoice.customer_id.isnot(None),
            ~Invoice.payment_status.in_(tuple(_EXCLUDED_STATUS)),
        )
        .all()
    )
    invoice_ids = list({int(inv.id) for _, inv in payment_rows})
    legacy_rows = db.query(Invoice).filter(
        Invoice.payment_status == "paid",
        Invoice.paid_at.isnot(None),
        Invoice.paid_at >= start,
        Invoice.paid_at < end,
        Invoice.customer_id.isnot(None),
        ~Invoice.id.in_(
            db.query(Payment.invoice_id).filter(Payment.invoice_id.isnot(None))
        ),
    ).all()
    invoice_ids.extend(int(inv.id) for inv in legacy_rows)
    recharge_ids = _recharge_invoice_ids(db, invoice_ids)

    for pay, inv in payment_rows:
        if int(inv.id) in recharge_ids:
            continue
        add(int(inv.customer_id), round(float(pay.amount or 0), 2), pay.store or inv.store or "")
    for inv in legacy_rows:
        if int(inv.id) in recharge_ids:
            continue
        add(int(inv.customer_id), round(float(inv.total_amount or 0), 2), inv.store or "")

    names = _load_names(db, list(totals))
    ranked = []
    for cid, amount in totals.items():
        if amount <= 0:
            continue
        by_store = {key: value for key, value in buckets.get(cid, {}).items() if value > 0}
        ranked.append({
            "customer_id": cid,
            "name": names.get(cid, "未命名"),
            "amount": round(amount, 2),
            "split": [] if store_name else split_rows(by_store),
        })
    ranked.sort(key=lambda row: (-row["amount"], row["customer_id"]))
    return ranked[:limit]


def build_rankings(db: Session, store: str = "", limit: int = 30) -> dict:
    year = beijing_year()
    store_name = canonical_store(store)
    return {
        "year": year,
        "store": store_name,
        "label": LABEL,
        "hint": HINT,
        "lifetime": rank_lifetime(db, store_name, limit),
        "ytd": rank_year(db, year, store_name, limit),
    }
