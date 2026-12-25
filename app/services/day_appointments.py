"""只读当日预约明细。

给每日汇报用。只查询 appointments，不读日历封锁，也不把客户、宠物、备注、
openid、代约人信息放进返回值。预约日期字段按北京日历日理解。
appointments.store 实际存门店全名；筛选参数与经营汇总相同，匹配时同时认全名和短名。
"""

from __future__ import annotations

import re
from datetime import date

from sqlalchemy.orm import Session

from app.models import Appointment, AppointmentStatus
from app.services.business_summary import STORE_ALIASES, SummaryQueryError

_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

STORE_SHORT_TO_FULL = {
    "东环店": "大风动物医院（东环店）",
    "横岗店": "大风动物医院（横岗店）",
}
STORE_FULL_TO_SHORT = {full: short for short, full in STORE_SHORT_TO_FULL.items()}
STORE_HALFWIDTH_TO_SHORT = {
    "大风动物医院(东环店)": "东环店",
    "大风动物医院(横岗店)": "横岗店",
}

CATEGORY_LABELS = {
    "tnr": "TNR 预约",
    "outpatient": "门诊预约",
    "surgery": "手术预约",
    "beauty": "美容预约",
    "grooming": "造型预约",
    "washcare": "洗护预约",
}

STATUS_LABELS = {
    "pending": "待确认",
    "confirmed": "已确认",
    "arrived": "已到店",
    "completed": "已完成",
    "cancelled": "已取消",
    "no_show": "未到店",
}

INCLUDED_STATUSES = frozenset({
    AppointmentStatus.pending.value,
    AppointmentStatus.confirmed.value,
    AppointmentStatus.arrived.value,
    AppointmentStatus.completed.value,
    AppointmentStatus.no_show.value,
})

APPOINTMENT_KEYS = (
    "time",
    "duration_minutes",
    "store",
    "category",
    "category_label",
    "service_name",
    "status",
    "status_label",
)

BANNED_KEYS = frozenset({
    "id",
    "name",
    "phone",
    "phones_extra",
    "customer_name",
    "pet_name",
    "customer_id",
    "pet_id",
    "notes",
    "note",
    "openid",
    "wechat_openid",
    "is_proxy",
    "proxy_name",
    "proxy_phone",
    "proxy_relation",
    "phone_number",
    "related_application_id",
    "blocks",
    "block",
})


def build_day_appointments(db: Session, *, date_text: str, store: str) -> dict:
    day, store_filter = _parse_query(date_text, store)
    rows = _load_rows(db, day, store_filter)
    payload = {
        "read_only": True,
        "date": day.isoformat(),
        "timezone": "Asia/Shanghai",
        "store_filter": store_filter,
        "appointments": rows,
    }
    _ensure_public(payload)
    return payload


def _parse_query(date_text: str, store: str) -> tuple[date, str]:
    day = _parse_day(date_text)
    store_filter = STORE_ALIASES.get((store or "").strip())
    if store_filter is None:
        raise SummaryQueryError("store 只能是 横岗店、东环店 或 全部")
    return day, store_filter


def _parse_day(raw: str) -> date:
    text = (raw or "").strip()
    if not text:
        raise SummaryQueryError("date 不能为空，必须是北京日历日，格式 YYYY-MM-DD")
    if not _DATE_RE.fullmatch(text):
        raise SummaryQueryError("date 必须是北京日历日，格式 YYYY-MM-DD")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise SummaryQueryError("date 不是有效日期") from None


def _load_rows(db: Session, day: date, store_filter: str) -> list[dict]:
    day_text = day.isoformat()
    query = db.query(
        Appointment.appointment_time,
        Appointment.duration_minutes,
        Appointment.store,
        Appointment.category,
        Appointment.service_name,
        Appointment.status,
        Appointment.appointment_date,
    ).filter(
        Appointment.appointment_date >= day_text,
        Appointment.appointment_date < _next_day_text(day),
        Appointment.status.in_(tuple(INCLUDED_STATUSES)),
    )
    if store_filter != "all":
        query = query.filter(Appointment.store.in_(_store_match_values(store_filter)))

    rows = []
    for time_text, duration, store_raw, category, service_name, status, appointment_date in query.all():
        if _beijing_day_prefix(appointment_date) != day_text:
            continue
        status_value = (status or "").strip()
        if status_value not in INCLUDED_STATUSES:
            continue
        category_value = (category or "").strip()
        rows.append({
            "time": (time_text or "").strip(),
            "duration_minutes": int(duration or 0),
            "store": _canonical_store(store_raw),
            "category": category_value,
            "category_label": CATEGORY_LABELS.get(category_value, category_value),
            "service_name": (service_name or "").strip(),
            "status": status_value,
            "status_label": STATUS_LABELS.get(status_value, status_value),
        })
    rows.sort(key=lambda item: (item["time"], item["store"], item["category"], item["service_name"]))
    return rows


def _next_day_text(day: date) -> str:
    return date.fromordinal(day.toordinal() + 1).isoformat()


def _beijing_day_prefix(raw) -> str:
    return (raw or "").strip()[:10]


def _store_match_values(store_short: str) -> tuple[str, ...]:
    full = STORE_SHORT_TO_FULL.get(store_short, store_short)
    half = full.replace("（", "(").replace("）", ")")
    values = [store_short, full]
    if half not in values:
        values.append(half)
    return tuple(values)


def _canonical_store(raw) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if text in STORE_FULL_TO_SHORT:
        return STORE_FULL_TO_SHORT[text]
    if text in STORE_HALFWIDTH_TO_SHORT:
        return STORE_HALFWIDTH_TO_SHORT[text]
    mapped = STORE_ALIASES.get(text)
    if mapped and mapped != "all":
        return mapped
    return text


def _ensure_public(value, path: str = "$") -> None:
    if value is None or isinstance(value, (bool, int, str)):
        return
    if isinstance(value, float):
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or key.lower() in BANNED_KEYS:
                raise RuntimeError(f"当日预约结果含不允许的字段 {path}.{key}")
            _ensure_public(item, f"{path}.{key}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _ensure_public(item, f"{path}[{index}]")
        return
    raise RuntimeError(f"当日预约结果含不允许的类型 {path}")
