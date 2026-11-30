"""员工小程序统一对话。

先按电话、尾号、宠物名等检索并请人点选锁定，锁定后同一段对话可以连续办理。
锁定后，本段里的查找结果从界面收起，原话仍留在库里备查；更换客户不会把已收起的结果翻出来。
模型只产出结构化草稿。页面按钮确认后，才调用与现有开单页相同的写入逻辑。
对话里回复「确认」不会落库。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import (
    AnesthesiaOrder,
    AnesthesiaOrderItem,
    Appointment,
    AuditLog,
    Customer,
    InventoryItem,
    Pet,
    Prescription,
    PrescriptionItem,
    SalesOrder,
    SalesOrderItem,
    Staff,
    StaffAgentMessage,
    StaffAgentSession,
    Visit,
)
from app.services.staff_labels import (
    display_label,
    parse_code,
    present_card_fields,
    vaccine_type_from_name,
)
from app.time_utils import beijing_now, beijing_today, format_beijing


logger = logging.getLogger(__name__)

VISIT_TEXT_FIELDS = (
    "chief_complaint",
    "physical_exam",
    "diagnosis",
    "treatment_plan",
    "notes",
    "follow_up_note",
)
VISIT_FIELDS = VISIT_TEXT_FIELDS + ("follow_up_at", "vet_name", "visit_type", "visit_date")
_CHART_KINDS = {"visit_chart", "prescription"}
_DEFERRED = {
    "followup": "随访必须先选定模板，这一期请仍在随访页安排。",
    "exam_report": "检查报告仍在电脑端上传，对话不接收。",
    "inpatient": "住院建档、换笼和出院请仍在住院页办理。",
    "payment": "对话不收款。",
    "refund": "对话不退款。",
    "void": "对话不作废、不删除。",
    "dispense": "对话不发药。",
    "anesthesia_medication": "麻醉实际给药会扣管控库存并写台账，请在麻醉监护页操作。",
    "materials": "病历照片和视频请仍在素材页上传。",
}
_CONFIRM_ONLY = re.compile(
    r"^(确认|是的?|对的?|好的?|可以|行|ok|okay|yes|确定|同意)[。.!！\s]*$",
    re.IGNORECASE,
)
_CONFIRM_SUFFIX = "草稿在下方。请核对客户、宠物、项目、数量和价格，点页面上的确认才会写入。对话里回复确认不会保存。"
_NO_CARD = "这次没有生成待确认卡片，没有任何单据被写入。"
_GROOMING_MISS = "没能生成美容草稿。请说出当前门店在售的服务名称，系统不会编造项目。"
_CALENDAR_DEFERRAL = re.compile(
    r"日历|不能在对话里|没有预约草稿|这一期(?:还)?不能|订时间段"
)
_BOOKING_TEXT = re.compile(r"预约|(?<![大])(?:约|订|排).{0,4}(?:时间|时段)")
_APPOINTMENT_CLAIM = re.compile(r"预约.{0,24}(?:草稿|已整理|已准备|准备好|在下方|卡片)|(?:草稿|卡片).{0,12}预约")
_CARD_CLAIM = re.compile(
    r"草稿已|草稿已经|整理好|已整理|已经整理|已准备|已经准备|准备好|"
    r"在下方|下方的|待确认|补充(?:服务)?项目|补充美容|填写(?:服务)?项目|填写美容|"
    r"请核对|点确认|确认才会"
)
_GROOMING_REQUEST = re.compile(r"洗澡|美容单|开美容|做美容|洗护")
_GROOMING_CLAIM = re.compile(
    r"(?:美容|洗澡|洗护).{0,20}(?:草稿|整理|准备|补充|卡片)|"
    r"(?:草稿|补充|填写).{0,16}(?:美容|洗澡|洗护|美容师)"
)
_NEW_VISIT = re.compile(r"新建(?:一份)?(?:门诊)?(?:病历|病例)|新开(?:一份)?(?:病历|病例)|另开一份|再开一份")
_FILLER = {
    "尾号", "电话", "手机", "手机号", "号码", "宠物", "名字", "名叫", "客户", "帮我",
    "查找", "查询", "找一下", "一下", "这个", "那个", "一只", "的", "是", "有", "吗",
    "给我", "看看", "查一下", "找", "查",
}
def _species_label(value: str) -> str:
    return display_label("species", value, blank="", unknown="未标明")


def _gender_label(value: str) -> str:
    return display_label("gender", value, blank="", unknown="未标明")

STAFF_AGENT_SYSTEM = """你是宠物医院员工小程序里的对话助手。员工已经锁定了一位客户，有时也锁定了一只宠物。你只整理草稿，任何单据都还没有写入。

必须遵守：
1. 只根据员工明确说过的事实整理，禁止编造检查结果、诊断、药名、剂量、价格或客户没说过的项目。
2. 不要更换已经锁定的客户或宠物，不要新建客户。
3. 员工只回复「确认」「是」「好」时，drafts 必须是空数组，reply 请对方去点页面上的核对按钮。
4. 管控药、麻醉药、精神药品不要放进 prescription 或 sales。可以放进 anesthesia_order 的计划用药。不要生成实际给药、开瓶、结束监护。
5. 不要生成检查报告、收款、退款、发药、作废、删除。检查单可以生成，检查报告不要生成。
6. 系统能办理的 kind 有：visit_chart、prescription、exam、anesthesia_order、anesthesia_monitor、grooming、sales、vaccine、deworming、appointment。其它诉求只在 reply 里说明还不能办，不要编一种新 kind。同一句话里有多件事时，每一件能办理的都要放进 drafts，不要因为另一件还不能办就整句只回复拒绝。
7. 病历要分开填主诉、体格检查、诊断、治疗计划、备注。没说到的栏目留空字符串。员工明确说新建病历时，visit_chart 里 create_new 设为 true。
8. reply 用简短中文，不要写客户电话、住址或证件号，不要使用 Markdown。
9. 只输出一个 JSON 对象。
10. 员工要预约、订时间段时输出 appointment。这是日历占时段，不是美容开单，不要改写成 grooming。service 用员工原话里的项目，不要改成库存商品名，也不要编项目。appointment_date 用北京时间 YYYY-MM-DD，今天见 payload 的 today_beijing。appointment_time 用 24 小时 HH:MM，下午6点写成 18:00。日期、时间或项目没说清就留空，不要编。员工明确还要开美容单时，可以另给一份 grooming，两张草稿分开。
11. 美容单、商品、疫苗、驱虫、检查的名称必须来自 catalog_names，对不上就不要输出该 kind，也不要编项目或价格。reply 说明没能生成草稿，请员工改说店内真实项目。不要说草稿已整理，也不要让员工到下方卡片里补项目。预约项目看 appointment_services，对不上不要改名。检查只输出目录里能对上的名称；说了血常规又说「还是什么检查」时，items 里只放血常规，reply 里请对方补充没说清的那一项。疫苗没说具体名称时不要猜，reply 请对方从疫苗目录里选。

JSON：
{"reply":"","drafts":[]}

