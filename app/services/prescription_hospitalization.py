"""处方里的项目「住院」。

只认名称恰好是「住院」的处方明细（药名或所绑库存品目）。
不生成住院单，不改住院状态，也不把金额从处方收入挪到住院笼费。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.models import Customer, Hospitalization, InventoryItem, Pet, Prescription, PrescriptionItem, Visit
from app.time_utils import to_beijing

ITEM_NAME = "住院"
EXCLUDED_STATUSES = frozenset({"draft", "voided"})
STATUS_LABELS = {
    "admitted": "住院中",
    "discharged": "已离院",
    "cancelled": "已取消",
}


def is_hospitalization_item_name(value: str | None) -> bool:
    """恰好是「住院」。住院部罐头、猫住院、犬住院、护理等级都不算。"""
    return _clean_name(value) == ITEM_NAME


def _clean_name(value: str | None) -> str:
    return (value or "").replace("\u3000", " ").strip()


def _parse_biz_day(raw) -> date | None:
    text = (raw or "").strip()[:10]
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _beijing_day(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip().replace("T", " ")
        parsed = None
        for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(text[:26], fmt)
                break
            except ValueError:
                continue
        value = parsed
    if not isinstance(value, datetime):
        return None
    converted = to_beijing(value)
    return converted.date() if converted else None


def event_day(prescribed_date: str, visit_date: str, created_at) -> date | None:
    """统计入桶用的日期。优先开方日期，其次病例就诊日，最后才用创建时间的北京日。"""
    for raw in (prescribed_date, visit_date):
        day = _parse_biz_day(raw)
        if day is not None:
            return day
    return _beijing_day(created_at)


def display_prescribed_date(prescribed_date: str) -> str:
    """列表上的开方日期。空着就空着，不用入院日或就诊日去填。"""
    day = _parse_biz_day(prescribed_date)
    return day.isoformat() if day else ""


def day_hundredths(quantity) -> int:
    try:
        value = Decimal(str(quantity if quantity is not None else 0))
    except Exception:
        return 0
    if value <= 0:
        return 0
    return int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def hundredths_to_days(hundredths: int) -> float:
    return float((Decimal(int(hundredths)) / Decimal(100)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


@dataclass
class PrescriptionHospitalizationLine:
    item_row_id: int
    prescription_id: int
    visit_id: int | None
    pet_id: int | None
    customer_id: int | None
    pet_name: str
    customer_name: str
    customer_phone: str
    quantity: float
    amount: float
    day_hundredths: int
    prescribed_date: str
    event_day: date | None
    visit_store: str
    pet_store: str
    formal_hosp_id: int | None

    @property
    def store_raw(self) -> str:
        return (self.visit_store or self.pet_store or "").strip()

    @property
    def overlaps_formal(self) -> bool:
        return self.formal_hosp_id is not None


@dataclass
class PrescriptionHospitalizationStat:
    day: date
    store_raw: str
    day_hundredths: int


def load_prescription_hospitalization_lines(db: Session) -> list[PrescriptionHospitalizationLine]:
    """已开具或已发药处方里的「住院」明细。草稿和作废不返回。"""
    rows = (
        db.query(
            PrescriptionItem.id,
            PrescriptionItem.drug_name,
            PrescriptionItem.quantity_num,
            PrescriptionItem.subtotal,
            Prescription.id,
            Prescription.prescribed_date,
            Prescription.status,
            Prescription.visit_id,
            Prescription.pet_id,
            Prescription.customer_id,
            Prescription.created_at,
            InventoryItem.name,
            Visit.store,
            Visit.visit_date,
            Pet.name,
            Pet.store,
            Customer.name,
            Customer.phone,
        )
        .join(Prescription, PrescriptionItem.prescription_id == Prescription.id)
        .outerjoin(InventoryItem, PrescriptionItem.item_id == InventoryItem.id)
        .outerjoin(Visit, Prescription.visit_id == Visit.id)
        .outerjoin(Pet, Prescription.pet_id == Pet.id)
        .outerjoin(Customer, Prescription.customer_id == Customer.id)
        .filter(or_(
            func.trim(PrescriptionItem.drug_name) == ITEM_NAME,
            func.trim(InventoryItem.name) == ITEM_NAME,
        ))
        .all()
    )
    visit_ids = {row[7] for row in rows if row[7]}
    formal_by_visit: dict[int, int] = {}
    if visit_ids:
        for visit_id, hosp_id, status in db.query(
            Hospitalization.visit_id, Hospitalization.id, Hospitalization.status,
        ).filter(
            Hospitalization.visit_id.in_(visit_ids),
        ).all():
            if not visit_id or (status or "").strip().lower() == "cancelled":
                continue
            current = formal_by_visit.get(visit_id)
            if current is None or hosp_id > current:
                formal_by_visit[visit_id] = hosp_id

    lines: list[PrescriptionHospitalizationLine] = []
    for (
        item_row_id, drug_name, quantity_num, subtotal,
        prescription_id, prescribed_date, status, visit_id, pet_id, customer_id, created_at,
        item_name, visit_store, visit_date, pet_name, pet_store, customer_name, customer_phone,
    ) in rows:
        if (status or "").strip().lower() in EXCLUDED_STATUSES:
            continue
        if not (
            is_hospitalization_item_name(drug_name)
            or is_hospitalization_item_name(item_name)
        ):
            continue
        prescribed = prescribed_date or ""
        lines.append(PrescriptionHospitalizationLine(
            item_row_id=int(item_row_id),
            prescription_id=int(prescription_id),
            visit_id=int(visit_id) if visit_id else None,
            pet_id=int(pet_id) if pet_id else None,
            customer_id=int(customer_id) if customer_id else None,
            pet_name=(pet_name or "").strip(),
            customer_name=(customer_name or "").strip(),
            customer_phone=(customer_phone or "").strip(),
            quantity=float(quantity_num or 0),
            amount=float(subtotal or 0),
            day_hundredths=day_hundredths(quantity_num),
            prescribed_date=display_prescribed_date(prescribed),
            event_day=event_day(prescribed, visit_date or "", created_at),
            visit_store=(visit_store or "").strip(),
            pet_store=(pet_store or "").strip(),
            formal_hosp_id=formal_by_visit.get(int(visit_id)) if visit_id else None,
        ))
    lines.sort(key=lambda line: (
        line.event_day or date.min,
        line.prescription_id,
        line.item_row_id,
    ), reverse=True)
    return lines


def countable_prescription_hospitalizations(
    lines: list[PrescriptionHospitalizationLine],
) -> list[PrescriptionHospitalizationStat]:
    """一张处方算一次。同一病例已有未取消住院单时，这次不重复计入。天数为各行数量之和。"""
    grouped: dict[int, dict] = {}
    for line in lines:
        slot = grouped.setdefault(line.prescription_id, {
            "day": line.event_day,
            "store_raw": line.store_raw,
            "day_hundredths": 0,
            "overlaps": line.overlaps_formal,
        })
        slot["day_hundredths"] += line.day_hundredths
        if line.overlaps_formal:
            slot["overlaps"] = True
        if slot["day"] is None:
            slot["day"] = line.event_day
    stats: list[PrescriptionHospitalizationStat] = []
    for slot in grouped.values():
        if slot["overlaps"] or slot["day"] is None or slot["day_hundredths"] <= 0:
            continue
        stats.append(PrescriptionHospitalizationStat(
            day=slot["day"],
            store_raw=slot["store_raw"],
            day_hundredths=slot["day_hundredths"],
        ))
    return stats


def find_existing_hospitalizations(
    db: Session, pet_id: int | None, visit_id: int | None,
) -> list[Hospitalization]:
    """开方前提示用：这只动物当前在院的住院单，以及同一病例上未取消的住院单。已取消不算。"""
    found: dict[int, Hospitalization] = {}
    if pet_id:
        for row in db.query(Hospitalization).filter(
            Hospitalization.pet_id == int(pet_id),
            Hospitalization.status == "admitted",
        ).all():
            found[row.id] = row
    if visit_id:
        for row in db.query(Hospitalization).filter(
            Hospitalization.visit_id == int(visit_id),
            Hospitalization.status != "cancelled",
        ).all():
            found[row.id] = row
    return [found[key] for key in sorted(found)]


def overlap_message(rows: list[Hospitalization]) -> str:
    if not rows:
        return ""
    bits = []
    for row in rows:
        label = STATUS_LABELS.get((row.status or "").strip().lower(), "未取消")
        bits.append(f"#{row.id}（{label}）")
    return (
        "这只动物已有住院单 "
        + "、".join(bits)
        + "。请确认不要重复开「住院」。仍可保存。"
    )


def overlap_payload(db: Session, pet_id: int | None, visit_id: int | None) -> dict:
    rows = find_existing_hospitalizations(db, pet_id or None, visit_id or None)
    message = overlap_message(rows)
    records = []
    for row in rows:
        status = (row.status or "").strip().lower()
        records.append({
            "id": row.id,
            "status": status,
            "status_label": STATUS_LABELS.get(status, "未取消"),
            "same_visit": bool(visit_id and row.visit_id == int(visit_id)),
        })
    return {
        "ok": True,
        "has_existing": bool(rows),
        "message": message,
        "records": records,
    }