drafts 里每一项的形状：
visit_chart：{"kind":"visit_chart","create_new":false,"chief_complaint":"","physical_exam":"","diagnosis":"","treatment_plan":"","notes":"","follow_up_note":"","follow_up_at":"","visit_type":"","vet_name":""}
prescription：{"kind":"prescription","notes":"","items":[{"drug_name":"","route":"","dose_amount":0,"dose_unit":"","times_per_day":0,"duration_days":"","instructions":"","quantity_num":0,"quantity_unit":""}]}
exam：{"kind":"exam","notes":"","items":[{"name":"","quantity":1}]}
anesthesia_order：{"kind":"anesthesia_order","vet_name":"","asa_grade":"","notes":"","items":[{"drug_name":"","route":"","concentration":"","dose_amount":0,"dose_unit":"","total_qty":0,"total_unit":"","unit_price":0,"note":""}]}
anesthesia_monitor：{"kind":"anesthesia_monitor","procedure":"","anesthetist":"","surgeon":"","asa_grade":"","agent":"","weight_kg":0}
grooming：{"kind":"grooming","groomer_name":"","assistant_name":"","notes":"","skin_condition":"","behavior_note":"","items":[{"name":"","quantity":1,"unit_price":0}]}
sales：{"kind":"sales","notes":"","items":[{"name":"","quantity":1,"unit_price":0}]}
vaccine：{"kind":"vaccine","name":"","vaccine_type":"","vet_name":"","dose_number":1,"batch_no":"","notes":"","is_free":false,"unit_price":0}
deworming：{"kind":"deworming","name":"","deworm_type":"","vet_name":"","weight_kg":0,"dose":"","quantity":1,"unit_price":0,"batch_no":"","notes":""}
appointment：{"kind":"appointment","appointment_date":"","appointment_time":"","service":"","notes":""}
"""


class AgentDraftError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def stored_now() -> datetime:
    return beijing_now().astimezone(timezone.utc).replace(tzinfo=None)


def is_confirmation_only(text: str) -> bool:
    return bool(_CONFIRM_ONLY.match((text or "").strip()))


def can_chart(user) -> bool:
    return (getattr(user, "role", "") or "") == "superadmin" or (
        getattr(user, "mobile_role", "") or "auto"
    ).strip() == "doctor"


def mask_phone(phone: str) -> str:
    text = (phone or "").strip()
    if len(text) < 7:
        return text
    return text[:3] + "****" + text[-4:]


def _plain(value: Any, limit: int = 12000) -> str:
    text = str(value or "").strip().replace("**", "").replace("__", "")
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:limit].strip()


def _trim_num(value: float) -> str:
    rounded = round(float(value), 4)
    if abs(rounded - round(rounded)) < 1e-9:
        return str(int(round(rounded)))
    return f"{rounded:g}"


def _positive_float(value: Any, label: str, upper: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise AgentDraftError(f"{label}不是有效数字")
    if number <= 0 or number > upper:
        raise AgentDraftError(f"{label}超出可接受范围")
    return round(number, 4)


def _nonnegative_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number < 0 or number > 1000000:
        raise AgentDraftError("金额或数量超出可接受范围")
    return round(number, 4)


def _controlled_labels(item: InventoryItem) -> list[str]:
    labels = [item.name or ""]
    raw = (item.aliases or "").strip()
    extra: list[Any] = []
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = []
        if isinstance(parsed, list):
            extra = parsed
    elif raw:
        extra = [part.strip() for part in raw.replace("，", ",").split(",")]
    labels.extend(str(part) for part in extra)
    return [label.strip() for label in labels if label and len(label.strip()) >= 2]


def controlled_drug_match(db: Session, drug_name: str) -> str | None:
    spoken = (drug_name or "").strip()
    if len(spoken) < 2:
        return None
    spoken_fold = spoken.casefold()
    rows = db.query(InventoryItem).filter(InventoryItem.is_controlled == True).all()  # noqa: E712
    for item in rows:
        for label in _controlled_labels(item):
            folded = label.casefold()
            if spoken_fold == folded or spoken_fold in folded or folded in spoken_fold:
                return (item.name or label)[:120]
    return None


def clean_prescription_items(db: Session, items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list) or not items:
        raise AgentDraftError("没有可保存的药品，请先在草稿里写清药名和用法")
    if len(items) > 10:
        raise AgentDraftError("一张处方草稿最多 10 个药")
    cleaned: list[dict[str, Any]] = []
    for index, raw in enumerate(items, 1):
        if not isinstance(raw, dict):
            raise AgentDraftError(f"第 {index} 个药的格式不正确")
        name = _plain(raw.get("drug_name"), 120)
        route = _plain(raw.get("route") or raw.get("drug_type"), 40)
        dose_unit = _plain(raw.get("dose_unit"), 20)
        duration = _plain(raw.get("duration_days"), 40)
        instructions = _plain(raw.get("instructions"), 1000)
        quantity_unit = _plain(raw.get("quantity_unit") or raw.get("item_unit"), 20)
        if not name:
            raise AgentDraftError(f"第 {index} 个药缺少药名")
        if not route:
            raise AgentDraftError(f"「{name}」缺少给药途径")
        if not dose_unit:
            raise AgentDraftError(f"「{name}」缺少剂量单位")
        if not duration:
            raise AgentDraftError(f"「{name}」缺少天数")
        controlled = controlled_drug_match(db, name)
        if controlled:
            raise AgentDraftError(f"「{name}」匹配到管控药品「{controlled}」，不能用对话草稿，请回系统手开")
        dose_amount = _positive_float(raw.get("dose_amount"), f"「{name}」的单次剂量", 100000)
        times_per_day = _positive_float(raw.get("times_per_day"), f"「{name}」的每天次数", 24)
        quantity_num = _positive_float(raw.get("quantity_num", raw.get("quantity")), f"「{name}」的数量", 10000)
        cleaned.append({
            "drug_name": name, "route": route, "dose_amount": dose_amount, "dose_unit": dose_unit,
            "times_per_day": times_per_day, "duration_days": duration, "instructions": instructions,
            "quantity_num": quantity_num, "quantity_unit": quantity_unit,
        })
    return cleaned


def _loose_prescription_items(db: Session, items: Any) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    if not isinstance(items, list):
        return [], ["处方草稿格式不正确，未放入待确认卡片"]
    kept: list[dict[str, Any]] = []
    for raw in items[:10]:
        if not isinstance(raw, dict):
            warnings.append("有一项药品格式不正确，已跳过")
            continue
        try:
            kept.extend(clean_prescription_items(db, [raw]))
        except AgentDraftError as exc:
            warnings.append(exc.message)
    if len(items) > 10:
        warnings.append("超过 10 个药的部分未放入草稿")
    return kept, warnings


def _store_clause(column, store: str):
    if not store:
        return None
    return or_(column == store, column == "", column == None)  # noqa: E711


def _active_items(db: Session, store: str, *filters) -> list[InventoryItem]:
    query = db.query(InventoryItem).filter(InventoryItem.is_active == True, *filters)  # noqa: E712
    clause = _store_clause(InventoryItem.store, store)
    if clause is not None:
        query = query.filter(clause)
    return query.order_by(InventoryItem.name.asc(), InventoryItem.id.asc()).all()


def _match_named(spoken: str, rows: list[InventoryItem]) -> InventoryItem | None:
    text = (spoken or "").strip()
    if len(text) < 2:
        return None
    folded = text.casefold()
    hits = []
    for row in rows:
        name = (row.name or "").strip()
        if not name:
            continue
        candidate = name.casefold()
        if folded == candidate or folded in candidate or candidate in folded:
            hits.append(row)
    unique = {row.id: row for row in hits}
    if len(unique) == 1:
        return next(iter(unique.values()))
    return None


def _staff_names(db: Session, store: str, predicate) -> list[str]:
    query = db.query(Staff).filter(Staff.status.in_(["active", "probation"]))
    clause = _store_clause(Staff.store, store)
    if clause is not None:
        query = query.filter(clause)
    names = []
    for row in query.order_by(Staff.name.asc()).all():
        name = (row.name or "").strip()
        if name and predicate(row) and name not in names:
            names.append(name)
    return names


def grooming_names(db: Session, store: str) -> list[str]:
    return _staff_names(
        db, store, lambda row: row.position in ("助理", "美容师", "合伙人"),
    )


def vet_names(db: Session, store: str) -> list[str]:
    return _staff_names(
        db, store, lambda row: "医" in (row.position or "") or row.position == "合伙人",
    )


_EXAM_CATEGORIES = {"lab", "imaging", "microscopy"}


def is_exam_catalog_item(item: InventoryItem) -> bool:
    """跟统一开单一样：归属是检查，或化验/影像/镜检且开单时再选。"""
    order_type = (item.order_type or "manual").strip() or "manual"
    if order_type == "exam":
        return True
    if order_type == "manual" and (item.category or "") in _EXAM_CATEGORIES:
        return True
    return False


def load_catalog(db: Session, store: str) -> dict[str, Any]:
    grooming = _active_items(db, store, InventoryItem.category == "grooming")
    goods = _active_items(db, store, InventoryItem.category.in_(["product", "consumable"]))
    vaccines = _active_items(db, store, InventoryItem.category == "vaccine")
    deworm = _active_items(db, store, InventoryItem.category == "antiparasitic")
    anesthesia = _active_items(
        db, store,
        or_(
            InventoryItem.is_controlled == True,  # noqa: E712
            InventoryItem.subcategory == "controlled",
            InventoryItem.name.ilike("%麻%"),
            InventoryItem.order_type == "anesthesia",
        ),
    )
    exam_rows = _active_items(
        db, store,
        or_(
            InventoryItem.order_type == "exam",
            InventoryItem.category.in_(tuple(_EXAM_CATEGORIES)),
        ),
    )
    exams = [row for row in exam_rows if is_exam_catalog_item(row) and not row.is_controlled]
    medications = _active_items(
        db, store,
        InventoryItem.category == "medication",
        InventoryItem.is_controlled == False,  # noqa: E712
    )
    return {
        "grooming": grooming, "goods": goods, "vaccines": vaccines,
        "deworm": deworm, "anesthesia": anesthesia, "exams": exams,
        "medications": medications,
        "groomers": grooming_names(db, store), "vets": vet_names(db, store),
    }


def _names_for_prompt(rows: list[InventoryItem], limit: int = 40) -> list[str]:
    return [row.name for row in rows[:limit] if row.name]


def search_tokens(text: str) -> list[str]:
    raw = (text or "").strip()
    digits = re.findall(r"\d{2,}", raw)
    words = []
    for piece in re.split(r"[\s,，。；;、/]+", re.sub(r"\d+", " ", raw)):
        word = piece.strip()
        if not word or word in _FILLER:
            continue
        for filler in sorted(_FILLER, key=len, reverse=True):
            if word.startswith(filler) and len(word) > len(filler):
                word = word[len(filler):]
        if len(word) >= 2 and word not in _FILLER:
            words.append(word)
    tokens: list[str] = []
    for token in digits + words:
        if token not in tokens:
            tokens.append(token)
    return tokens[:4]


def search_customers(db: Session, store: str, text: str) -> list[dict[str, Any]]:
    tokens = search_tokens(text)
    if not tokens:
        return []
    query = db.query(Customer)
    if store:
        query = query.filter(Customer.id.in_(
            db.query(Pet.customer_id).filter(or_(Pet.store == store, Pet.store == "", Pet.store == None))  # noqa: E711
        ))
    for token in tokens:
        owner_ids = db.query(Pet.customer_id).filter(or_(
            Pet.name.ilike(f"%{token}%"),
            Pet.medical_record_no.ilike(f"%{token}%"),
            Pet.breed.ilike(f"%{token}%"),
            Pet.color_pattern.ilike(f"%{token}%"),
        ))
        if store:
            owner_ids = owner_ids.filter(or_(Pet.store == store, Pet.store == "", Pet.store == None))  # noqa: E711
        query = query.filter(or_(
            Customer.name.ilike(f"%{token}%"),
            Customer.phone.ilike(f"%{token}%"),
            Customer.phones_extra.ilike(f"%{token}%"),
            Customer.id.in_(owner_ids),
        ))
    rows = query.order_by(Customer.updated_at.desc(), Customer.id.desc()).limit(20).all()
    cards = []
    for customer in rows:
        pets_q = db.query(Pet).filter(Pet.customer_id == customer.id)
        if store:
            pets_q = pets_q.filter(or_(Pet.store == store, Pet.store == "", Pet.store == None))  # noqa: E711
        pets = []
        for pet in pets_q.order_by(Pet.id.asc()).all():
            pets.append({
                "id": pet.id,
                "name": pet.name or "未命名",
                "species": _species_label(pet.species or ""),
                "breed": pet.breed or "",
            })
        cards.append({
            "customer_id": customer.id,
            "customer_name": customer.name or "未命名客户",
            "phone_masked": mask_phone(customer.phone or ""),
            "pets": pets,
        })
    return cards


def open_visits_for_pet(db: Session, pet: Pet, store: str) -> list[Visit]:
    query = db.query(Visit).filter(
        Visit.pet_id == pet.id,
        Visit.customer_id == pet.customer_id,
        Visit.status != "closed",
    )
    clause = _store_clause(Visit.store, store)
    if clause is not None:
        query = query.filter(clause)
    return query.order_by(Visit.id.desc()).all()


def _visit_choice(visit: Visit) -> dict[str, Any]:
    summary = _plain(visit.diagnosis or visit.chief_complaint or "未填写", 40)
    return {
        "id": visit.id,
        "label": f"病历 #{visit.id} · {visit.visit_date or '未填日期'} · {summary}",
    }


def _spec(key: str, label: str, readonly: bool = False) -> dict[str, Any]:
    return {"key": key, "label": label, "readonly": readonly}


def _stock_note(item: InventoryItem, qty: float) -> tuple[str, float]:
    if item.is_service:
        return "服务项目，不扣库存", 0.0
    from app.main import _billable_qty
    billed = float(_billable_qty(item, qty))
    unit = item.unit or ""
    return f"将出库 { _trim_num(billed) }{unit}", billed


def _catalog_line(item: InventoryItem, qty: float, price: float | None) -> dict[str, Any]:
    unit_price = _nonnegative_float(item.sell_price if price is None else price)
    note, billed = _stock_note(item, qty)
    return {
        "item_id": item.id,
        "name": item.name or "",
        "quantity": qty,
        "unit_price": unit_price,
        "unit": item.unit or "",
        "subtotal": round(qty * unit_price, 2),
        "is_service": bool(item.is_service),
        "stock_note": note,
        "deduct_qty": billed,
    }


def wants_new_visit(text: str) -> bool:
    return bool(_NEW_VISIT.search(text or ""))


def _date_or_today(value: str) -> str:
    text = _plain(value, 20)
    if not text:
        return beijing_today().isoformat()
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise AgentDraftError("日期需要写成 YYYY-MM-DD")
    return text


def _optional_date(value: str) -> str:
    text = _plain(value, 20)
    if not text:
        return ""
    try:
        datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise AgentDraftError("日期需要写成 YYYY-MM-DD")
    return text


class TurnContext:
    def __init__(self, db, user, session, customer, pet, catalog, doctor_text, opens):
        self.db = db
        self.user = user
        self.session = session
        self.customer = customer
        self.pet = pet
        self.catalog = catalog
        self.doctor_text = doctor_text
        self.opens = opens
        self.store = (getattr(user, "store", "") or "").strip()
        self.actor = (getattr(user, "display_name", "") or getattr(user, "username", "") or "")[:80]
        self.username = (getattr(user, "username", "") or "")[:80]


def _base_proposal(kind: str, title: str, effect: str, confirm_label: str) -> dict[str, Any]:
    return {
        "kind": kind, "title": title, "effect": effect, "confirm_label": confirm_label,
        "fields": {}, "field_specs": [], "items": [], "item_specs": [],
        "choices": [], "visit_id": None, "create_new": False,
    }


def _visit_mode(ctx: TurnContext, create_new: bool) -> tuple[bool, list[dict], int | None, str]:
    if create_new or wants_new_visit(ctx.doctor_text):
        return True, [], None, "确认后将新建一份门诊病历，并写入下方主诉、体格检查、诊断、治疗计划和备注。不会结束病历，也不会收款。"
    if len(ctx.opens) == 1:
        visit = ctx.opens[0]
        return False, [], visit.id, (
            f"确认后写入未结束病历 #{visit.id} 的主诉、体格检查、诊断、治疗计划、备注和回访备注。"
            "不会新建第二份，也不会改已结束病历。"
        )
    if not ctx.opens:
        return True, [], None, "该宠物没有未结束病历。确认后将新建一份门诊病历，并写入下方字段。不会收款。"
    selected = None
    if ctx.session.visit_id and any(row.id == ctx.session.visit_id for row in ctx.opens):
        selected = ctx.session.visit_id
    return False, [_visit_choice(row) for row in ctx.opens], selected, (
        "该宠物有多份未结束病历，请先点选一份。确认后只写入点中的那一份。"
        "不会自动挑一份，也不会改已结束病历。若要另开，请在对话里说明新建病历。"
    )


def prepare_visit_chart(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    if not can_chart(ctx.user):
        return None, ["写病历只开放给医生账号。"]
    if ctx.pet is None:
        return None, ["写病历前请先点选一只宠物。"]
    create_new, choices, selected, effect = _visit_mode(ctx, bool(raw.get("create_new")))
    current = next((row for row in ctx.opens if row.id == selected), None) if selected else None
    if current is None and len(ctx.opens) == 1 and not create_new:
        current = ctx.opens[0]
    fields = {}
    for field in VISIT_TEXT_FIELDS:
        incoming = _plain(raw.get(field))
        if incoming:
            fields[field] = incoming
        elif current is not None:
            fields[field] = str(getattr(current, field) or "")
        else:
            fields[field] = ""
    spoken_type = _plain(raw.get("visit_type"), 40)
    visit_type = parse_code("visit_type", spoken_type) if spoken_type else ""
    if not visit_type:
        visit_type = parse_code("visit_type", (current.visit_type if current else "") or "") or "outpatient"
    visit_date = _plain(raw.get("visit_date"), 20) or (current.visit_date if current else "") or beijing_today().isoformat()
    vet_name = _plain(raw.get("vet_name"), 80) or (current.vet_name if current else "") or ctx.actor
    follow_at = _plain(raw.get("follow_up_at"), 20)
    if not follow_at and current is not None:
        follow_at = current.follow_up_at or ""
    fields.update({
        "follow_up_at": follow_at, "vet_name": vet_name,
        "visit_type": visit_type, "visit_date": visit_date,
    })
    if not any(fields.get(field) for field in VISIT_TEXT_FIELDS):
        return None, []
    proposal = _base_proposal("visit_chart", "病历", effect, "确认写入病历" if not create_new else "确认新建门诊病历")
    proposal["fields"] = fields
    proposal["field_specs"] = [
        _spec("chief_complaint", "主诉"), _spec("physical_exam", "体格检查"),
        _spec("diagnosis", "诊断"), _spec("treatment_plan", "治疗计划"),
        _spec("notes", "备注"), _spec("follow_up_note", "回访备注"),
        _spec("follow_up_at", "回访日期"), _spec("vet_name", "医生"),
        _spec("visit_type", "病历类型"), _spec("visit_date", "就诊日期"),
    ]
    proposal["choices"] = choices
    proposal["visit_id"] = selected
    proposal["create_new"] = create_new
    return proposal, []


def _prescription_visit_plan(ctx: TurnContext) -> tuple[list[dict], int | None, str]:
    """处方是草稿：一份未结束就挂上，多份必须点选，没有则不挂，也不新建病历。"""
    if len(ctx.opens) == 1:
        visit = ctx.opens[0]
        return [], visit.id, f"将挂到未结束病历 #{visit.id}。不会因此新建病历。"
    if not ctx.opens:
        return [], None, "该宠物没有未结束病历，这份草稿不挂病历，也不会因此新建病历。"
    selected = None
    if ctx.session.visit_id and any(row.id == ctx.session.visit_id for row in ctx.opens):
        selected = ctx.session.visit_id
    hint = "该宠物有多份未结束病历，请点选要挂上的一份。"
    if selected:
        hint += f"已从病历进入，预选病历 #{selected}。"
    hint += "不点选不能保存。这是草稿，不会新建病历。"
    return [_visit_choice(row) for row in ctx.opens], selected, hint


def prepare_prescription(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    if not can_chart(ctx.user):
        return None, ["开处方草稿只开放给医生账号。"]
    if ctx.pet is None:
        return None, ["开处方前请先点选一只宠物。"]
    items, warnings = _loose_prescription_items(ctx.db, raw.get("items"))
    if not items:
        return None, warnings
    choices, selected, visit_hint = _prescription_visit_plan(ctx)
    proposal = _base_proposal(
        "prescription", "处方草稿",
        "确认后只保存处方草稿：不绑定库存，不扣库存，不生成收费单，不发药。管控药不能保存。正式开具请走统一开单。"
        + visit_hint,
        "确认保存处方草稿",
    )
    proposal["fields"] = {"notes": _plain(raw.get("notes"), 2000)}
    proposal["field_specs"] = [_spec("notes", "整方备注")]
    proposal["items"] = items
    proposal["item_specs"] = [
        _spec("drug_name", "药名"), _spec("route", "途径"), _spec("dose_amount", "单次剂量"),
        _spec("dose_unit", "剂量单位"), _spec("times_per_day", "每天几次"), _spec("duration_days", "天数"),
        _spec("instructions", "客户可见用法"), _spec("quantity_num", "数量"), _spec("quantity_unit", "数量单位"),
    ]
    proposal["choices"] = choices
    proposal["visit_id"] = selected
    proposal["create_new"] = False
    return proposal, warnings


def prepare_anesthesia_order(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    if ctx.pet is None:
        return None, ["开麻醉单前请先点选一只宠物。"]
    warnings = []
    items = []
    for row in (raw.get("items") or [])[:10]:
        if not isinstance(row, dict):
            continue
        name = _plain(row.get("drug_name") or row.get("name"), 120)
        if not name:
            continue
        matched = _match_named(name, ctx.catalog["anesthesia"])
        price = row.get("unit_price")
        unit_price = _nonnegative_float(matched.sell_price if matched is not None and price in (None, "") else price)
        qty = _nonnegative_float(row.get("total_qty") or 1, 1)
        if qty <= 0:
            qty = 1
        items.append({
            "item_id": matched.id if matched else None,
            "drug_name": (matched.name if matched else name),
            "route": _plain(row.get("route") or "IV", 20) or "IV",
            "concentration": _plain(row.get("concentration"), 40),
            "dose_amount": _nonnegative_float(row.get("dose_amount")),
            "dose_unit": _plain(row.get("dose_unit") or "mg", 20) or "mg",
            "total_qty": qty,
            "total_unit": _plain(row.get("total_unit") or (matched.unit if matched else ""), 20),
            "unit_price": unit_price,
            "subtotal": round(unit_price * qty, 2),
            "is_service": bool(matched.is_service) if matched else False,
            "note": _plain(row.get("note"), 200),
            "stock_note": "计划用药，不扣库存、不写管控台账",
        })
    if not items:
        return None, warnings or ["没有识别到麻醉药品，未生成麻醉单草稿。"]
    vet = _plain(raw.get("vet_name"), 80)
    if vet not in set(ctx.catalog["vets"]):
        vet = ctx.actor if ctx.actor in set(ctx.catalog["vets"]) else ""
        if not vet:
            warnings.append("麻醉医师需要从当前门店在职医生里选择，确认前请在草稿里填写。")
    create_new, choices, selected, _visit_effect = _visit_mode(ctx, False)
    if create_new:
        choices, selected = [], None
    effect = (
        "确认后麻醉单状态为已开具，库存模式为监护：不扣库存、不发药、不写管控台账。"
        "若点选或仅有一份未结束病历，会挂到该病历，并按后台规则同步未收款收费单"
        "（金额大于 0 的麻醉明细会计入，该病历上其它未结清明细也会按同一规则同步）。不会自动收款。"
        "没有指定病历时不生成收费单。"
    )
    proposal = _base_proposal("anesthesia_order", "麻醉单", effect, "确认开具麻醉单")
    proposal["fields"] = {
        "vet_name": vet,
        "asa_grade": _plain(raw.get("asa_grade"), 10),
        "anesth_date": beijing_today().isoformat(),
        "start_time": _plain(raw.get("start_time"), 10),
        "end_time": _plain(raw.get("end_time"), 10),
        "notes": _plain(raw.get("notes"), 2000),
    }
    proposal["field_specs"] = [
        _spec("vet_name", "麻醉医师"), _spec("asa_grade", "ASA 分级"),
        _spec("anesth_date", "日期"), _spec("start_time", "开始时间"),
        _spec("end_time", "结束时间"), _spec("notes", "备注"),
    ]
    proposal["items"] = items
    proposal["item_specs"] = [
        _spec("drug_name", "药品", True), _spec("route", "途径"), _spec("concentration", "浓度"),
        _spec("dose_amount", "剂量"), _spec("dose_unit", "剂量单位"),
        _spec("total_qty", "数量"), _spec("total_unit", "数量单位"),
        _spec("unit_price", "单价"), _spec("note", "备注"), _spec("stock_note", "库存", True),
    ]
    proposal["choices"] = choices
    proposal["visit_id"] = selected
    return proposal, warnings


def prepare_anesthesia_monitor(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    if ctx.pet is None:
        return None, ["开麻醉监护前请先点选一只宠物。"]
    warnings = []
    create_new, choices, selected, _ignored = _visit_mode(ctx, False)
    if not ctx.opens:
        warnings.append("麻醉监护必须挂在未结束病历上。请先确认新建病历，再开监护。")
    effect = (
        "确认后按员工端同样逻辑开启麻醉监护：只写表头（术式、麻醉医师、术者、ASA、主麻醉药、体重），"
        "不开瓶、不给药、不扣库存、不结束监护。若该病历已有进行中的监护单，则沿用，不新建第二张。"
        "没有未结束病历时不能开。"
    )
    weight = raw.get("weight_kg")
    proposal = _base_proposal("anesthesia_monitor", "麻醉监护", effect, "确认开启麻醉监护")
    proposal["fields"] = {
        "procedure": _plain(raw.get("procedure"), 200),
        "anesthetist": _plain(raw.get("anesthetist"), 80) or ctx.actor,
        "surgeon": _plain(raw.get("surgeon"), 80),
        "asa_grade": _plain(raw.get("asa_grade"), 10),
        "agent": _plain(raw.get("agent"), 80),
        "weight_kg": "" if weight in (None, "") else str(_nonnegative_float(weight)),
    }
    proposal["field_specs"] = [
        _spec("procedure", "术式"), _spec("anesthetist", "麻醉医师"), _spec("surgeon", "术者"),
        _spec("asa_grade", "ASA 分级"), _spec("agent", "主麻醉药"), _spec("weight_kg", "体重公斤"),
    ]
    proposal["choices"] = choices if ctx.opens else []
    proposal["visit_id"] = None if not ctx.opens else selected
    proposal["create_new"] = False
    return proposal, warnings


def _prepare_named_lines(rows: list[InventoryItem], raw_items: Any, warnings: list[str], label: str) -> list[dict]:
    lines = []
    seen = set()
    for row in (raw_items or [])[:12]:
        if not isinstance(row, dict):
            continue
        name = _plain(row.get("name") or row.get("drug_name"), 120)
        if not name:
            continue
        if controlled_drug_match_name(name, rows):
            warnings.append(f"「{name}」是管控药，不能放进{label}。")
            continue
        matched = _match_named(name, rows)
        if matched is None:
            warnings.append(f"「{name}」没有唯一匹配到当前门店的{label}项目，未放入草稿。")
            continue
        if matched.id in seen:
            continue
        seen.add(matched.id)
        price = row.get("unit_price")
        qty = _positive_float(row.get("quantity") or 1, f"「{matched.name}」的数量", 10000)
        lines.append(_catalog_line(matched, qty, None if price in (None, "") else price))
    return lines


def controlled_drug_match_name(name: str, rows: list[InventoryItem]) -> bool:
    spoken = (name or "").strip().casefold()
    if len(spoken) < 2:
        return False
    for row in rows:
        if not row.is_controlled:
            continue
        for label in _controlled_labels(row):
            folded = label.casefold()
            if spoken == folded or spoken in folded or folded in spoken:
                return True
    return False


def prepare_grooming(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    if ctx.pet is None:
        return None, ["开美容单前请先点选一只宠物。"]
    warnings: list[str] = []
    items = _prepare_named_lines(ctx.catalog["grooming"], raw.get("items"), warnings, "美容")
    if not items:
        return None, warnings
    groomer = _plain(raw.get("groomer_name"), 80)
    if groomer not in set(ctx.catalog["groomers"]):
        groomer = ctx.actor if ctx.actor in set(ctx.catalog["groomers"]) else ""
        if not groomer:
            warnings.append("主操作人需要从当前门店在职美容师、助理或合伙人里选择。")
    assistant = _plain(raw.get("assistant_name"), 80)
    if assistant and assistant not in set(ctx.catalog["groomers"]):
        warnings.append("助理不在当前门店名单里，已留空。")
        assistant = ""
    proposal = _base_proposal("grooming", "美容 / 洗澡单", "", "确认开美容单")
    proposal["fields"] = {
        "groomer_name": groomer, "assistant_name": assistant,
        "order_date": beijing_today().isoformat(),
        "skin_condition": _plain(raw.get("skin_condition"), 200),
        "behavior_note": _plain(raw.get("behavior_note"), 200),
        "notes": _plain(raw.get("notes"), 2000),
    }
    proposal["field_specs"] = [
        _spec("groomer_name", "主操作人"), _spec("assistant_name", "助理"),
        _spec("order_date", "日期"), _spec("skin_condition", "皮肤情况"),
        _spec("behavior_note", "行为备注"), _spec("notes", "备注"),
    ]
    proposal["items"] = items
    proposal["item_specs"] = [
        _spec("name", "项目", True), _spec("quantity", "数量"), _spec("unit_price", "单价"),
        _spec("stock_note", "库存", True),
    ]
    _apply_quote(proposal, quote_grooming(ctx.db, items))
    return proposal, warnings


def prepare_sales(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    warnings: list[str] = []
    items = _prepare_named_lines(ctx.catalog["goods"], raw.get("items"), warnings, "商品")
    if not items:
        return None, warnings
    proposal = _base_proposal("sales", "商品单", "", "确认开商品单")
    proposal["fields"] = {"order_date": beijing_today().isoformat(), "notes": _plain(raw.get("notes"), 2000)}
    proposal["field_specs"] = [_spec("order_date", "日期"), _spec("notes", "备注")]
    proposal["items"] = items
    proposal["item_specs"] = [
        _spec("name", "商品", True), _spec("quantity", "数量"), _spec("unit_price", "单价"),
        _spec("stock_note", "库存", True),
    ]
    _apply_quote(proposal, quote_sales(ctx.db, items, ctx.customer.id))
    return proposal, warnings


_VACCINE_TYPES = {"rabies", "combo_3", "combo_6", "canine_8", "other"}
_DEWORM_TYPES = {"external", "internal", "combo"}


def _pick_vet(ctx: TurnContext, raw_name: str, warnings: list[str]) -> str:
    name = _plain(raw_name, 80)
    if name in set(ctx.catalog["vets"]):
        return name
    if ctx.actor in set(ctx.catalog["vets"]):
        return ctx.actor
    warnings.append("操作医生需要从当前门店在职医生里选择。")
    return ""


def _catalog_names(rows: list[InventoryItem], limit: int = 8) -> str:
    names = []
    for row in rows:
        name = (row.name or "").strip()
        if name and name not in names:
            names.append(name)
    if not names:
        return "当前门店目录里没有可选项目"
    shown = "、".join(names[:limit])
    if len(names) > limit:
        shown += "等"
    return shown


def _ask_catalog(label: str, rows: list[InventoryItem], lead: str) -> str:
    return f"{lead}当前门店{label}有：{_catalog_names(rows)}。价格以目录为准，不会编造。"


def _unmatched_catalog(label: str, spoken: str, near: list[InventoryItem]) -> str:
    names = _catalog_names(near, 6)
    if near:
        return f"「{spoken}」不在当前门店{label}目录里，没有放进草稿。接近的有：{names}。请改说目录中的名称。"
    return f"「{spoken}」不在当前门店{label}目录里，没有放进草稿。请改说目录中的名称。"


def _ambiguous_catalog(label: str, rows: list[InventoryItem]) -> str:
    return f"有多项{label}对得上，没有放进草稿。请改说完整名称：{_catalog_names(rows, 6)}。"


def _resolve_spoken(spoken: str, rows: list[InventoryItem]) -> tuple[InventoryItem | None, list[InventoryItem]]:
    text = (spoken or "").strip()
    if len(text) < 2:
        return None, []
    folded = text.casefold()
    exact: list[InventoryItem] = []
    partial: list[InventoryItem] = []
    for row in rows:
        labels = [(label or "").strip() for label in _controlled_labels(row)]
        if any(folded == label.casefold() for label in labels if label):
            exact.append(row)
        elif any(
            folded in label.casefold() or label.casefold() in folded
            for label in labels if len(label) >= 2
        ):
            partial.append(row)
    exact = _unique_rows(exact)
    partial = _unique_rows(partial)
    if len(exact) == 1:
        return exact[0], []
    if len(exact) > 1:
        return None, exact
    if len(partial) == 1:
        return partial[0], []
    if len(partial) > 1:
        return None, partial
    close = []
    for row in rows:
        name = (row.name or "").casefold()
        shared = 0
        for left, right in zip(folded, name):
            if left != right:
                break
            shared += 1
        if shared >= 2:
            close.append(row)
    return None, _unique_rows(close)[:6]


def _unique_rows(rows: list[InventoryItem]) -> list[InventoryItem]:
    seen = set()
    kept = []
    for row in rows:
        if row.id in seen:
            continue
        seen.add(row.id)
        kept.append(row)
    return kept


def _mentioned_rows(text: str, rows: list[InventoryItem]) -> tuple[list[InventoryItem], list[list[InventoryItem]]]:
    """按目录名称和别名在原话里找不重叠的项目。同一次出现对上多项则视为没说清。"""
    folded = (text or "").casefold()
    spans = []
    for row in rows:
        for label in _controlled_labels(row):
            needle = label.casefold()
            if len(needle) < 2:
                continue
            start = 0
            while True:
                index = folded.find(needle, start)
                if index < 0:
                    break
                spans.append((index, index + len(needle), row))
                start = index + len(needle)
    spans.sort(key=lambda item: (-(item[1] - item[0]), item[0], item[2].id))
    chosen: list[InventoryItem] = []
    occupied: list[tuple[int, int]] = []
    ambiguous: list[list[InventoryItem]] = []
    for start, end, row in spans:
        if any(not (end <= left or start >= right) for left, right in occupied):
            continue
        tied = _unique_rows([item[2] for item in spans if item[0] == start and item[1] == end])
        occupied.append((start, end))
        if len(tied) > 1:
            ambiguous.append(tied)
            continue
        if any(existing.id == row.id for existing in chosen):
            continue
        chosen.append(row)
    return chosen, ambiguous


_EXAM_CUE = re.compile(
    r"检查单|(?:开|做|加|补).{0,6}检查|化验|血常规|生化|B超|彩超|超声|X光|X线|拍片|显微镜|粪检|尿检|血检"
)
_VAGUE_EXAM = re.compile(r"还是什么|还是啥|什么的检查|其他检查|别的检查|哪个检查|什么检查|之类")
_VACCINE_CUE = re.compile(r"疫苗|接种|打苗|狂犬")
_VAGUE_VACCINE = re.compile(r"还是什么疫苗|什么疫苗|哪个疫苗|另一个疫苗|再打一个|还要打一个|还要打疫苗|其他疫苗|别的疫苗|一个疫苗")
_DEWORM_CUE = re.compile(r"驱虫")
_GROOM_EXTRA_CUE = re.compile(r"美容单|开美容|做美容")
_SALES_EXTRA_CUE = re.compile(r"商品单|卖(?:一|两|几|\d)")
_CHART_CUE = re.compile(r"主诉|诊断|医嘱|治疗计划|体格检查|写病历|新建病历|新开一份")
_RX_CUE = re.compile(r"处方|开药|开个药|开一剂药")
_CHART_PATTERNS = (
    ("chief_complaint", re.compile(r"主诉[:：是为]?([^，。；;\n]{1,80})")),
    ("diagnosis", re.compile(r"诊断[:：是为]?([^，。；;\n]{1,80})")),
    ("treatment_plan", re.compile(r"(?:治疗计划|医嘱)[:：是为]?([^，。；;\n]{1,80})")),
    ("physical_exam", re.compile(r"体格检查[:：是为]?([^，。；;\n]{1,80})")),
    ("notes", re.compile(r"备注[:：是为]?([^，。；;\n]{1,80})")),
)
_DEFERRED_CUES = {
    "followup": re.compile(r"随访|安排回访|做回访"),
    "exam_report": re.compile(r"检查报告|上传报告|报告上传|出报告|传报告|上传.{0,8}报告|报告.{0,8}上传"),
    "inpatient": re.compile(r"住院|换笼|出院"),
    "payment": re.compile(r"收款|付钱|把钱收|顺便收费"),
    "refund": re.compile(r"退款|退费"),
    "void": re.compile(r"作废"),
    "dispense": re.compile(r"发药"),
    "anesthesia_medication": re.compile(r"实际给药|开瓶"),
    "materials": re.compile(r"病例照片|上传照片|上传视频"),
}
_EXAM_REFUSAL = re.compile(
    r"(?:检查|血常规|生化|化验).{0,24}(?:不能|开不了|还不能|无法|暂不|走统一开单|请走统一开单|仍走统一开单)"
    r"|检查开单走统一开单|对话不调用那条接口|不能开检查|开不了检查|还不能开检查"
)
_SMALL_NUM = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def _small_number(token: str) -> int | None:
    text = (token or "").strip()
    if text.isdigit():
        value = int(text)
        return value if value > 0 else None
    if text in _SMALL_NUM and _SMALL_NUM[text] > 0:
        return _SMALL_NUM[text]
    return None


def _sell_price(item: InventoryItem, store: str) -> float:
    from app.services.pricing import effective_sell_price
    return _nonnegative_float(effective_sell_price(item, store))


def _vaccine_leftover(text: str, matched_name: str, rows: list[InventoryItem]) -> bool:
    if not _VAGUE_VACCINE.search(text or ""):
        return False
    scratch = text or ""
    if matched_name:
        scratch = scratch.replace(matched_name, " ", 1)
    mentioned, _tied = _mentioned_rows(scratch, rows)
    return not mentioned


def _chart_fields_from_text(text: str) -> dict[str, str]:
    found = {}
    for key, pattern in _CHART_PATTERNS:
        match = pattern.search(text or "")
        if not match:
            continue
        value = _plain(match.group(1), 500)
        if value:
            found[key] = value
    return found


_PREFIX_STOP = {"口服", "皮下", "肌注", "肌肉", "静脉", "外用", "一次", "每天", "一天", "每次", "每日"}


def _prefix_mentions(text: str, rows: list[InventoryItem]) -> list[InventoryItem]:
    """目录全名不在原话里时，用至少 3 个字的名称前缀对上，例如「阿莫西林」对「阿莫西林片」。"""
    folded = (text or "").casefold()
    hits = []
    for row in rows:
        matched = False
        for label in _controlled_labels(row):
            needle = label.casefold()
            if len(needle) >= 2 and needle in folded:
                matched = True
                break
            for size in range(len(needle), 2, -1):
                piece = needle[:size]
                if piece in _PREFIX_STOP:
                    continue
                if piece in folded:
                    matched = True
                    break
            if matched:
                break
        if matched:
            hits.append(row)
    return _unique_rows(hits)


def _recover_prescription(text: str, meds: list[InventoryItem], db: Session) -> tuple[dict | None, str]:
    if not _RX_CUE.search(text or ""):
        return None, ""
    hits, tied = _mentioned_rows(text or "", meds)
    if not hits and not tied:
        hits = _prefix_mentions(text or "", meds)
    if tied and not hits:
        names = []
        for group in tied:
            names.extend(group)
        return None, _ambiguous_catalog("药品", names)
    if len(hits) > 1:
        return None, _ambiguous_catalog("药品", hits)
    if not hits:
        if controlled_drug_match(db, text or ""):
            return None, "这句话里的药按管控药处理，对话不开处方草稿。请回系统手开。"
        return None, "处方没有生成草稿。请说明药名、途径、单次剂量、每天几次、天数和数量。没有编造用法。"
    route = ""
    for label in ("口服", "皮下", "肌注", "肌肉", "静脉", "外用"):
        if label in (text or ""):
            route = "肌注" if label == "肌肉" else label
            break
    dose_match = re.search(r"(?:一次|每次)([0-9]+|[一二两三四五六七八九十]+)(片|粒|支|ml|mL|毫克|mg)", text or "")
    times_match = re.search(r"(?:一天|每日|每天)([0-9]+|[一二两三四五六七八九十]+)次", text or "")
    duration_text = re.sub(
        r"(?:一天|每日|每天)(?:[0-9]+|[一二两三四五六七八九十]+)次",
        " ",
        text or "",
    )
    # 「呕吐一天」里的天数不是疗程。优先「三天共六片」「连用三天」这种用法。
    days_match = re.search(
        r"([0-9]+|[一二两三四五六七八九十]+)天(?=共)",
        duration_text,
    ) or re.search(
        r"(?:连用|服用|吃|用)([0-9]+|[一二两三四五六七八九十]+)天",
        duration_text,
    )
    qty_match = re.search(r"共([0-9]+|[一二两三四五六七八九十]+)(片|粒|支|ml|mL|毫克|mg)", text or "")
    if not hits or not (route and dose_match and times_match and days_match and qty_match):
        return None, (
            f"「{hits[0].name}」的处方还缺途径、单次剂量、每天几次、天数或数量，"
            "没有编造用法，也没有生成处方草稿。"
        )
    dose = _small_number(dose_match.group(1))
    times = _small_number(times_match.group(1))
    days = _small_number(days_match.group(1))
    qty = _small_number(qty_match.group(1))
    if not dose or not times or not days or not qty:
        return None, "处方里的数量没听清，没有编造用法，也没有生成处方草稿。"
    if len(hits) > 1:
        return None, _ambiguous_catalog("药品", hits)
    item = hits[0]
    return {
        "kind": "prescription",
        "items": [{
            "drug_name": item.name,
            "route": route,
            "dose_amount": dose,
            "dose_unit": dose_match.group(2),
            "times_per_day": times,
            "duration_days": str(days),
            "instructions": "",
            "quantity_num": qty,
            "quantity_unit": qty_match.group(2),
        }],
    }, ""


def _exam_visit_plan(ctx: TurnContext) -> tuple[list[dict], int | None, str]:
    """检查单跟统一开单一样必须挂未结束病历，这里不新建病历。"""
    if not ctx.opens:
        return [], None, ""
    if len(ctx.opens) == 1:
        visit = ctx.opens[0]
        return [], visit.id, f"挂到未结束病历 #{visit.id}"
    selected = None
    if ctx.session.visit_id and any(row.id == ctx.session.visit_id for row in ctx.opens):
        selected = ctx.session.visit_id
    hint = "该宠物有多份未结束病历，请先点选一份。未点选不会写入，也不会新建病历"
    if selected:
        hint = f"已从病历进入，预选病历 #{selected}。也可以改点另一份未结束病历。未点选不会写入"
    return [_visit_choice(row) for row in ctx.opens], selected, hint


def _raw_exam_rows(raw_items: Any) -> list[dict]:
    rows = []
    for row in (raw_items or [])[:12]:
        if isinstance(row, str):
            rows.append({"name": row, "quantity": 1})
        elif isinstance(row, dict):
            rows.append(row)
    return rows


def prepare_exam(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    if ctx.pet is None:
        return None, ["开检查单前请先点选一只宠物。"]
    warnings: list[str] = []
    exams = ctx.catalog.get("exams") or []
    if not exams:
        return None, ["当前门店没有可开的检查项目，没有生成检查草稿，也没有编造项目。"]
    wanted: list[tuple[InventoryItem, float]] = []
    seen = set()

    def add_item(item: InventoryItem, qty: float) -> None:
        if item.id in seen:
            return
        seen.add(item.id)
        wanted.append((item, qty))

    for row in _raw_exam_rows(raw.get("items")):
        spoken = _plain(row.get("name") or row.get("drug_name"), 120)
        if not spoken:
            continue
        matched, near = _resolve_spoken(spoken, exams)
        if matched is None:
            warnings.append(_unmatched_catalog("检查", spoken, near or exams))
            continue
        if matched.is_controlled or controlled_drug_match(ctx.db, matched.name):
            warnings.append(f"「{matched.name}」按管控药处理，没有放进检查草稿。")
            continue
        qty = row.get("quantity") or row.get("qty") or 1
        try:
            amount = _positive_float(qty or 1, f"「{matched.name}」的数量", 10000)
        except AgentDraftError as exc:
            warnings.append(exc.message)
            continue
        add_item(matched, amount)
    mentioned, tied = _mentioned_rows(ctx.doctor_text or "", exams)
    for group in tied:
        warnings.append(_ambiguous_catalog("检查", group))
    for item in mentioned:
        if item.is_controlled or controlled_drug_match(ctx.db, item.name):
            warnings.append(f"「{item.name}」按管控药处理，没有放进检查草稿。")
            continue
        add_item(item, 1)
    vague = bool(_VAGUE_EXAM.search(ctx.doctor_text or ""))
    if not wanted:
        lead = "还没确定要开哪几项检查，没有编造项目。" if vague or _EXAM_CUE.search(ctx.doctor_text or "") else "没有在检查目录里对上项目，没有编造项目。"
        warnings.append(_ask_catalog("检查", exams, lead))
    elif vague:
        warnings.append(_ask_catalog(
            "检查", exams,
            "还有没说清的检查没有放进这张草稿。请直接再说目录里的名称。",
        ))
    if not ctx.opens:
        heard = "、".join(item.name for item, _qty in wanted)
        prefix = f"已经听清要开{heard}。" if heard else ""
        return None, warnings + [
            prefix + "检查单和统一开单一样，必须挂在未结束病历上。这只宠物没有未结束病历，"
            "请先新建病历后再开检查。这次没有生成检查草稿，也没有新建病历。",
        ]
    if not wanted:
        return None, warnings
    choices, selected, visit_phrase = _exam_visit_plan(ctx)
    items = []
    for item, qty in wanted:
        price = _sell_price(item, ctx.store)
        items.append(_catalog_line(item, qty, price))
    effect = (
        f"确认后按统一开单写入一张检查单，{visit_phrase}。"
        "项目和价格来自当前门店目录。出库、未收款收费单与统一开单相同。"
        "不自动收款，不发药，不上传检查报告，不作废，也不新建病历。"
    )
    proposal = _base_proposal("exam", "检查单", effect, "确认开检查单")
    proposal["fields"] = {
        "order_date": beijing_today().isoformat(),
        "notes": _plain(raw.get("notes"), 2000),
    }
    proposal["field_specs"] = [_spec("order_date", "开单日期"), _spec("notes", "备注")]
    proposal["items"] = items
    proposal["item_specs"] = [
        _spec("name", "项目", True), _spec("quantity", "数量"), _spec("unit_price", "单价"),
        _spec("unit", "单位", True), _spec("stock_note", "库存", True),
    ]
    proposal["choices"] = choices
    proposal["visit_id"] = selected
    proposal["create_new"] = False
    _apply_quote(proposal, quote_exam(ctx.db, ctx, items, selected, visit_phrase))
    return proposal, warnings


def prepare_vaccine(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    if ctx.pet is None:
        return None, ["开疫苗前请先点选一只宠物。"]
    warnings: list[str] = []
    name = _plain(raw.get("name") or raw.get("vaccine_name"), 120)
    matched, near = _resolve_spoken(name, ctx.catalog["vaccines"]) if name else (None, [])
    if matched is None and not name:
        mentioned, _tied = _mentioned_rows(ctx.doctor_text or "", ctx.catalog["vaccines"])
        if len(mentioned) == 1:
            matched = mentioned[0]
        elif len(mentioned) > 1:
            return None, warnings + [_ambiguous_catalog("疫苗", mentioned)]
    if matched is None:
        if name:
            return None, warnings + [_unmatched_catalog("疫苗", name, near or ctx.catalog["vaccines"])]
        return None, warnings + [_ask_catalog("疫苗", ctx.catalog["vaccines"], "打疫苗需要指定当前门店目录里的名称，没有编造疫苗。")]
    if matched.is_controlled or controlled_drug_match(ctx.db, matched.name):
        return None, [f"「{matched.name}」按管控药处理，对话不开疫苗。"]
    spoken_type = _plain(raw.get("vaccine_type"), 40)
    vaccine_type = parse_code("vaccine_type", spoken_type) if spoken_type else ""
    if not vaccine_type:
        vaccine_type = vaccine_type_from_name(matched.name or "")
    if vaccine_type not in _VACCINE_TYPES:
        vaccine_type = "other"
    price = _nonnegative_float(matched.sell_price if raw.get("unit_price") in (None, "") else raw.get("unit_price"))
    is_free = bool(raw.get("is_free"))
    proposal = _base_proposal("vaccine", "疫苗", "", "确认开疫苗")
    proposal["fields"] = {
        "item_id": matched.id, "item_name": matched.name,
        "vet_name": _pick_vet(ctx, str(raw.get("vet_name") or ""), warnings),
        "order_date": beijing_today().isoformat(),
        "vaccine_type": vaccine_type,
        "dose_number": str(max(1, int(_nonnegative_float(raw.get("dose_number") or 1) or 1))),
        "next_due_date": "",
        "batch_no": _plain(raw.get("batch_no"), 80),
        "notes": _plain(raw.get("notes"), 2000),
        "is_free": "是" if is_free else "否",
        "unit_price": price,
        "stock_note": f"将出库 1{matched.unit or ''}",
    }
    proposal["field_specs"] = [
        _spec("item_name", "疫苗", True), _spec("vet_name", "医生"), _spec("order_date", "接种日期"),
        _spec("vaccine_type", "类型"), _spec("dose_number", "针次"), _spec("next_due_date", "下次日期"),
        _spec("batch_no", "批号"), _spec("unit_price", "单价"), _spec("is_free", "免费"),
        _spec("stock_note", "库存", True), _spec("notes", "备注"),
    ]
    _apply_quote(proposal, quote_vaccine(ctx.db, proposal["fields"]))
    if _vaccine_leftover(ctx.doctor_text or "", matched.name or "", ctx.catalog["vaccines"]):
        warnings.append(_ask_catalog(
            "疫苗", ctx.catalog["vaccines"],
            "还有没说清的疫苗没有另开。请再说一个目录里的名称，没有编造疫苗。",
        ))
    return proposal, warnings


def prepare_deworming(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    if ctx.pet is None:
        return None, ["开驱虫前请先点选一只宠物。"]
    warnings: list[str] = []
    name = _plain(raw.get("name") or raw.get("product_name"), 120)
    matched, near = _resolve_spoken(name, ctx.catalog["deworm"]) if name else (None, [])
    if matched is None and not name:
        mentioned, tied = _mentioned_rows(ctx.doctor_text or "", ctx.catalog["deworm"])
        if tied and not mentioned:
            return None, warnings + [_ambiguous_catalog("驱虫", tied[0])]
        if len(mentioned) == 1:
            matched = mentioned[0]
        elif len(mentioned) > 1:
            return None, warnings + [_ambiguous_catalog("驱虫", mentioned)]
    if matched is None:
        if name:
            return None, warnings + [_unmatched_catalog("驱虫", name, near or ctx.catalog["deworm"])]
        return None, warnings + [_ask_catalog("驱虫", ctx.catalog["deworm"], "驱虫需要指定当前门店目录里的名称，没有编造驱虫药。")]
    if matched.is_controlled or controlled_drug_match(ctx.db, matched.name):
        return None, [f"「{matched.name}」按管控药处理，对话不开驱虫。"]
    spoken_type = _plain(raw.get("deworm_type"), 40)
    deworm_type = parse_code("deworm_type", spoken_type) if spoken_type else "external"
    if deworm_type not in _DEWORM_TYPES:
        deworm_type = "external"
    qty = _positive_float(raw.get("quantity") or 1, "驱虫数量", 10000)
    price = _nonnegative_float(matched.sell_price if raw.get("unit_price") in (None, "") else raw.get("unit_price"))
    weight = raw.get("weight_kg")
    proposal = _base_proposal("deworming", "驱虫", "", "确认开驱虫")
    proposal["fields"] = {
        "item_id": matched.id, "item_name": matched.name,
        "vet_name": _pick_vet(ctx, str(raw.get("vet_name") or ""), warnings),
        "order_date": beijing_today().isoformat(),
        "deworm_type": deworm_type,
        "weight_kg": "" if weight in (None, "") else str(_nonnegative_float(weight)),
        "dose": _plain(raw.get("dose"), 80),
        "quantity": qty,
        "unit_price": price,
        "next_due_date": "",
        "batch_no": _plain(raw.get("batch_no"), 80),
        "notes": _plain(raw.get("notes"), 2000),
        "stock_note": "",
    }
    proposal["field_specs"] = [
        _spec("item_name", "驱虫药", True), _spec("vet_name", "医生"), _spec("order_date", "日期"),
        _spec("deworm_type", "类型"), _spec("weight_kg", "体重公斤"), _spec("dose", "剂量说明"),
        _spec("quantity", "数量"), _spec("unit_price", "单价"), _spec("next_due_date", "下次日期"),
        _spec("batch_no", "批号"), _spec("stock_note", "库存", True), _spec("notes", "备注"),
    ]
    _apply_quote(proposal, quote_deworming(ctx.db, proposal["fields"]))
    return proposal, warnings


_WASH_ALIASES = ("洗澡", "洗护", "洗个澡", "洗浴", "洗澡服务", "洗")
_GROOM_ALIASES = ("美容造型", "造型")
_TNR_ALIASES = ("tnr手术安排", "tnr手术", "tnr", "绝育放归")
_SERVICE_ALIASES = {
    "疫苗": "疫苗/驱虫",
    "驱虫": "疫苗/驱虫",
    "打疫苗": "疫苗/驱虫",
    "接种": "疫苗/驱虫",
    "绝育": "绝育手术",
    "骨科": "骨科手术",
    "软组织": "软组织手术",
    "眼科": "眼科手术",
    "神经外科": "神经外科手术",
}
_CN_DIGIT = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
    "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CLOCK_RE = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
_SPOKEN_CLOCK_RE = re.compile(
    r"(凌晨|早上|清晨|上午|中午|下午|傍晚|晚上|今晚)?"
    r"([0-2]?\d|十[一二三]?|[一二两三四五六七八九])"
    r"(?:点|时|:)"
    r"(半|[0-5]?\d)?"
    r"分?"
)
_DATE_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_DATE_MD_RE = re.compile(r"(\d{1,2})月(\d{1,2})日")
_TIME_STRIP_RE = re.compile(
    r"(?:凌晨|早上|清晨|上午|中午|下午|傍晚|晚上|今晚)?"
    r"(?:[01]?\d|2[0-3]|十[一二三]?|[一二两三四五六七八九])"
    r"(?:点|时|:)"
    r"(?:半|[0-5]\d)?"
    r"分?"
)
_BOOKING_FLUFF_RE = re.compile(r"预约|帮我|一下|想要|想|要|给|请|的|做|帮|开一张|另外")


def _cn_hour(token: str) -> int | None:
    text = (token or "").strip()
    if text.isdigit():
        value = int(text)
        return value if 0 <= value <= 23 else None
    if text in _CN_DIGIT:
        return _CN_DIGIT[text]
    if text == "十":
        return 10
    if text.startswith("十") and len(text) == 2 and text[1] in _CN_DIGIT:
        return 10 + _CN_DIGIT[text[1]]
    if "十" in text:
        left, right = text.split("十", 1)
        if left in _CN_DIGIT and (right == "" or right in _CN_DIGIT):
            return _CN_DIGIT[left] * 10 + (_CN_DIGIT[right] if right else 0)
    return None


def _apply_day_period(period: str, hour: int, minute: int) -> str | None:
    if period in {"下午", "傍晚", "晚上", "今晚"} and hour < 12:
        hour += 12
    elif period in {"凌晨", "早上", "清晨", "上午"} and hour == 12:
        hour = 0
    elif period == "中午" and hour < 11:
        hour += 12
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def _clocks_in(text: str) -> list[str]:
    found: list[str] = []
    for match in _CLOCK_RE.finditer(text or ""):
        found.append(f"{int(match.group(1)):02d}:{int(match.group(2)):02d}")
    for match in _SPOKEN_CLOCK_RE.finditer(text or ""):
        raw = match.group(0)
        if ":" in raw and _CLOCK_RE.search(raw):
            continue
        hour = _cn_hour(match.group(2) or "")
        if hour is None:
            continue
        period = match.group(1) or ""
        minute_token = match.group(3) or ""
        if minute_token == "半":
            minute = 30
        elif minute_token.isdigit():
            minute = int(minute_token)
        else:
            minute = 0
        if not period and ":" not in raw and hour < 13:
            continue
        clock = _apply_day_period(period, hour, minute)
        if clock:
            found.append(clock)
    unique: list[str] = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique


def _one_clock(text: str) -> str:
    clocks = _clocks_in(text)
    if len(clocks) == 1:
        return clocks[0]
    return ""


def _dates_in(text: str) -> list[str]:
    today = beijing_today()
    found: list[str] = []
    raw = text or ""
    if "大后天" in raw:
        found.append((today + timedelta(days=3)).isoformat())
        raw = raw.replace("大后天", " ")
    if "后天" in raw:
        found.append((today + timedelta(days=2)).isoformat())
    if "明天" in raw:
        found.append((today + timedelta(days=1)).isoformat())
    if "今天" in raw or "今日" in raw:
        found.append(today.isoformat())
    for token in _DATE_ISO_RE.findall(text or ""):
        try:
            datetime.strptime(token, "%Y-%m-%d")
        except ValueError:
            continue
        found.append(token)
    for month, day in _DATE_MD_RE.findall(text or ""):
        try:
            found.append(datetime(today.year, int(month), int(day)).date().isoformat())
        except ValueError:
            continue
    unique: list[str] = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique


def _one_date(text: str) -> str:
    dates = _dates_in(text)
    if len(dates) == 1:
        return dates[0]
    return ""


def _bounded_phrase(needle: str, text: str) -> bool:
    if not needle or not text:
        return False
    start = 0
    while True:
        index = text.find(needle, start)
        if index < 0:
            return False
        before = text[index - 1] if index else ""
        after = text[index + len(needle)] if index + len(needle) < len(text) else ""
        if before and re.match(r"[\u4e00-\u9fffA-Za-z0-9]", before):
            start = index + 1
            continue
        if after and re.match(r"[\u4e00-\u9fffA-Za-z0-9]", after):
            start = index + 1
            continue
        return True


def _calendar_entries() -> list[dict[str, Any]]:
    from app.main import _appointment_catalog

    rows = []
    for category in _appointment_catalog().get("categories") or []:
        cat_value = str(category.get("value") or "")
        for service in category.get("services") or []:
            name = str(service.get("name") or "").strip()
            if not name:
                continue
            kind = cat_value
            if name.endswith("洗护"):
                kind = "washcare"
            elif name.endswith("造型"):
                kind = "grooming"
            rows.append({
                "category": kind,
                "name": name,
                "duration": int(service.get("duration_minutes") or 30),
            })
    return rows


def _appointment_service_names() -> list[str]:
    return [row["name"] for row in _calendar_entries()]


def _service_needles() -> list[str]:
    names = _appointment_service_names()
    aliases = list(_WASH_ALIASES) + list(_GROOM_ALIASES) + list(_TNR_ALIASES) + list(_SERVICE_ALIASES)
    return sorted({item for item in names + aliases if item}, key=len, reverse=True)


def _strip_booking_text(text: str) -> str:
    cleaned = _TIME_STRIP_RE.sub(" ", text or "")
    cleaned = _DATE_ISO_RE.sub(" ", cleaned)
    cleaned = _DATE_MD_RE.sub(" ", cleaned)
    cleaned = re.sub(r"大后天|后天|明天|今天|今日", " ", cleaned)
    cleaned = _BOOKING_FLUFF_RE.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _extract_service_candidates(text: str) -> list[str]:
    cleaned = _strip_booking_text(text)
    if not cleaned:
        return []
    hits = []
    scratch = cleaned
    folded = {needle.casefold(): needle for needle in _service_needles()}
    for needle in _service_needles():
        if _bounded_phrase(needle, scratch) or _bounded_phrase(needle.casefold(), scratch.casefold()):
            hits.append(folded.get(needle.casefold(), needle))
            scratch = re.sub(re.escape(needle), " ", scratch, flags=re.IGNORECASE)
    if hits:
        unique = []
        for item in hits:
            if item not in unique:
                unique.append(item)
        return unique
    return [cleaned] if cleaned else []


def _species_mark(pet: Pet | None) -> str:
    species = ((pet.species if pet else "") or "").strip().lower()
    return {"cat": "猫", "dog": "犬"}.get(species, "")


def match_calendar_service(spoken: str, pet: Pet | None) -> tuple[dict | None, str]:
    """按日历目录唯一对应预约项目。对不上就说明原因，不编造。"""
    text = re.sub(r"\s+", "", (spoken or "").strip())
    if not text:
        return None, "请说明要预约的项目。没有编造服务，也没有生成预约卡片。"
    entries = _calendar_entries()
    by_name = {row["name"]: row for row in entries}
    folded = text.casefold()
    exact = next((row for row in entries if row["name"].casefold() == folded), None)
    if exact is not None:
        return _beauty_species_gate(exact, pet)
    if folded in {item.casefold() for item in _WASH_ALIASES}:
        return _beauty_alias("洗护", pet)
    if folded in {item.casefold() for item in _GROOM_ALIASES}:
        return _beauty_alias("造型", pet)
    if folded in {item.casefold() for item in _TNR_ALIASES}:
        target = by_name.get("TNR 手术安排")
        if target:
            return dict(target), ""
        return {"category": "tnr", "name": "TNR 手术安排", "duration": 60}, ""
    alias_name = _SERVICE_ALIASES.get(text)
    if alias_name and alias_name in by_name:
        return dict(by_name[alias_name]), ""
    prefixes = [row for row in entries if row["name"].startswith(text) and len(text) >= 2]
    if len(prefixes) == 1:
        return _beauty_species_gate(prefixes[0], pet)
    if len(prefixes) > 1:
        return None, f"「{text}」对应到多项日历预约，没有生成预约卡片。请说得更具体。"
    return None, f"「{text}」对不上日历里的预约项目，没有生成预约卡片。请改说日历中的项目，例如洗澡、体检或绝育手术。"


def _beauty_alias(kind: str, pet: Pet | None) -> tuple[dict | None, str]:
    mark = _species_mark(pet)
    if mark not in {"猫", "犬"}:
        return None, "宠物档案不是猫或犬，没法在日历里对应洗护或造型，没有生成预约卡片。"
    name = f"{mark}{kind}"
    duration = 60 if mark == "猫" else 90
    category = "washcare" if kind == "洗护" else "grooming"
    return {"category": category, "name": name, "duration": duration}, ""


def _beauty_species_gate(entry: dict, pet: Pet | None) -> tuple[dict | None, str]:
    name = entry["name"]
    if name not in {"猫洗护", "猫造型", "犬洗护", "犬造型"}:
        return dict(entry), ""
    mark = _species_mark(pet)
    if mark not in {"猫", "犬"}:
        return None, "宠物档案不是猫或犬，没法在日历里对应洗护或造型，没有生成预约卡片。"
    if not name.startswith(mark):
        return None, f"该宠物档案为{mark}，请选择{mark}洗护或{mark}造型。没有生成预约卡片。"
    category = "grooming" if name.endswith("造型") else "washcare"
    duration = 60 if mark == "猫" else 90
    return {"category": category, "name": name, "duration": duration}, ""


def _appointment_store(ctx: TurnContext, raw: dict) -> tuple[str, str]:
    from app.main import _STORE_FULL_TO_SHORT, _STORE_SHORT_TO_FULL

    if ctx.store:
        full = _STORE_SHORT_TO_FULL.get(ctx.store, ctx.store)
        return full, _STORE_FULL_TO_SHORT.get(full, ctx.store)
    blob = f"{_plain(raw.get('store'), 80)} {ctx.doctor_text or ''}"
    found = []
    for short, full in _STORE_SHORT_TO_FULL.items():
        if short in blob or full in blob:
            found.append(full)
    unique = []
    for item in found:
        if item not in unique:
            unique.append(item)
    if len(unique) == 1:
        full = unique[0]
        return full, _STORE_FULL_TO_SHORT.get(full, full)
    return "", ""


def _resolve_appointment_parts(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    if ctx.customer is None:
        return None, ["预约前请先锁定客户。"]
    if ctx.pet is None:
        return None, ["预约前请先点选一只宠物。"]
    spoken = _plain(raw.get("service") or raw.get("service_name"), 120)
    if not spoken:
        candidates = _extract_service_candidates(ctx.doctor_text or "")
        if len(candidates) > 1:
            return None, ["这句话里有多项预约项目，没有生成预约卡片。请只说一个。"]
        spoken = candidates[0] if candidates else ""
    matched, reason = match_calendar_service(spoken, ctx.pet)
    if matched is None:
        return None, [reason]
    explicit_date = _plain(raw.get("appointment_date") or raw.get("date"), 40)
    explicit_time = _plain(raw.get("appointment_time") or raw.get("time"), 40)
    appointment_date = _one_date(explicit_date) if explicit_date else _one_date(ctx.doctor_text or "")
    appointment_time = _one_clock(explicit_time) if explicit_time else _one_clock(ctx.doctor_text or "")
    if explicit_date and not appointment_date:
        return None, ["预约日期没听清。请说今天、明天或具体日期，没有编造日期，也没有生成预约卡片。"]
    if explicit_time and not appointment_time:
        return None, ["预约时间没听清。请说下午6点这样的具体时刻，没有编造时间，也没有生成预约卡片。"]
    if not appointment_date:
        return None, ["请补充预约日期。没有编造日期，也没有生成预约卡片。"]
    if not appointment_time:
        return None, ["请补充预约时间。没有编造时间，也没有生成预约卡片。"]
    full_store, short_store = _appointment_store(ctx, raw)
    if not full_store:
        return None, ["请说明预约门店（东环店或横岗店）。没有生成预约卡片。"]
    duration = matched["duration"]
    raw_duration = raw.get("duration_minutes")
    if raw_duration not in (None, ""):
        try:
            duration = int(raw_duration)
        except (TypeError, ValueError):
            duration = matched["duration"]
    return {
        "category": matched["category"],
        "category_label": display_label("appointment_category", matched["category"]),
        "service_name": matched["name"],
        "appointment_date": appointment_date,
        "appointment_time": appointment_time,
        "duration_minutes": duration,
        "store": full_store,
        "store_label": short_store,
        "notes": _plain(raw.get("notes"), 2000),
        "customer_name": ctx.customer.name or "未命名客户",
        "pet_name": ctx.pet.name or "未命名宠物",
    }, []


def _appointment_effect(parts: dict) -> str:
    return (
        f"确认后按日历预约写入：{parts['customer_name']}，{parts['pet_name']}，"
        f"{parts['store_label']}，{parts['appointment_date']} {parts['appointment_time']}，"
        f"{parts['service_name']}，{parts['duration_minutes']}分钟。"
        "只占时间段，不开美容单或商品单，不生成收费单，不扣库存，不自动收款。"
    )


def prepare_appointment(ctx: TurnContext, raw: dict) -> tuple[dict | None, list[str]]:
    parts, warnings = _resolve_appointment_parts(ctx, raw if isinstance(raw, dict) else {})
    if parts is None:
        return None, warnings
    proposal = _base_proposal("appointment", "新建预约", _appointment_effect(parts), "确认预约")
    proposal["fields"] = {
        "customer_name": parts["customer_name"],
        "pet_name": parts["pet_name"],
        "store": parts["store"],
        "store_label": parts["store_label"],
        "category": parts["category"],
        "category_label": parts["category_label"],
        "service_name": parts["service_name"],
        "appointment_date": parts["appointment_date"],
        "appointment_time": parts["appointment_time"],
        "duration_minutes": str(parts["duration_minutes"]),
        "notes": parts["notes"],
    }
    proposal["field_specs"] = [
        _spec("customer_name", "客户", True),
        _spec("pet_name", "宠物", True),
        _spec("store_label", "门店", True),
        _spec("category_label", "类型", True),
        _spec("service_name", "项目", True),
        _spec("appointment_date", "日期"),
        _spec("appointment_time", "时间"),
        _spec("duration_minutes", "时长分钟"),
        _spec("notes", "备注"),
    ]
    return proposal, warnings


PREPARERS = {
    "visit_chart": prepare_visit_chart,
    "prescription": prepare_prescription,
    "exam": prepare_exam,
    "anesthesia_order": prepare_anesthesia_order,
    "anesthesia_monitor": prepare_anesthesia_monitor,
    "grooming": prepare_grooming,
    "sales": prepare_sales,
    "vaccine": prepare_vaccine,
    "deworming": prepare_deworming,
    "appointment": prepare_appointment,
}


_LOOKUP_KINDS = frozenset({"lookup", "lookup_context"})


def _is_lookup_kind(kind: str) -> bool:
    return (kind or "") in _LOOKUP_KINDS


def _history_for_model(rows: list[StaffAgentMessage]) -> list[dict[str, str]]:
    # 查找原文只在未锁定时给人点选，锁定后不再送进模型，避免尾号被当成下一句病情。
    usable = [row for row in rows if not _is_lookup_kind(row.proposal_kind or "")]
    history = []
    for row in usable[-12:]:
        if row.role not in {"user", "assistant"}:
            continue
        content = _plain(row.content, 1500)
        if content:
            history.append({"role": row.role, "content": content})
        if row.proposal_kind and row.proposal_status == "pending":
            history.append({"role": "assistant", "content": f"（页面上有一份尚未确认的{row.proposal_kind}草稿）"})
    return history


def _append_unique(reply: str, line: str) -> str:
    text = (line or "").strip()
    if not text or text in (reply or ""):
        return reply or ""
    return f"{reply}\n{text}".strip() if reply else text


def _asks_for_booking(staff_text: str, drafts: list[dict], model_reply: str) -> bool:
    for row in drafts:
        if isinstance(row, dict) and str(row.get("kind") or "").strip() == "appointment":
            return True
    if _BOOKING_TEXT.search(staff_text or ""):
        return True
    return bool(_APPOINTMENT_CLAIM.search(model_reply or ""))


def _drop_matching_sentences(text: str, pattern: re.Pattern) -> str:
    parts = re.split(r"(?<=[。！？\n])", text or "")
    kept = [part for part in parts if part and not pattern.search(part)]
    return "".join(kept).strip()


def _drop_appointment_claims(text: str) -> str:
    return _drop_matching_sentences(text, _APPOINTMENT_CLAIM)


def _drop_calendar_deferral(text: str) -> str:
    return _drop_matching_sentences(text, _CALENDAR_DEFERRAL)


def settle_turn_reply(
    model_reply: str,
    proposals: list[dict],
    warnings: list[str],
    *,
    staff_text: str,
    drafts: list[dict],
    grooming_unmatched: bool,
    allow_grooming_claim: bool = False,
) -> str:
    """没有真正落卡的草稿，不能对员工说卡片已经备好。

    预约卡已经生成时，可以告诉员工草稿在下方。没生成卡时，不说草稿已备好，也不再把员工支去日历。
    美容项目对不上目录时，要说明没生成草稿，并请对方使用店内真实名称。
    """
    raw_reply = model_reply or ""
    booking = _asks_for_booking(staff_text, drafts, raw_reply)
    has_grooming = any(row.get("kind") == "grooming" for row in proposals)
    has_appointment = any(row.get("kind") == "appointment" for row in proposals)
    claimed = bool(_CARD_CLAIM.search(raw_reply))
    if has_grooming:
        grooming_unmatched = False
    elif grooming_unmatched or (
        allow_grooming_claim and not has_appointment and (
            _GROOMING_CLAIM.search(raw_reply) or (_GROOMING_REQUEST.search(staff_text or "") and claimed)
        )
    ):
        grooming_unmatched = True

    def with_warnings(reply: str) -> str:
        for warning in warnings:
            if warning:
                reply = _append_unique(reply, warning)
        return reply

    if proposals:
        reply = _plain(raw_reply, 2000)
        reply = _drop_matching_sentences(reply, _EXAM_REFUSAL)
        reply = _drop_calendar_deferral(reply) if has_appointment else _drop_appointment_claims(reply)
        if booking and not has_appointment:
            reply = _drop_calendar_deferral(reply)
        if not reply:
            reply = "草稿已整理，请在页面上核对后再确认。"
        if grooming_unmatched:
            reply = _append_unique(reply, _GROOMING_MISS)
        return _append_unique(with_warnings(reply), _CONFIRM_SUFFIX)

    lines: list[str] = []
    if grooming_unmatched:
        lines.append(_GROOMING_MISS)
    for warning in warnings:
        if not warning:
            continue
        if any(warning in line or line in warning for line in lines):
            continue
        lines.append(warning)
    if booking or grooming_unmatched or claimed:
        lines.append(_NO_CARD)
    honest = "" if claimed else _plain(raw_reply, 2000)
    honest = _drop_matching_sentences(honest, _EXAM_REFUSAL)
    if booking or claimed:
        honest = _drop_appointment_claims(honest)
    if booking:
        honest = _drop_calendar_deferral(honest)
    if honest:
        reply = honest
        for line in lines:
            reply = _append_unique(reply, line)
        return reply
    if lines:
        return "\n".join(lines)
    return _NO_CARD


def _normalize_drafts(data: dict) -> list[dict]:
    drafts = data.get("drafts")
    if not isinstance(drafts, list):
        drafts = []
    if isinstance(data.get("visit_draft"), dict):
        drafts.append({"kind": "visit_chart", **data["visit_draft"]})
    if isinstance(data.get("prescription_draft"), dict):
        drafts.append({"kind": "prescription", **data["prescription_draft"]})
    cleaned = []
    for row in drafts:
        if isinstance(row, dict) and row.get("kind"):
            cleaned.append(row)
    return cleaned[:6]


def _kind_present(drafts: list[dict], kind: str) -> bool:
    return any(str(row.get("kind") or "").strip() == kind for row in drafts if isinstance(row, dict))


def supplement_omitted(ctx: TurnContext, drafts: list[dict]) -> tuple[list[dict], list[str]]:
    """模型漏掉的在办事项仍要出草稿或追问。延期事项只追加说明，不盖住别的草稿。"""
    text = ctx.doctor_text or ""
    extra: list[dict] = []
    notes: list[str] = []
    exams = ctx.catalog.get("exams") or []
    vaccines = ctx.catalog.get("vaccines") or []
    deworm = ctx.catalog.get("deworm") or []
    grooming = ctx.catalog.get("grooming") or []
    goods = ctx.catalog.get("goods") or []

    exam_hits, _exam_tied = _mentioned_rows(text, exams)
    if not _kind_present(drafts, "exam") and (_EXAM_CUE.search(text) or exam_hits):
        extra.append({"kind": "exam", "items": [{"name": row.name, "quantity": 1} for row in exam_hits]})

    vaccine_hits, _vaccine_tied = _mentioned_rows(text, vaccines)
    if not _kind_present(drafts, "vaccine") and (_VACCINE_CUE.search(text) or vaccine_hits):
        if len(vaccine_hits) == 1:
            extra.append({"kind": "vaccine", "name": vaccine_hits[0].name})
        elif len(vaccine_hits) > 1:
            notes.append(_ambiguous_catalog("疫苗", vaccine_hits))
        else:
            extra.append({"kind": "vaccine", "name": ""})

    deworm_hits, _deworm_tied = _mentioned_rows(text, deworm)
    if not _kind_present(drafts, "deworming") and (_DEWORM_CUE.search(text) or deworm_hits):
        if len(deworm_hits) == 1:
            extra.append({"kind": "deworming", "name": deworm_hits[0].name})
        elif len(deworm_hits) > 1:
            notes.append(_ambiguous_catalog("驱虫", deworm_hits))
        elif _DEWORM_CUE.search(text):
            extra.append({"kind": "deworming", "name": ""})

    grooming_hits, _groom_tied = _mentioned_rows(text, grooming)
    if not _kind_present(drafts, "grooming") and (_GROOM_EXTRA_CUE.search(text) or grooming_hits):
        extra.append({
            "kind": "grooming",
            "items": [{"name": row.name, "quantity": 1} for row in grooming_hits],
        })

    goods_hits, _goods_tied = _mentioned_rows(text, goods)
    if not _kind_present(drafts, "sales") and (_SALES_EXTRA_CUE.search(text) or goods_hits):
        if goods_hits:
            extra.append({"kind": "sales", "items": [{"name": row.name, "quantity": 1} for row in goods_hits]})
        elif _SALES_EXTRA_CUE.search(text):
            notes.append(_ask_catalog("商品", goods, "商品没有说清名称，没有生成商品草稿。"))

    if not _kind_present(drafts, "prescription") and _RX_CUE.search(text):
        draft, warning = _recover_prescription(text, ctx.catalog.get("medications") or [], ctx.db)
        if draft:
            extra.append(draft)
        elif warning:
            notes.append(warning)

    if not _kind_present(drafts, "visit_chart") and _CHART_CUE.search(text):
        fields = _chart_fields_from_text(text)
        if fields:
            extra.append({"kind": "visit_chart", **fields})
        elif re.search(r"写病历|新建病历|新开一份", text):
            notes.append("病历没有听清主诉、体格检查、诊断或治疗计划，没有生成病历草稿，也没有编造内容。")

    for kind, pattern in _DEFERRED_CUES.items():
        if kind not in _DEFERRED:
            continue
        if pattern.search(text):
            notes.append(_DEFERRED[kind])
    return extra, notes


async def draft_turn(db: Session, ctx: TurnContext, history: list[StaffAgentMessage]) -> dict[str, Any]:
    from app.services.report_llm import generate_json_object, report_llm_configured, report_text_client_model

    if not report_llm_configured():
        raise AgentDraftError("服务器尚未配置整理模型，本次没有写入任何单据。", 503)
    client, model, _provider, is_reasoner = report_text_client_model()
    pet = ctx.pet
    opens = [{"id": row.id, "date": row.visit_date or "", "diagnosis": _plain(row.diagnosis or row.chief_complaint, 80)} for row in ctx.opens]
    payload = {
        "locked": {
            "customer_name": ctx.customer.name or "",
            "pet_name": pet.name if pet else "",
            "species": _species_label(pet.species or "") if pet else "",
            "breed": pet.breed if pet else "",
            "open_visits": opens,
        },
        "today_beijing": beijing_today().isoformat(),
        "timezone": "Asia/Shanghai",
        "appointment_services": _appointment_service_names(),
        "catalog_names": {
            "grooming": _names_for_prompt(ctx.catalog["grooming"]),
            "goods": _names_for_prompt(ctx.catalog["goods"]),
            "vaccines": _names_for_prompt(ctx.catalog["vaccines"]),
            "deworming": _names_for_prompt(ctx.catalog["deworm"]),
            "exams": _names_for_prompt(ctx.catalog.get("exams") or []),
            "anesthesia": _names_for_prompt(ctx.catalog["anesthesia"]),
            "groomers": ctx.catalog["groomers"][:20],
            "vets": ctx.catalog["vets"][:20],
        },
        "allowed_kinds": list(PREPARERS),
        "history": _history_for_model(history),
        "staff_message": _plain(ctx.doctor_text, 4000),
    }
    data, _raw, error = await generate_json_object(
        client=client, model=model,
        messages=[
            {"role": "system", "content": STAFF_AGENT_SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        temperature=0.1,
        max_tokens=8000 if is_reasoner else 3200,
        task="staff_agent",
    )
    if data is None:
        raise AgentDraftError(f"{error or '模型没有生成可用草稿'}。没有任何单据被写入。", 502)
    drafts = _normalize_drafts(data)
    extra_drafts, extra_warnings = supplement_omitted(ctx, drafts)
    # 模型漏掉的在办事项排在前面，避免整句被「还不能办」占满后把能开的卡挤掉。
    combined = []
    seen_kinds = set()
    for row in extra_drafts + drafts:
        kind = str(row.get("kind") or "").strip()
        if not kind or kind in seen_kinds:
            continue
        seen_kinds.add(kind)
        combined.append(row)
    drafts = combined[:6]
    proposals = []
    warnings: list[str] = list(extra_warnings)
    grooming_dropped = False
    saw_appointment = False
    for raw in drafts:
        kind = str(raw.get("kind") or "").strip()
        if kind == "appointment":
            saw_appointment = True
        if kind in _DEFERRED:
            warnings.append(_DEFERRED[kind])
            continue
        preparer = PREPARERS.get(kind)
        if preparer is None:
            warnings.append(f"「{kind}」这一期还不能在对话里办理。")
            continue
        proposal, extra = preparer(ctx, raw)
        warnings.extend(extra)
        if proposal:
            proposals.append(proposal)
        elif kind == "grooming" and ctx.pet is not None:
            grooming_dropped = True
    has_appointment = any(row.get("kind") == "appointment" for row in proposals)
    if (
        not has_appointment
        and not saw_appointment
        and _BOOKING_TEXT.search(ctx.doctor_text or "")
    ):
        proposal, extra = prepare_appointment(ctx, {})
        warnings.extend(extra)
        if proposal:
            proposals.append(proposal)
    grooming_unmatched = grooming_dropped and not any(row.get("kind") == "grooming" for row in proposals)
    reply = settle_turn_reply(
        str(data.get("reply") or ""),
        proposals,
        warnings,
        staff_text=ctx.doctor_text or "",
        drafts=drafts,
        grooming_unmatched=grooming_unmatched,
        allow_grooming_claim=ctx.pet is not None,
    )
    return {"reply": reply, "proposals": proposals}


def recent_messages(db: Session, session: StaffAgentSession) -> list[StaffAgentMessage]:
    return db.query(StaffAgentMessage).filter(
        StaffAgentMessage.session_id == session.id,
    ).order_by(StaffAgentMessage.id.asc()).all()


def _touch(session: StaffAgentSession) -> None:
    session.updated_at = stored_now()


def ensure_session(db: Session, username: str) -> StaffAgentSession:
    row = db.query(StaffAgentSession).filter(
        StaffAgentSession.created_by == username[:80],
        StaffAgentSession.status == "open",
    ).order_by(StaffAgentSession.id.desc()).first()
    if row:
        return row
    now = stored_now()
    row = StaffAgentSession(
        status="open", created_by=username[:80], created_at=now, updated_at=now,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def clear_conversation(db: Session, username: str) -> StaffAgentSession:
    """结束当前员工名下的开放对话，再开一段空白会话。

    旧消息留在已关闭的会话上备查，不删行。待确认草稿改为放弃，不写入正式单据。
    同一账号若意外留有多段 open，一并关闭，避免清空后又露出旧线程。其他员工不动。
    没有开放会话时仍返回一段空的新会话。
    """
    owner = (username or "")[:80]
    rows = db.query(StaffAgentSession).filter(
        StaffAgentSession.created_by == owner,
        StaffAgentSession.status == "open",
    ).all()
    for row in rows:
        dismiss_pending(db, row)
        row.customer_id = None
        row.pet_id = None
        row.visit_id = None
        row.locked_customer_id = None
        row.locked_pet_id = None
        row.locked_at = None
        row.locked_by = ""
        row.status = "closed"
        _touch(row)
    if rows:
        db.commit()
    return ensure_session(db, owner)


def _add_message(db, session, *, role, content, proposal_kind="", proposal_status="", proposal=None) -> StaffAgentMessage:
    row = StaffAgentMessage(
        session_id=session.id, role=role, content=_plain(content, 4000),
        proposal_kind=proposal_kind, proposal_status=proposal_status,
        proposal_json=json.dumps(proposal, ensure_ascii=False) if proposal else "",
        created_at=stored_now(),
    )
    db.add(row)
    _touch(session)
    return row


def dismiss_pending(db: Session, session: StaffAgentSession) -> None:
    rows = db.query(StaffAgentMessage).filter(
        StaffAgentMessage.session_id == session.id,
        StaffAgentMessage.proposal_status == "pending",
        StaffAgentMessage.proposal_kind.notin_(tuple(_LOOKUP_KINDS)),
    ).all()
    for row in rows:
        row.proposal_status = "dismissed"


def _lock_notice(customer: Customer, pet: Pet | None) -> str:
    if pet is not None:
        name = (pet.name or "").strip() or "未命名"
        breed = (pet.breed or "").strip()
        label = f"{name} · {breed}" if breed else name
        return f"已锁定 {label}"
    return f"已锁定 {(customer.name or '').strip() or '未命名客户'}"


def _mark_lookup_context(row: StaffAgentMessage) -> None:
    row.proposal_kind = "lookup_context"
    row.proposal_status = "retired"


def _is_plain_bubble(row: StaffAgentMessage) -> bool:
    return not (row.proposal_kind or "") and not (row.proposal_status or "")


def _retire_plain_predecessors(rows: list[StaffAgentMessage], index: int) -> None:
    """旧查找没有 lookup_context 标记。候选卡前面紧挨的两句是当次检索，一并收起。"""
    cursor = index - 1
    if cursor < 0:
        return
    previous = rows[cursor]
    if _is_plain_bubble(previous) and (previous.role or "") == "assistant":
        _mark_lookup_context(previous)
        cursor -= 1
    if cursor < 0:
        return
    earlier = rows[cursor]
    if _is_plain_bubble(earlier) and (earlier.role or "") == "user":
        _mark_lookup_context(earlier)


_LEGACY_LOOKUP_REPLIES = frozenset({
    "找到以下客户。请在页面上点选锁定，系统不会自动猜中。",
    "没有找到匹配的客户。这次不会新建客户，请换电话尾号、宠物名或品种再试。",
})


def _retire_search_turns(db: Session, session: StaffAgentSession) -> int:
    """收起本段仍展示的查找。不删行，换客户或重新打开也不会把候选列表翻出来。"""
    rows = db.query(StaffAgentMessage).filter(
        StaffAgentMessage.session_id == session.id,
    ).order_by(StaffAgentMessage.id.asc()).all()
    retired = 0
    for index, row in enumerate(rows):
        kind = row.proposal_kind or ""
        status = row.proposal_status or ""
        if kind == "lookup" and status == "shown":
            row.proposal_status = "retired"
            retired += 1
            _retire_plain_predecessors(rows, index)
        elif kind == "lookup_context" and status == "shown":
            row.proposal_status = "retired"
            retired += 1
    for index, row in enumerate(rows):
        if not _is_plain_bubble(row) or (row.role or "") != "assistant":
            continue
        if (row.content or "") not in _LEGACY_LOOKUP_REPLIES:
            continue
        _mark_lookup_context(row)
        retired += 1
        if index <= 0:
            continue
        earlier = rows[index - 1]
        if _is_plain_bubble(earlier) and (earlier.role or "") == "user":
            _mark_lookup_context(earlier)
            retired += 1
    return retired


def _visible_thread_row(row: StaffAgentMessage) -> bool:
    return not (_is_lookup_kind(row.proposal_kind or "") and (row.proposal_status or "") == "retired")


def lock_customer(db, session, customer: Customer, pet: Pet | None, actor: str, opens: list[Visit], chosen_visit: Visit | None) -> None:
    was_locked = session.locked_at is not None and bool(session.locked_customer_id)
    previous_customer = session.locked_customer_id
    previous_pet = session.locked_pet_id
    dismiss_pending(db, session)
    now = stored_now()
    session.customer_id = customer.id
    session.pet_id = pet.id if pet else None
    session.locked_customer_id = customer.id
    session.locked_pet_id = pet.id if pet else None
    session.locked_at = now
    session.locked_by = actor[:80]
    if chosen_visit is not None:
        session.visit_id = chosen_visit.id
    elif pet is not None and len(opens) == 1:
        session.visit_id = opens[0].id
    else:
        session.visit_id = None
    retired = _retire_search_turns(db, session)
    pet_id = pet.id if pet else None
    target_changed = (not was_locked) or previous_customer != customer.id or previous_pet != pet_id
    if retired or target_changed:
        _add_message(db, session, role="assistant", content=_lock_notice(customer, pet))
    _touch(session)
    db.commit()


def unlock_customer(db, session) -> None:
    dismiss_pending(db, session)
    session.customer_id = None
    session.pet_id = None
    session.visit_id = None
    session.locked_customer_id = None
    session.locked_pet_id = None
    session.locked_at = None
    session.locked_by = ""
    _touch(session)
    db.commit()


def require_locked(session: StaffAgentSession) -> None:
    if session.locked_at is None or not session.locked_customer_id:
        raise AgentDraftError("请先在页面上点选并锁定客户", 400)


def record_lookup(db, session, text: str, reply: str, candidates: list[dict]) -> None:
    _add_message(
        db, session, role="user", content=text,
        proposal_kind="lookup_context", proposal_status="shown",
    )
    _add_message(
        db, session, role="assistant", content=reply,
        proposal_kind="lookup_context", proposal_status="shown",
    )
    if candidates:
        _add_message(
            db, session, role="assistant", content="",
            proposal_kind="lookup", proposal_status="shown",
            proposal={"kind": "lookup", "title": "请点选客户", "candidates": candidates, "confirm_label": ""},
        )
    db.commit()


def record_turn(db, session, text: str, reply: str, proposals: list[dict]) -> None:
    _add_message(db, session, role="user", content=text)
    _add_message(db, session, role="assistant", content=reply)
    for proposal in proposals:
        _add_message(
            db, session, role="assistant", content="",
            proposal_kind=proposal["kind"], proposal_status="pending", proposal=proposal,
        )
    db.commit()


def record_model_failure(db, session, text: str, message: str) -> None:
    _add_message(db, session, role="user", content=text)
    _add_message(db, session, role="assistant", content=message)
    db.commit()


def record_confirmation_refusal(db, session, text: str) -> None:
    _add_message(db, session, role="user", content=text)
    _add_message(
        db, session, role="assistant",
        content="对话里回复确认不会锁定客户，也不会写入单据。请点页面上的核对按钮。",
    )
    db.commit()


def _proposal(row: StaffAgentMessage) -> dict[str, Any]:
    if not row.proposal_json:
        return {}
    try:
        data = json.loads(row.proposal_json)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _public_proposal(row: StaffAgentMessage) -> dict[str, Any] | None:
    if not row.proposal_kind or row.proposal_kind == "lookup_context":
        return None
    payload = _proposal(row)
    if row.proposal_kind == "lookup":
        if (row.proposal_status or "") == "retired":
            return None
        return {
            "kind": "lookup", "title": "请点选客户", "status": row.proposal_status or "shown",
            "candidates": payload.get("candidates") or [], "confirm_label": "",
        }
    raw_fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
    field_specs = payload.get("field_specs") or []
    proposal = {
        "kind": row.proposal_kind,
        "title": payload.get("title") or row.proposal_kind,
        "status": row.proposal_status or "pending",
        "effect": payload.get("effect") or "",
        "confirm_label": payload.get("confirm_label") or "确认",
        "fields": present_card_fields(row.proposal_kind, raw_fields, field_specs),
        "field_specs": field_specs,
        "items": payload.get("items") if isinstance(payload.get("items"), list) else [],
        "item_specs": payload.get("item_specs") or [],
        "choices": payload.get("choices") or [],
        "visit_id": payload.get("visit_id"),
        "create_new": bool(payload.get("create_new")),
        "result_id": row.result_ref_id,
    }
    return proposal


def public_message(row: StaffAgentMessage) -> dict[str, Any]:
    return {
        "id": row.id,
        "role": row.role or "assistant",
        "content": row.content or "",
        "created_at": format_beijing(row.created_at) if row.created_at else "",
        "proposal": _public_proposal(row),
    }


def _identity(db, session, store: str) -> dict[str, Any]:
    customer = db.get(Customer, session.locked_customer_id) if session.locked_customer_id else None
    pet = db.get(Pet, session.locked_pet_id) if session.locked_pet_id else None
    pets = []
    if customer is not None:
        pets_q = db.query(Pet).filter(Pet.customer_id == customer.id)
        if store:
            pets_q = pets_q.filter(or_(Pet.store == store, Pet.store == "", Pet.store == None))  # noqa: E711
        pets = [{
            "id": row.id, "name": row.name or "未命名",
            "species": _species_label(row.species or ""),
            "breed": row.breed or "",
            "selected": bool(pet and row.id == pet.id),
        } for row in pets_q.order_by(Pet.id.asc()).all()]
    visit = db.get(Visit, session.visit_id) if session.visit_id else None
    open_count = len(open_visits_for_pet(db, pet, store)) if pet is not None else 0
    return {
        "locked": bool(session.locked_at and customer),
        "customer_id": customer.id if customer else None,
        "customer_name": (customer.name if customer else "") or "",
        "phone_masked": mask_phone(customer.phone or "") if customer else "",
        "pet_id": pet.id if pet else None,
        "pet_name": pet.name if pet else "",
        "pet_species": _species_label(pet.species or "") if pet else "",
        "pet_breed": pet.breed if pet else "",
        "pet_gender": _gender_label(pet.gender or "") if pet else "",
        "pets": pets,
        "visit_id": visit.id if visit and (visit.status or "") != "closed" else None,
        "visit_status_label": display_label("visit_status", visit.status, blank="", unknown="未标明") if visit else "",
        "open_visit_count": open_count,
    }


def _candidate_card(db, customer: Customer, pets: list[Pet]) -> dict[str, Any]:
    return {
        "customer_id": customer.id,
        "customer_name": customer.name or "未命名客户",
        "phone_masked": mask_phone(customer.phone or ""),
        "pets": [{
            "id": pet.id, "name": pet.name or "未命名",
            "species": _species_label(pet.species or ""),
            "breed": pet.breed or "",
        } for pet in pets],
    }


def build_state(db, session, user, *, llm_configured: bool, speech_configured: bool, focus=None, notice: str = "") -> dict[str, Any]:
    store = (getattr(user, "store", "") or "").strip()
    messages = db.query(StaffAgentMessage).filter(
        StaffAgentMessage.session_id == session.id,
    ).order_by(StaffAgentMessage.id.asc()).all()
    visible = [row for row in messages if _visible_thread_row(row)][-80:]
    identity = _identity(db, session, store)
    return {
        "ok": True,
        "llm_configured": llm_configured,
        "speech_configured": speech_configured,
        "locked": identity["locked"],
        "can_chart": can_chart(user),
        "notice": notice,
        "focus": focus,
        "identity": identity,
        "hint": "锁定客户后直接说要办的事。病历、处方、检查、麻醉、美容、商品、疫苗、驱虫、预约会各自给出草稿，点确认才写入。同一句话里能办的都会分开列出。",
        "messages": [public_message(row) for row in visible],
    }


def _message_for_confirm(db, session, message_id: int) -> tuple[StaffAgentMessage, dict]:
    row = db.get(StaffAgentMessage, message_id)
    if row is None or row.session_id != session.id or not row.proposal_kind or _is_lookup_kind(row.proposal_kind):
        raise AgentDraftError("找不到这份待确认草稿", 404)
    if row.proposal_status == "dismissed":
        raise AgentDraftError("这份草稿已经放弃", 400)
    return row, _proposal(row)


def _pick_visit(ctx: TurnContext, proposal: dict, requested_id: int) -> tuple[str, Visit | None]:
    if proposal.get("create_new"):
        return "create", None
    opens = ctx.opens
    if requested_id:
        match = next((row for row in opens if row.id == int(requested_id)), None)
        if match is None:
            raise AgentDraftError("所选病历不是该宠物未结束的病历", 400)
        return "use", match
    stored = int(proposal.get("visit_id") or 0)
    if stored:
        match = next((row for row in opens if row.id == stored), None)
        if match is not None:
            return "use", match
    if len(opens) == 1:
        return "use", opens[0]
    if not opens:
        return "none", None
    raise AgentDraftError("该宠物有多份未结束病历，请先在草稿里点选一份", 400)


def _edited_fields(proposal: dict, incoming: dict) -> dict:
    fields = dict(proposal.get("fields") or {})
    if isinstance(incoming, dict):
        for spec in proposal.get("field_specs") or []:
            key = spec.get("key")
            if key and not spec.get("readonly") and key in incoming:
                fields[key] = incoming.get(key)
            elif key and spec.get("readonly"):
                fields[key] = (proposal.get("fields") or {}).get(key)
    return fields


def _edited_items(proposal: dict, incoming: Any) -> list[dict]:
    stored = [row for row in (proposal.get("items") or []) if isinstance(row, dict)]
    if not isinstance(incoming, list):
        return stored
    if len(incoming) != len(stored):
        raise AgentDraftError("草稿里的项目数量变了，请放弃后重新说一遍")
    editable = {spec.get("key") for spec in (proposal.get("item_specs") or []) if spec.get("key") and not spec.get("readonly")}
    merged = []
    for src, edit in zip(stored, incoming):
        if not isinstance(edit, dict):
            raise AgentDraftError("项目格式不正确")
        row = dict(src)
        for key in editable:
            if key in edit:
                row[key] = edit.get(key)
        row["item_id"] = src.get("item_id")
        merged.append(row)
    return merged


def _audit(db, action: str, username: str, detail: dict) -> None:
    db.add(AuditLog(action=action, actor=username[:80], detail=json.dumps(detail, ensure_ascii=False)))


def _times_label(times: float) -> str:
    if abs(times - round(times)) < 1e-9:
        return f"一天{int(round(times))}次"
    return f"一天{times:g}次"


def _outbound_note(item: InventoryItem, qty: float) -> tuple[str, float]:
    note, billed = _stock_note(item, qty)
    if item.single_use_pack and abs(billed - qty) > 1e-6:
        note = f"将出库 {_trim_num(billed)}{item.unit or ''}（录入 {_trim_num(qty)}，整瓶计费向上取整）"
    return note, billed


def _invoice_sentence(creates: bool, *, standalone: bool = False) -> str:
    if not creates:
        return "按当前金额不生成收费单。不自动收款。"
    if standalone:
        return "将生成一张未关联病历的未收款收费单。不自动收款。"
    return "将生成未收款收费单。不自动收款。"


def _join_lines(lines: list[dict]) -> str:
    return "；".join(f"{line['name']}：{line['stock_note']}" for line in lines)


def quote_grooming(db: Session, items: list[dict]) -> dict[str, Any]:
    lines = []
    total = 0.0
    for row in items:
        item = db.get(InventoryItem, int(row.get("item_id") or 0))
        if item is None:
            raise AgentDraftError("有美容项目已经不存在")
        qty = _positive_float(row.get("quantity") or 1, f"「{item.name}」的数量", 10000)
        price = _nonnegative_float(row.get("unit_price"))
        note, billed = _outbound_note(item, qty)
        subtotal = round(qty * price, 2)
        total += subtotal
        lines.append({
            "name": item.name or "", "quantity": qty, "deduct_qty": billed,
            "stock_note": note, "unit_price": price, "subtotal": subtotal,
        })
    creates = total > 0
    effect = "确认后按员工端美容开单写入，状态为有效。" + _join_lines(lines) + "。" + _invoice_sentence(creates)
    return {"effect": effect, "lines": lines, "creates_invoice": creates}


def quote_sales(db: Session, items: list[dict], customer_id: int) -> dict[str, Any]:
    from app.main import _apply_internal_pricing, _apply_single_use_pack_billing

    built = []
    originals = []
    for row in items:
        item = db.get(InventoryItem, int(row.get("item_id") or 0))
        if item is None or not item.is_active or item.category not in {"product", "consumable"}:
            raise AgentDraftError("有商品不存在、已停用或不属于商品单范围")
        if item.is_controlled:
            raise AgentDraftError(f"「{item.name}」是管控药，不能从商品单出库")
        qty = _positive_float(row.get("quantity") or 1, f"「{item.name}」的数量", 10000)
        price = _nonnegative_float(row.get("unit_price"))
        built.append({
            "item_id": item.id, "item_name": item.name, "quantity": qty,
            "unit_price": price, "subtotal": round(price * qty, 2),
        })
        originals.append((item, qty))
    _apply_single_use_pack_billing(db, built)
    _apply_internal_pricing(db, built, customer_id)
    total = round(sum(float(row["subtotal"] or 0) for row in built), 2)
    lines = []
    for (item, qty), priced in zip(originals, built):
        note, billed = _outbound_note(item, qty)
        lines.append({
            "name": item.name or "", "quantity": qty, "deduct_qty": billed,
            "stock_note": note, "unit_price": priced["unit_price"], "subtotal": priced["subtotal"],
        })
    creates = total > 0
    effect = (
        "确认后按桌面销售单写入，状态为待处理，不挂病历。"
        + _join_lines(lines) + "。"
        + _invoice_sentence(creates, standalone=True)
        + "服务不扣库存，整瓶计费向上取整，员工内购改成进价。"
    )
    return {"effect": effect, "lines": lines, "creates_invoice": creates}


def quote_vaccine(db: Session, fields: dict) -> dict[str, Any]:
    item = db.get(InventoryItem, int(fields.get("item_id") or 0))
    if item is None:
        raise AgentDraftError("疫苗已经不存在")
    note, billed = _outbound_note(item, 1.0)
    is_free = str(fields.get("is_free") or "") in {"是", "true", "1", "yes"}
    price = _nonnegative_float(fields.get("unit_price"))
    creates = (not is_free) and price > 0
    line = {
        "name": item.name or "", "quantity": 1.0, "deduct_qty": billed,
        "stock_note": note, "unit_price": 0 if is_free else price, "subtotal": price if creates else 0,
    }
    effect = (
        f"确认后按员工端疫苗开单写入接种记录。{item.name}：{note}。"
        "数量固定按 1 出库，再按整瓶规则取整。"
        + _invoice_sentence(creates)
    )
    return {"effect": effect, "lines": [line], "creates_invoice": creates}


def quote_deworming(db: Session, fields: dict) -> dict[str, Any]:
    item = db.get(InventoryItem, int(fields.get("item_id") or 0))
    if item is None:
        raise AgentDraftError("驱虫药已经不存在")
    qty = _positive_float(fields.get("quantity") or 1, "驱虫数量", 10000)
    note, billed = _outbound_note(item, qty)
    price = _nonnegative_float(fields.get("unit_price"))
    subtotal = round(qty * price, 2)
    creates = subtotal > 0
    line = {
        "name": item.name or "", "quantity": qty, "deduct_qty": billed,
        "stock_note": note, "unit_price": price, "subtotal": subtotal,
    }
    effect = (
        f"确认后按员工端驱虫开单写入记录。{item.name}：{note}。体重沿用页面必填。"
        + _invoice_sentence(creates)
    )
    return {"effect": effect, "lines": [line], "creates_invoice": creates}


def _appointment_payload(ctx: TurnContext, fields: dict) -> dict:
    spoken = _plain(fields.get("service_name"), 120)
    matched, reason = match_calendar_service(spoken, ctx.pet)
    if matched is None:
        raise AgentDraftError(reason or "预约项目对不上日历，没有写入。")
    if ctx.customer is None or ctx.pet is None:
        raise AgentDraftError("请先点选客户和宠物")
    duration = fields.get("duration_minutes") or matched["duration"]
    return {
        "customer_id": ctx.customer.id,
        "pet_id": ctx.pet.id,
        "category": matched["category"],
        "service_name": matched["name"],
        "store": _plain(fields.get("store"), 120),
        "appointment_date": _plain(fields.get("appointment_date"), 20),
        "appointment_time": _plain(fields.get("appointment_time"), 20),
        "duration_minutes": str(duration or matched["duration"]),
        "notes": _plain(fields.get("notes"), 2000),
    }


def _calendar_error(exc) -> AgentDraftError:
    from fastapi import HTTPException

    if isinstance(exc, AgentDraftError):
        return exc
    if isinstance(exc, HTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else "预约没有写入"
        return AgentDraftError(detail, exc.status_code)
    raise exc


def quote_appointment(db, ctx: TurnContext, fields: dict) -> dict[str, Any]:
    from app.main import _staff_prepare_appointment_write

    payload = _appointment_payload(ctx, fields)
    try:
        checked, _customer, _pet, _related = _staff_prepare_appointment_write(db, ctx.user, payload)
    except Exception as exc:
        converted = _calendar_error(exc)
        if isinstance(exc, AgentDraftError):
            raise
        raise converted
    parts = {
        "customer_name": ctx.customer.name or "",
        "pet_name": ctx.pet.name or "",
        "store_label": _plain(fields.get("store_label"), 40) or _plain(fields.get("store"), 40),
        "appointment_date": checked["appointment_date"],
        "appointment_time": checked["appointment_time"],
        "service_name": checked["service_name"],
        "duration_minutes": checked["duration_minutes"],
    }
    return {"effect": _appointment_effect(parts), "lines": [], "creates_invoice": False}


def _exam_visit_phrase(ctx: TurnContext, requested_visit: int, fallback: str = "") -> str:
    chosen = int(requested_visit or 0)
    if chosen:
        match = next((row for row in ctx.opens if row.id == chosen), None)
        if match is not None:
            return f"挂到未结束病历 #{match.id}"
    if len(ctx.opens) == 1:
        return f"挂到未结束病历 #{ctx.opens[0].id}"
    if not ctx.opens:
        return "没有可挂的未结束病历"
    if fallback:
        return fallback
    return "请先点选未结束病历。未点选不会写入，也不会新建病历"


def quote_exam(db: Session, ctx: TurnContext, items: list[dict], requested_visit: int = 0, fallback: str = "") -> dict[str, Any]:
    if not items:
        raise AgentDraftError("请至少保留一项检查")
    built = []
    originals = []
    for row in items:
        item = db.get(InventoryItem, int(row.get("item_id") or 0))
        if item is None or not item.is_active or not is_exam_catalog_item(item):
            raise AgentDraftError("有检查项目已经不存在、已停用或不属于检查目录")
        if ctx.store and (item.store or "") not in ("", ctx.store):
            raise AgentDraftError("有检查项目不属于当前门店")
        if item.is_controlled or controlled_drug_match(db, item.name):
            raise AgentDraftError(f"「{item.name}」按管控药处理，对话不开检查单")
        qty = _positive_float(row.get("quantity") or 1, f"「{item.name}」的数量", 10000)
        price = _nonnegative_float(row.get("unit_price"))
        built.append({
            "item_id": item.id, "name": item.name or "", "qty": qty,
            "unit": item.unit or "", "unit_price": price,
            "subtotal": round(qty * price, 2), "notes": "",
        })
        originals.append((item, qty, price))
    from app.main import _apply_internal_pricing, _apply_single_use_pack_billing
    _apply_single_use_pack_billing(db, built)
    _apply_internal_pricing(db, built, ctx.customer.id if ctx.customer else 0)
    lines = []
    total = 0.0
    for (item, qty, price), priced in zip(originals, built):
        note, billed = _outbound_note(item, qty)
        subtotal = round(float(priced.get("subtotal") or 0), 2)
        total += subtotal
        lines.append({
            "name": item.name or "", "quantity": qty, "deduct_qty": billed,
            "stock_note": note, "unit_price": price, "subtotal": subtotal,
        })
    creates = round(total, 2) > 0
    phrase = _exam_visit_phrase(ctx, requested_visit, fallback)
    money = "将同步到该病历的未收款收费单。" if creates else "按当前金额，这些检查不会进入收费单。"
    effect = (
        f"确认后按统一开单写入一张检查单，{phrase}。"
        f"项目：{'、'.join(line['name'] for line in lines)}。"
        + _join_lines(lines) + "。"
        + money
        + "不自动收款，不发药，不上传检查报告，不作废，也不新建病历。"
    )
    return {"effect": effect, "lines": lines, "creates_invoice": creates}


def quote_proposal(
    db, ctx: TurnContext, kind: str, fields: dict, items: list[dict], proposal: dict,
    requested_visit: int = 0,
) -> dict[str, Any]:
    if kind == "grooming":
        return quote_grooming(db, items)
    if kind == "sales":
        return quote_sales(db, items, ctx.customer.id if ctx.customer else 0)
    if kind == "vaccine":
        return quote_vaccine(db, fields)
    if kind == "deworming":
        return quote_deworming(db, fields)
    if kind == "appointment":
        return quote_appointment(db, ctx, fields)
    if kind == "exam":
        stored_visit = int(proposal.get("visit_id") or 0)
        return quote_exam(db, ctx, items, requested_visit or stored_visit)
    return {"effect": proposal.get("effect") or "", "lines": [], "creates_invoice": False}


def _apply_quote(proposal: dict, quote: dict) -> None:
    proposal["effect"] = quote["effect"]
    lines = quote.get("lines") or []
    items = proposal.get("items") or []
    if items and lines and len(items) == len(lines):
        for row, line in zip(items, lines):
            row["stock_note"] = line["stock_note"]
            row["deduct_qty"] = line["deduct_qty"]
    if lines and isinstance(proposal.get("fields"), dict) and "stock_note" in proposal["fields"]:
        proposal["fields"]["stock_note"] = lines[0]["stock_note"]


def _payload_parts(proposal: dict, payload: dict) -> tuple[dict, list[dict], int]:
    fields = _edited_fields(proposal, (payload or {}).get("fields") if isinstance(payload, dict) else {})
    items = _edited_items(proposal, (payload or {}).get("items") if isinstance(payload, dict) else None)
    requested_visit = int((payload or {}).get("visit_id") or 0)
    return fields, items, requested_visit


def preview_proposal(db, ctx: TurnContext, message_id: int, payload: dict) -> dict[str, Any]:
    """按当前字段和数量重算出库说明。不落库。"""
    require_locked(ctx.session)
    row, proposal = _message_for_confirm(db, ctx.session, message_id)
    if row.proposal_status == "confirmed":
        raise AgentDraftError("这份草稿已经写入", 400)
    fields, items, requested_visit = _payload_parts(proposal, payload or {})
    quote = quote_proposal(db, ctx, row.proposal_kind, fields, items, proposal, requested_visit)
    return {
        "ok": True, "wrote": False, "effect": quote["effect"], "lines": quote["lines"],
        "creates_invoice": quote["creates_invoice"],
    }


def confirm_proposal(db, ctx: TurnContext, message_id: int, payload: dict) -> dict[str, Any]:
    require_locked(ctx.session)
    if ctx.customer is None:
        raise AgentDraftError("锁定的客户已经不存在", 400)
    row, proposal = _message_for_confirm(db, ctx.session, message_id)
    if row.proposal_status == "confirmed" and row.result_ref_id:
        return {"ok": True, "message": "这份草稿已经写入", "result_id": row.result_ref_id, "already": True}
    kind = row.proposal_kind
    if kind in _CHART_KINDS and not can_chart(ctx.user):
        raise AgentDraftError("仅医生账号可以写入病历和处方草稿", 403)
    if kind in {"visit_chart", "prescription", "exam", "anesthesia_order", "anesthesia_monitor", "grooming", "vaccine", "deworming", "appointment"} and ctx.pet is None:
        raise AgentDraftError("请先点选一只宠物", 400)
    fields, items, requested_visit = _payload_parts(proposal, payload or {})
    quote = quote_proposal(db, ctx, kind, fields, items, proposal, requested_visit)
    _apply_quote({"items": items, "fields": fields, "effect": proposal.get("effect")}, quote)
    proposal["effect"] = quote["effect"]
    if items and quote["lines"] and len(items) == len(quote["lines"]):
        proposal["items"] = items
    if isinstance(proposal.get("fields"), dict) and quote["lines"] and "stock_note" in proposal["fields"]:
        proposal["fields"]["stock_note"] = quote["lines"][0]["stock_note"]
        fields["stock_note"] = quote["lines"][0]["stock_note"]
    handler = _CONFIRMERS.get(kind)
    if handler is None:
        raise AgentDraftError("这一种单据这一期还不能确认写入", 400)
    result = handler(db, ctx, proposal, fields, items, requested_visit)
    row.proposal_status = "confirmed"
    row.result_ref_id = result.get("result_id")
    row.proposal_json = json.dumps(proposal, ensure_ascii=False)
    _touch(ctx.session)
    _audit(db, f"staff_miniapp_agent_confirm_{kind}", ctx.username, {
        "session_id": ctx.session.id, "message_id": row.id,
        "customer_id": ctx.customer.id, "pet_id": ctx.pet.id if ctx.pet else None,
        "result_id": result.get("result_id"), "kind": kind,
    })
    db.commit()
    if kind == "appointment" and result.get("appointment_id"):
        try:
            from app.services.wechat_subscribe import notify_appointment_event
            booked = db.get(Appointment, result["appointment_id"])
            if booked is not None:
                notify_appointment_event(db, booked, "confirmed")
        except Exception:
            logger.warning("[staff_agent] appointment notify failed", exc_info=True)
    result.update({
        "ok": True, "already": False, "wrote": True,
        "effect": quote["effect"], "lines": quote["lines"],
        "creates_invoice": quote["creates_invoice"],
    })
    return result


def _confirm_visit(db, ctx, proposal, fields, items, requested_visit) -> dict:
    mode, visit = _pick_visit(ctx, proposal, requested_visit)
    cleaned = {field: _plain(fields.get(field)) for field in VISIT_FIELDS}
    cleaned["visit_type"] = parse_code("visit_type", cleaned["visit_type"]) or "outpatient"
    cleaned["visit_date"] = _date_or_today(cleaned["visit_date"])
    cleaned["follow_up_at"] = _optional_date(cleaned["follow_up_at"])
    if not cleaned["vet_name"]:
        cleaned["vet_name"] = ctx.actor
    if mode == "create" or (mode == "none"):
        visit = Visit(
            customer_id=ctx.customer.id, pet_id=ctx.pet.id,
            visit_date=cleaned["visit_date"], visit_type=cleaned["visit_type"] or "outpatient",
            chief_complaint=cleaned["chief_complaint"], physical_exam=cleaned["physical_exam"],
            diagnosis=cleaned["diagnosis"], treatment_plan=cleaned["treatment_plan"],
            notes=cleaned["notes"], follow_up_note=cleaned["follow_up_note"],
            follow_up_at=cleaned["follow_up_at"], vet_name=cleaned["vet_name"][:80],
            store=(ctx.pet.store or ctx.store or "")[:40],
            status="open", created_by=ctx.username, created_at=stored_now(),
        )
        db.add(visit)
        db.flush()
        ctx.session.visit_id = visit.id
        created = True
    else:
        if visit is None or (visit.status or "") == "closed":
            raise AgentDraftError("只能写入未结束病历", 403)
        if visit.pet_id != ctx.pet.id or visit.customer_id != ctx.customer.id:
            raise AgentDraftError("这份病历不属于当前锁定的客户和宠物", 409)
        for field in VISIT_TEXT_FIELDS + ("follow_up_at", "vet_name", "visit_type", "visit_date"):
            setattr(visit, field, cleaned[field] if field != "vet_name" else cleaned[field][:80])
        ctx.session.visit_id = visit.id
        created = False
    proposal["fields"] = cleaned
    return {
        "message": "已新建门诊病历" if created else "病历已更新",
        "result_id": visit.id, "created_visit": created, "visit_id": visit.id,
    }


def _confirm_prescription(db, ctx, proposal, fields, items, requested_visit) -> dict:
    cleaned = clean_prescription_items(db, items)
    mode, visit = _pick_visit(ctx, {**proposal, "create_new": False}, requested_visit)
    visit_id = visit.id if mode == "use" and visit is not None else None
    presc = Prescription(
        visit_id=visit_id, customer_id=ctx.customer.id, pet_id=ctx.pet.id,
        prescribed_date=beijing_today().isoformat(), vet_name=ctx.actor,
        status="draft", total_amount=0.0, package_price=0.0,
        notes=_plain(fields.get("notes"), 2000), created_by=ctx.username, created_at=stored_now(),
    )
    db.add(presc)
    db.flush()
    for item in cleaned:
        quantity = _trim_num(item["quantity_num"])
        if item["quantity_unit"]:
            quantity = f"{quantity}{item['quantity_unit']}"
        db.add(PrescriptionItem(
            prescription_id=presc.id, item_id=None, drug_name=item["drug_name"],
            drug_type=item["route"], dose_amount=item["dose_amount"], dose_unit=item["dose_unit"],
            times_per_day=item["times_per_day"], duration_days=item["duration_days"],
            instructions=item["instructions"], quantity_num=item["quantity_num"],
            quantity=quantity[:40], item_unit=item["quantity_unit"],
            dosage=f"{_trim_num(item['dose_amount'])}{item['dose_unit']}"[:80],
            frequency=_times_label(item["times_per_day"])[:80], unit_price=0.0, subtotal=0.0,
        ))
    proposal["items"] = cleaned
    return {
        "message": "处方草稿已保存。尚未绑库存、扣库存或生成收费单。",
        "result_id": presc.id, "prescription_id": presc.id, "status": "draft",
    }


def _confirm_anesthesia_order(db, ctx, proposal, fields, items, requested_visit) -> dict:
    vet = _plain(fields.get("vet_name"), 80)
    if vet not in set(ctx.catalog["vets"]):
        raise AgentDraftError("麻醉医师必须是当前门店在职医生")
    if not items:
        raise AgentDraftError("请至少保留一项麻醉药品")
    cleaned = []
    for row in items:
        name = _plain(row.get("drug_name"), 120)
        if not name:
            continue
        matched = _match_named(name, ctx.catalog["anesthesia"])
        qty = _positive_float(row.get("total_qty") or 1, f"「{name}」的数量", 10000)
        price = _nonnegative_float(row.get("unit_price"))
        cleaned.append({
            "item_id": matched.id if matched else None,
            "drug_name": (matched.name if matched else name)[:120],
            "route": _plain(row.get("route") or "IV", 20) or "IV",
            "concentration": _plain(row.get("concentration"), 40),
            "dose_amount": _nonnegative_float(row.get("dose_amount")),
            "dose_unit": _plain(row.get("dose_unit") or "mg", 20) or "mg",
            "total_qty": qty,
            "total_unit": _plain(row.get("total_unit"), 20),
            "unit_price": price,
            "subtotal": round(price * qty, 2),
            "is_service": bool(matched and matched.is_service),
            "note": _plain(row.get("note"), 200),
        })
    if not cleaned:
        raise AgentDraftError("请至少保留一项麻醉药品")
    mode, visit = _pick_visit(ctx, {**proposal, "create_new": False}, requested_visit)
    visit_id = visit.id if mode == "use" and visit is not None else None
    order = AnesthesiaOrder(
        visit_id=visit_id, customer_id=ctx.customer.id, pet_id=ctx.pet.id,
        anesth_date=_date_or_today(str(fields.get("anesth_date") or "")),
        asa_grade=_plain(fields.get("asa_grade"), 10), vet_name=vet, cosigner="",
        start_time=_plain(fields.get("start_time"), 10), end_time=_plain(fields.get("end_time"), 10),
        recovery="", status="issued", inventory_mode="monitor",
        total_amount=round(sum(row["subtotal"] for row in cleaned), 2),
        store=(ctx.pet.store or ctx.store or "")[:40],
        notes=_plain(fields.get("notes"), 4000), created_by=ctx.username, created_at=stored_now(),
    )
    db.add(order)
    db.flush()
    for row in cleaned:
        db.add(AnesthesiaOrderItem(order_id=order.id, **row))
    db.flush()
    if visit_id:
        from app.main import _sync_visit_invoice
        _sync_visit_invoice(db, visit_id, ctx.username)
    proposal["items"] = cleaned
    return {
        "message": "麻醉单已开具。未扣库存，未发药。" + ("已同步该病历的未收款收费单。" if visit_id else "未挂病历，未生成收费单。"),
        "result_id": order.id, "anesthesia_order_id": order.id, "status": "issued",
    }


def _confirm_monitor(db, ctx, proposal, fields, items, requested_visit) -> dict:
    mode, visit = _pick_visit(ctx, {**proposal, "create_new": False}, requested_visit)
    if mode != "use" or visit is None:
        raise AgentDraftError("麻醉监护必须挂在一份未结束病历上。请先确认新建病历，或点选已有病历。")
    from app.main import _staff_start_anesthesia_monitor
    payload = {
        "procedure": _plain(fields.get("procedure"), 200),
        "anesthetist": _plain(fields.get("anesthetist"), 80) or ctx.actor,
        "surgeon": _plain(fields.get("surgeon"), 80),
        "asa_grade": _plain(fields.get("asa_grade"), 10),
        "agent": _plain(fields.get("agent"), 80),
        "weight_kg": _nonnegative_float(fields.get("weight_kg") or 0),
    }
    sheet, reused = _staff_start_anesthesia_monitor(db, ctx.user, visit, ctx.pet, payload, commit=False)
    ctx.session.visit_id = visit.id
    return {
        "message": "已沿用进行中的麻醉监护，没有新建第二张。" if reused else "已开启麻醉监护。只写了表头，没有开瓶或给药。",
        "result_id": sheet.id, "monitor_id": sheet.id, "reused": reused,
    }


def _confirm_grooming(db, ctx, proposal, fields, items, requested_visit) -> dict:
    from app.main import _staff_save_grooming_order
    groomer = _plain(fields.get("groomer_name"), 80)
    if groomer not in set(ctx.catalog["groomers"]):
        raise AgentDraftError("主操作人必须选择当前门店在职的助理、美容师或合伙人")
    payload_items = []
    for row in items:
        payload_items.append({
            "item_id": row.get("item_id"),
            "quantity": row.get("quantity"),
            "unit_price": row.get("unit_price"),
            "notes": "",
        })
    saved = _staff_save_grooming_order(db, ctx.user, ctx.pet, {
        "order_date": _date_or_today(str(fields.get("order_date") or "")),
        "groomer_name": groomer,
        "assistant_name": _plain(fields.get("assistant_name"), 80),
        "skin_condition": _plain(fields.get("skin_condition"), 200),
        "behavior_note": _plain(fields.get("behavior_note"), 200),
        "notes": _plain(fields.get("notes"), 4000),
        "items": payload_items,
    }, commit=False)
    return {
        "message": "美容单已开立，未自动收款。",
        "result_id": saved["grooming_id"], "grooming_id": saved["grooming_id"],
        "invoice_id": saved.get("invoice_id") or 0,
    }


def _confirm_sales(db, ctx, proposal, fields, items, requested_visit) -> dict:
    from app.main import (
        _apply_internal_pricing, _apply_single_use_pack_billing, _deduct_inventory, _sync_sales_order_invoice,
    )
    if not items:
        raise AgentDraftError("请至少保留一项商品")
    built = []
    for row in items:
        item = db.get(InventoryItem, int(row.get("item_id") or 0))
        if item is None or not item.is_active or item.category not in {"product", "consumable"}:
            raise AgentDraftError("有商品不存在、已停用或不属于商品单范围")
        if ctx.store and item.store not in ("", ctx.store):
            raise AgentDraftError("有商品不属于当前门店")
        if item.is_controlled or controlled_drug_match(db, item.name):
            raise AgentDraftError(f"「{item.name}」是管控药，不能从商品单出库")
        qty = _positive_float(row.get("quantity"), f"「{item.name}」的数量", 10000)
        price = _nonnegative_float(row.get("unit_price"))
        built.append({
            "item_id": item.id, "item_name": item.name, "item_type": "product",
            "unit_price": price, "quantity": qty, "subtotal": round(price * qty, 2), "notes": "",
        })
    _apply_single_use_pack_billing(db, built)
    _apply_internal_pricing(db, built, ctx.customer.id)
    total = round(sum(row["subtotal"] for row in built), 2)
    order = SalesOrder(
        customer_id=ctx.customer.id, visit_id=None, pet_id=ctx.pet.id if ctx.pet else None,
        order_date=_date_or_today(str(fields.get("order_date") or "")),
        status="pending", total_amount=total, payment_method="",
        notes=_plain(fields.get("notes"), 4000), created_by=ctx.username, created_at=stored_now(),
    )
    db.add(order)
    db.flush()
    for row in built:
        db.add(SalesOrderItem(
            order_id=order.id, item_id=row["item_id"], item_name=row["item_name"],
            item_type=row["item_type"], unit_price=row["unit_price"], quantity=row["quantity"],
            subtotal=row["subtotal"], notes="",
        ))
        if row["item_id"] and row["quantity"] > 0:
            _deduct_inventory(db, row["item_id"], row["quantity"], "sales_order", order.id, ctx.username, f"销售单#{order.id}")
    db.flush()
    _sync_sales_order_invoice(db, order.id, ctx.username)
    return {
        "message": (
            "商品单已开立，状态为待处理。出库规则与桌面销售单相同（服务不扣，整瓶计费向上取整，员工内购按进价）。"
            + ("已生成未关联病历的未收款收费单。" if total > 0 else "金额为 0，未生成收费单。")
            + "未自动收款。"
        ),
        "result_id": order.id, "sales_order_id": order.id, "status": "pending",
    }


def _stored_enum(group: str, value, *, default: str, label: str) -> str:
    raw = _plain(value, 40)
    code = parse_code(group, raw) if raw else ""
    if not raw:
        return default
    if not code:
        raise AgentDraftError(f"{label}不正确")
    return code


def _prevention_payload(fields: dict, mode: str) -> dict:
    is_free = str(fields.get("is_free") or "") in {"是", "true", "1", "yes"}
    vaccine_type = _stored_enum("vaccine_type", fields.get("vaccine_type"), default="other", label="疫苗类型")
    deworm_type = _stored_enum("deworm_type", fields.get("deworm_type"), default="external", label="驱虫类型")
    return {
        "mode": mode,
        "item_id": fields.get("item_id"),
        "quantity": fields.get("quantity") or 1,
        "unit_price": fields.get("unit_price") or 0,
        "order_date": _date_or_today(str(fields.get("order_date") or "")),
        "vet_name": _plain(fields.get("vet_name"), 80),
        "batch_no": _plain(fields.get("batch_no"), 80),
        "notes": _plain(fields.get("notes"), 4000),
        "vaccine_type": vaccine_type,
        "dose_number": fields.get("dose_number") or 1,
        "next_due_date": _optional_date(str(fields.get("next_due_date") or "")),
        "is_free": is_free,
        "request_vaccine_consent": True,
        "deworm_type": deworm_type,
        "weight_kg": fields.get("weight_kg") or 0,
        "dose": _plain(fields.get("dose"), 80),
    }


def _confirm_vaccine(db, ctx, proposal, fields, items, requested_visit) -> dict:
    from app.main import _staff_save_prevention_order
    saved = _staff_save_prevention_order(db, ctx.user, ctx.pet, _prevention_payload(fields, "vaccine"), commit=False)
    return {
        "message": "疫苗已按员工端开单写入，未自动收款。",
        "result_id": saved["record_id"], "record_id": saved["record_id"],
        "invoice_id": saved.get("invoice_id") or 0,
    }


def _confirm_appointment(db, ctx, proposal, fields, items, requested_visit) -> dict:
    from app.main import _staff_create_appointment

    payload = _appointment_payload(ctx, fields)
    try:
        row = _staff_create_appointment(db, ctx.user, payload, commit=False)
    except AgentDraftError:
        raise
    except Exception as exc:
        raise _calendar_error(exc)
    proposal["fields"] = {
        **(proposal.get("fields") or {}),
        "service_name": row.service_name,
        "category": row.category,
        "appointment_date": row.appointment_date,
        "appointment_time": row.appointment_time,
        "duration_minutes": str(row.duration_minutes or ""),
        "store": row.store,
    }
    return {
        "message": f"预约已写入日历，编号 {row.id}。未开单，未收款，未扣库存。",
        "result_id": row.id,
        "appointment_id": row.id,
    }


def _confirm_deworming(db, ctx, proposal, fields, items, requested_visit) -> dict:
    from app.main import _staff_save_prevention_order
    if _nonnegative_float(fields.get("weight_kg") or 0) <= 0:
        raise AgentDraftError("驱虫需要填写本次体重")
    saved = _staff_save_prevention_order(db, ctx.user, ctx.pet, _prevention_payload(fields, "deworming"), commit=False)
    return {
        "message": "驱虫已按员工端开单写入，未自动收款。",
        "result_id": saved["record_id"], "record_id": saved["record_id"],
        "invoice_id": saved.get("invoice_id") or 0,
    }


def _confirm_exam(db, ctx, proposal, fields, items, requested_visit) -> dict:
    from fastapi import HTTPException
    from app.main import create_unified_order

    if not items:
        raise AgentDraftError("请至少保留一项检查")
    mode, visit = _pick_visit(ctx, {**proposal, "create_new": False}, requested_visit)
    if mode != "use" or visit is None or (visit.status or "") == "closed":
        raise AgentDraftError("检查单必须挂在一份未结束病历上。请先点选，或先确认新建病历。不会自动新建病历。")
    if visit.pet_id != ctx.pet.id or visit.customer_id != ctx.customer.id:
        raise AgentDraftError("这份病历不属于当前锁定的客户和宠物")
    rows = []
    for row in items:
        item = db.get(InventoryItem, int(row.get("item_id") or 0))
        if item is None or not item.is_active or not is_exam_catalog_item(item):
            raise AgentDraftError("有检查项目已经不存在、已停用或不属于检查目录")
        if ctx.store and (item.store or "") not in ("", ctx.store):
            raise AgentDraftError("有检查项目不属于当前门店")
        if item.is_controlled or controlled_drug_match(db, item.name):
            raise AgentDraftError(f"「{item.name}」按管控药处理，对话不开检查单")
        qty = _positive_float(row.get("quantity") or 1, f"「{item.name}」的数量", 10000)
        rows.append({
            "item_id": item.id,
            "order_type": "exam",
            "quantity": qty,
            "unit_price": _nonnegative_float(row.get("unit_price")),
            "notes": "",
        })
    try:
        batch = create_unified_order(
            db, visit, rows,
            operator=ctx.username,
            op_store=ctx.store,
            order_date=_date_or_today(str(fields.get("order_date") or "")),
            vet_name=(visit.vet_name or ctx.actor or "")[:80],
            notes=_plain(fields.get("notes"), 4000),
        )
    except AgentDraftError:
        raise
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "检查单没有写入"
        raise AgentDraftError(detail, exc.status_code)
    except ValueError as exc:
        raise AgentDraftError(str(exc) or "检查单没有写入")
    try:
        refs = json.loads(batch.documents_json or "[]")
    except Exception:
        refs = []
    exam_id = next((int(ref.get("id") or 0) for ref in refs if isinstance(ref, dict) and ref.get("type") == "exam"), 0)
    ctx.session.visit_id = visit.id
    return {
        "message": "检查单已按统一开单写入，未自动收款，也未上传报告。",
        "result_id": exam_id or batch.id,
        "exam_order_id": exam_id,
        "batch_id": batch.id,
        "visit_id": visit.id,
    }


_CONFIRMERS = {
    "visit_chart": _confirm_visit,
    "prescription": _confirm_prescription,
    "exam": _confirm_exam,
    "anesthesia_order": _confirm_anesthesia_order,
    "anesthesia_monitor": _confirm_monitor,
    "grooming": _confirm_grooming,
    "sales": _confirm_sales,
    "vaccine": _confirm_vaccine,
    "deworming": _confirm_deworming,
    "appointment": _confirm_appointment,
}


def dismiss_proposal(db, session, message_id: int) -> None:
    row = db.get(StaffAgentMessage, message_id)
    if row is None or row.session_id != session.id or not row.proposal_kind or _is_lookup_kind(row.proposal_kind):
        raise AgentDraftError("找不到这份草稿", 404)
    if row.proposal_status == "confirmed":
        raise AgentDraftError("这份草稿已经确认，不能放弃", 400)
    row.proposal_status = "dismissed"
    _touch(session)
    db.commit()
