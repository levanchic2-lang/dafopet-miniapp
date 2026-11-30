"""员工小程序对话助手。

只生成病历草稿和处方草稿。写入正式病历、创建 draft 处方，都要等医生在页面上
点核对按钮。对话里回复「确认」不会落库。

病历五栏与接诊录音确认写入的字段一致。处方草稿对照企微助手：
status=draft、不绑 item_id、不扣库存、不进收费单。
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    Customer,
    InventoryItem,
    Pet,
    Prescription,
    PrescriptionItem,
    StaffAgentMessage,
    StaffAgentSession,
    Visit,
)
from app.time_utils import beijing_now, beijing_today, format_beijing


logger = logging.getLogger(__name__)

VISIT_FIELDS = (
    "chief_complaint",
    "physical_exam",
    "diagnosis",
    "treatment_plan",
    "notes",
)
_CONFIRM_ONLY = re.compile(
    r"^(确认|是的?|对的?|好的?|可以|行|ok|okay|yes|确定|同意)[。.!！\s]*$",
    re.IGNORECASE,
)
_SPECIES_ZH = {"cat": "猫", "dog": "犬", "other": "其他"}
_GENDER_ZH = {"male": "公", "female": "母", "unknown": "未知"}
_STATUS_ZH = {"open": "进行中", "closed": "已结束"}

STAFF_AGENT_SYSTEM = """你是宠物医院医生的接诊对话助手。医生正在员工小程序里口述或打字。你只整理草稿，任何内容都还没有写入病历，也没有开出处方。

必须遵守：
1. 只能根据医生本次及上文明确说过的事实整理，禁止编造检查结果、诊断、药名、剂量或天数。
2. 已经锁定的客户、宠物和病历由系统提供。不要更换对象，不要建议新建病历。
3. 医生没有明确说到的病历栏目，对应字段留空字符串，表示不修改。
4. 处方草稿的每一项都必须同时具备药名、给药途径、单次剂量和单位、每天几次、天数、客户可见用法说明、取药数量。缺任何一项就不要输出该项。
5. 管控药、麻醉药、精神药品不要写进处方草稿，在 reply 里说明请回系统手开。
6. 不要开检查、不要收款、不要发药或配药、不要作废、不要删除。
7. 医生如果只回复「确认」「是」「好」这类话，不要当成同意写入。visit_draft 和 prescription_draft 都设为 null，reply 请医生去点页面上的核对按钮。
8. reply 用简短中文，不要写客户电话、住址或证件号，不要使用 Markdown。
9. 只输出一个 JSON 对象，不要附加解释。

JSON：
{
  "reply": "给医生看的简短说明",
  "visit_draft": null,
  "prescription_draft": null
}

visit_draft 有内容时使用：
{"chief_complaint":"","physical_exam":"","diagnosis":"","treatment_plan":"","notes":""}

prescription_draft 有内容时使用：
{"notes":"","items":[{"drug_name":"","route":"","dose_amount":0,"dose_unit":"","times_per_day":0,"duration_days":"","instructions":"","quantity_num":0,"quantity_unit":""}]}
"""


class AgentDraftError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def stored_now() -> datetime:
    """用北京时间取值，再存成与全库一致的无时区 UTC。"""
    return beijing_now().astimezone(timezone.utc).replace(tzinfo=None)


def is_confirmation_only(text: str) -> bool:
    return bool(_CONFIRM_ONLY.match((text or "").strip()))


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
    """命中 is_controlled 品目则返回品名。规则与企微助手一致：药名互相包含即拒绝。"""
    spoken = (drug_name or "").strip()
    if len(spoken) < 2:
        return None
    spoken_fold = spoken.casefold()
    rows = db.query(InventoryItem).filter(
        InventoryItem.is_controlled == True,  # noqa: E712
    ).all()
    for item in rows:
        for label in _controlled_labels(item):
            folded = label.casefold()
            if spoken_fold == folded or spoken_fold in folded or folded in spoken_fold:
                return (item.name or label)[:120]
    return None


def clean_prescription_items(db: Session, items: Any) -> list[dict[str, Any]]:
    """核对确认时使用：缺字段或管控药直接拒绝，不写入半张处方。"""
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
            raise AgentDraftError(
                f"「{name}」匹配到管控药品「{controlled}」，不能用对话草稿，请回系统手开"
            )
        dose_amount = _positive_float(raw.get("dose_amount"), f"「{name}」的单次剂量", 100000)
        times_per_day = _positive_float(raw.get("times_per_day"), f"「{name}」的每天次数", 24)
        quantity_num = _positive_float(
            raw.get("quantity_num", raw.get("quantity")), f"「{name}」的数量", 10000,
        )
        cleaned.append({
            "drug_name": name,
            "route": route,
            "dose_amount": dose_amount,
            "dose_unit": dose_unit,
            "times_per_day": times_per_day,
            "duration_days": duration,
            "instructions": instructions,
            "quantity_num": quantity_num,
            "quantity_unit": quantity_unit,
        })
    return cleaned


def _loose_prescription_items(db: Session, items: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """模型草稿阶段：不完整或管控药从草稿里拿掉，并给出医生能看懂的原因。"""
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


def merged_visit_fields(visit: Visit, generated: Any) -> dict[str, str] | None:
    if not isinstance(generated, dict):
        return None
    changed = False
    merged: dict[str, str] = {}
    for field in VISIT_FIELDS:
        incoming = _plain(generated.get(field))
        current = str(getattr(visit, field) or "")
        if incoming:
            merged[field] = incoming
            if incoming != current:
                changed = True
        else:
            merged[field] = current
    if not changed:
        return None
    return merged


def _history_for_model(rows: list[StaffAgentMessage]) -> list[dict[str, str]]:
    history: list[dict[str, str]] = []
    for row in rows[-12:]:
        if row.role not in {"user", "assistant"}:
            continue
        content = _plain(row.content, 1500)
        if content:
            history.append({"role": row.role, "content": content})
        if row.proposal_kind == "visit_fields" and row.proposal_status == "pending":
            history.append({"role": "assistant", "content": "（页面上有一份尚未确认的病历草稿）"})
        elif row.proposal_kind == "prescription" and row.proposal_status == "pending":
            names = []
            for item in (_proposal(row).get("items") or []):
                if isinstance(item, dict) and item.get("drug_name"):
                    names.append(_plain(item.get("drug_name"), 40))
            label = "、".join(name for name in names if name) or "药品"
            history.append({"role": "assistant", "content": f"（页面上有一份尚未确认的处方草稿：{label}）"})
    return history


async def draft_turn(
    db: Session,
    *,
    visit: Visit,
    pet: Pet,
    customer_name: str,
    history: list[StaffAgentMessage],
    doctor_text: str,
) -> dict[str, Any]:
    from app.services.report_llm import (
        generate_json_object,
        report_llm_configured,
        report_text_client_model,
    )

    if not report_llm_configured():
        raise AgentDraftError("服务器尚未配置病历整理模型，本次没有写入病历。", 503)
    client, model, _provider, is_reasoner = report_text_client_model()
    payload = {
        "locked": {
            "customer_name": customer_name,
            "pet_name": pet.name or "",
            "species": _SPECIES_ZH.get(pet.species or "", pet.species or ""),
            "breed": pet.breed or "",
            "visit_id": visit.id,
            "visit_date": visit.visit_date or "",
        },
        "current_visit_fields": {field: str(getattr(visit, field) or "") for field in VISIT_FIELDS},
        "history": _history_for_model(history),
        "doctor_message": _plain(doctor_text, 4000),
    }
    data, _raw, error = await generate_json_object(
        client=client,
        model=model,
        messages=[
            {"role": "system", "content": STAFF_AGENT_SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        temperature=0.1,
        max_tokens=8000 if is_reasoner else 2600,
        task="staff_agent",
    )
    if data is None:
        raise AgentDraftError(
            f"{error or '模型没有生成可用草稿'}。病历和处方都没有改动。",
            502,
        )
    reply = _plain(data.get("reply"), 2000) or "草稿已整理，请在页面上核对后再确认。"
    visit_fields = merged_visit_fields(visit, data.get("visit_draft"))
    prescription = None
    raw_prescription = data.get("prescription_draft")
    if isinstance(raw_prescription, dict):
        items, warnings = _loose_prescription_items(db, raw_prescription.get("items"))
        for warning in warnings:
            if warning not in reply:
                reply = f"{reply}\n{warning}".strip()
        if items:
            prescription = {
                "notes": _plain(raw_prescription.get("notes"), 2000),
                "items": items,
            }
    if visit_fields or prescription:
        suffix = "草稿在下方。请核对客户、宠物、病历和药品用量，点页面上的确认按钮才会写入。对话里回复确认不会保存。"
        if suffix not in reply:
            reply = f"{reply}\n{suffix}".strip()
    return {"reply": reply, "visit_fields": visit_fields, "prescription": prescription}


def recent_messages(db: Session, session: StaffAgentSession) -> list[StaffAgentMessage]:
    return db.query(StaffAgentMessage).filter(
        StaffAgentMessage.session_id == session.id,
    ).order_by(StaffAgentMessage.id.asc()).all()


def record_model_failure(db: Session, session: StaffAgentSession, doctor_text: str, message: str) -> None:
    """模型失败时留下这轮对话，但不放任何待确认草稿。"""
    _add_message(db, session, role="user", content=doctor_text)
    _add_message(db, session, role="assistant", content=message)
    db.commit()


def open_session(db: Session, visit: Visit) -> StaffAgentSession | None:
    return db.query(StaffAgentSession).filter(
        StaffAgentSession.visit_id == visit.id,
        StaffAgentSession.status == "open",
    ).order_by(StaffAgentSession.id.desc()).first()


def _touch(session: StaffAgentSession) -> None:
    session.updated_at = stored_now()


def ensure_open_visit(visit: Visit) -> None:
    if (visit.status or "open") == "closed":
        raise AgentDraftError("病历已结束，不能继续写入", 403)


def ensure_identity(visit: Visit) -> None:
    if not visit.customer_id or not visit.pet_id:
        raise AgentDraftError("病历还没有同时关联客户和宠物，不能写入", 400)


def lock_session(
    db: Session,
    visit: Visit,
    *,
    customer_id: int,
    pet_id: int,
    actor: str,
    username: str,
) -> StaffAgentSession:
    ensure_open_visit(visit)
    ensure_identity(visit)
    if int(customer_id or 0) != int(visit.customer_id) or int(pet_id or 0) != int(visit.pet_id):
        raise AgentDraftError("页面上的客户或宠物与这份病历不一致，请重新打开后再锁定", 409)
    session = open_session(db, visit)
    now = stored_now()
    if session is None:
        session = StaffAgentSession(
            visit_id=visit.id,
            customer_id=visit.customer_id,
            pet_id=visit.pet_id,
            status="open",
            created_by=username[:80],
            created_at=now,
            updated_at=now,
        )
        db.add(session)
    session.customer_id = visit.customer_id
    session.pet_id = visit.pet_id
    session.locked_customer_id = visit.customer_id
    session.locked_pet_id = visit.pet_id
    session.locked_at = now
    session.locked_by = actor[:80]
    _touch(session)
    db.commit()
    db.refresh(session)
    return session


def require_locked(session: StaffAgentSession | None, visit: Visit) -> StaffAgentSession:
    ensure_open_visit(visit)
    ensure_identity(visit)
    if session is None or session.locked_at is None:
        raise AgentDraftError("请先在页面上锁定当前客户、宠物和病历", 400)
    if session.visit_id != visit.id:
        raise AgentDraftError("对话没有锁定到当前病历", 400)
    if session.locked_customer_id != visit.customer_id or session.locked_pet_id != visit.pet_id:
        raise AgentDraftError("锁定的客户或宠物已经变化，请重新核对后再锁定", 409)
    return session


def _add_message(
    db: Session,
    session: StaffAgentSession,
    *,
    role: str,
    content: str,
    proposal_kind: str = "",
    proposal_status: str = "",
    proposal: dict | None = None,
) -> StaffAgentMessage:
    row = StaffAgentMessage(
        session_id=session.id,
        role=role,
        content=_plain(content, 4000),
        proposal_kind=proposal_kind,
        proposal_status=proposal_status,
        proposal_json=json.dumps(proposal, ensure_ascii=False) if proposal else "",
        created_at=stored_now(),
    )
    db.add(row)
    _touch(session)
    return row


def record_turn(
    db: Session,
    session: StaffAgentSession,
    *,
    doctor_text: str,
    reply: str,
    visit_fields: dict[str, str] | None,
    prescription: dict | None,
) -> None:
    _add_message(db, session, role="user", content=doctor_text)
    _add_message(db, session, role="assistant", content=reply)
    if visit_fields:
        _add_message(
            db, session, role="assistant", content="",
            proposal_kind="visit_fields", proposal_status="pending",
            proposal={"fields": visit_fields},
        )
    if prescription:
        _add_message(
            db, session, role="assistant", content="",
            proposal_kind="prescription", proposal_status="pending",
            proposal={"notes": prescription.get("notes") or "", "items": prescription.get("items") or []},
        )
    db.commit()


def record_confirmation_refusal(db: Session, session: StaffAgentSession, doctor_text: str) -> None:
    _add_message(db, session, role="user", content=doctor_text)
    _add_message(
        db, session, role="assistant",
        content="对话里回复确认不会写入。请先看清客户、宠物、病历和草稿，再点页面上的核对按钮。",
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


def _message_for_confirm(
    db: Session, session: StaffAgentSession, message_id: int, kind: str,
) -> tuple[StaffAgentMessage, dict[str, Any]]:
    row = db.get(StaffAgentMessage, message_id)
    if row is None or row.session_id != session.id or row.proposal_kind != kind:
        raise AgentDraftError("找不到这份待确认草稿", 404)
    if row.proposal_status == "dismissed":
        raise AgentDraftError("这份草稿已经放弃", 400)
    return row, _proposal(row)


def _same_identity(visit: Visit, customer_id: int, pet_id: int) -> None:
    if int(customer_id or 0) != int(visit.customer_id) or int(pet_id or 0) != int(visit.pet_id):
        raise AgentDraftError("页面上的客户或宠物与已锁定病历不一致", 409)


def confirm_visit_fields(
    db: Session,
    session: StaffAgentSession,
    visit: Visit,
    message_id: int,
    *,
    customer_id: int,
    pet_id: int,
    fields: dict[str, Any],
    actor: str,
    username: str,
) -> dict[str, Any]:
    require_locked(session, visit)
    _same_identity(visit, customer_id, pet_id)
    row, _payload = _message_for_confirm(db, session, message_id, "visit_fields")
    if row.proposal_status == "confirmed":
        return {"ok": True, "message": "该草稿已经写入病历", "visit_id": visit.id, "already": True}
    cleaned = {field: _plain((fields or {}).get(field)) for field in VISIT_FIELDS}
    if not any(cleaned.values()):
        raise AgentDraftError("病历草稿是空的，没有写入")
    changed = []
    for field, value in cleaned.items():
        if str(getattr(visit, field) or "") != value:
            changed.append(field)
        setattr(visit, field, value)
    if not (visit.vet_name or "").strip():
        visit.vet_name = actor[:80]
    row.proposal_status = "confirmed"
    row.proposal_json = json.dumps({"fields": cleaned}, ensure_ascii=False)
    row.result_ref_id = visit.id
    _touch(session)
    db.add(AuditLog(
        action="staff_miniapp_agent_confirm_visit",
        actor=username[:80],
        detail=json.dumps({
            "visit_id": visit.id,
            "session_id": session.id,
            "message_id": row.id,
            "changed_fields": changed,
        }, ensure_ascii=False),
    ))
    db.commit()
    return {"ok": True, "message": "病历已更新", "visit_id": visit.id, "changed_fields": changed}


def _times_label(times: float) -> str:
    if abs(times - round(times)) < 1e-9:
        return f"一天{int(round(times))}次"
    return f"一天{times:g}次"


def confirm_prescription(
    db: Session,
    session: StaffAgentSession,
    visit: Visit,
    message_id: int,
    *,
    customer_id: int,
    pet_id: int,
    notes: str,
    items: Any,
    actor: str,
    username: str,
) -> dict[str, Any]:
    require_locked(session, visit)
    _same_identity(visit, customer_id, pet_id)
    row, _payload = _message_for_confirm(db, session, message_id, "prescription")
    if row.proposal_status == "confirmed" and row.result_ref_id:
        return {
            "ok": True,
            "message": "该处方草稿已经保存",
            "prescription_id": row.result_ref_id,
            "already": True,
        }
    cleaned = clean_prescription_items(db, items)
    presc = Prescription(
        visit_id=visit.id,
        customer_id=visit.customer_id,
        pet_id=visit.pet_id,
        prescribed_date=beijing_today().isoformat(),
        vet_name=actor[:80],
        status="draft",
        total_amount=0.0,
        package_price=0.0,
        notes=_plain(notes, 2000),
        created_by=username[:80],
        created_at=stored_now(),
    )
    db.add(presc)
    db.flush()
    for item in cleaned:
        quantity = _trim_num(item["quantity_num"])
        if item["quantity_unit"]:
            quantity = f"{quantity}{item['quantity_unit']}"
        db.add(PrescriptionItem(
            prescription_id=presc.id,
            item_id=None,
            drug_name=item["drug_name"],
            drug_type=item["route"],
            dose_amount=item["dose_amount"],
            dose_unit=item["dose_unit"],
            times_per_day=item["times_per_day"],
            duration_days=item["duration_days"],
            instructions=item["instructions"],
            quantity_num=item["quantity_num"],
            quantity=quantity[:40],
            item_unit=item["quantity_unit"],
            dosage=f"{_trim_num(item['dose_amount'])}{item['dose_unit']}"[:80],
            frequency=_times_label(item["times_per_day"])[:80],
            unit_price=0.0,
            subtotal=0.0,
        ))
    row.proposal_status = "confirmed"
    row.result_ref_id = presc.id
    row.proposal_json = json.dumps({
        "notes": presc.notes or "",
        "items": cleaned,
        "prescription_id": presc.id,
    }, ensure_ascii=False)
    _touch(session)
    db.add(AuditLog(
        action="staff_miniapp_agent_confirm_prescription",
        actor=username[:80],
        detail=json.dumps({
            "visit_id": visit.id,
            "session_id": session.id,
            "message_id": row.id,
            "prescription_id": presc.id,
            "item_count": len(cleaned),
            "drug_names": [item["drug_name"] for item in cleaned],
        }, ensure_ascii=False),
    ))
    db.commit()
    logger.info(
        "[staff_agent] prescription draft visit=%s prescription=%s items=%s",
        visit.id, presc.id, len(cleaned),
    )
    return {
        "ok": True,
        "message": "处方草稿已保存。尚未绑库存、扣库存或生成收费单，正式开具请走统一开单。",
        "prescription_id": presc.id,
        "status": "draft",
    }


def dismiss_proposal(db: Session, session: StaffAgentSession, visit: Visit, message_id: int) -> None:
    require_locked(session, visit)
    row = db.get(StaffAgentMessage, message_id)
    if row is None or row.session_id != session.id or not row.proposal_kind:
        raise AgentDraftError("找不到这份草稿", 404)
    if row.proposal_status == "confirmed":
        raise AgentDraftError("这份草稿已经确认，不能放弃", 400)
    row.proposal_status = "dismissed"
    _touch(session)
    db.commit()


def _public_proposal(row: StaffAgentMessage) -> dict[str, Any] | None:
    if not row.proposal_kind:
        return None
    payload = _proposal(row)
    proposal: dict[str, Any] = {
        "kind": row.proposal_kind,
        "status": row.proposal_status or "pending",
        "prescription_id": row.result_ref_id if row.proposal_kind == "prescription" else None,
    }
    if row.proposal_kind == "visit_fields":
        fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else {}
        proposal["fields"] = {field: _plain(fields.get(field)) for field in VISIT_FIELDS}
    elif row.proposal_kind == "prescription":
        proposal["notes"] = _plain(payload.get("notes"), 2000)
        items = payload.get("items") if isinstance(payload.get("items"), list) else []
        proposal["items"] = [item for item in items if isinstance(item, dict)]
    return proposal


def public_message(row: StaffAgentMessage) -> dict[str, Any]:
    return {
        "id": row.id,
        "role": row.role or "assistant",
        "content": row.content or "",
        "created_at": format_beijing(row.created_at) if row.created_at else "",
        "proposal": _public_proposal(row),
    }


def build_state(
    db: Session,
    visit: Visit,
    pet: Pet,
    customer: Customer | None,
    *,
    llm_configured: bool,
    speech_configured: bool,
) -> dict[str, Any]:
    session = open_session(db, visit)
    messages = []
    if session is not None:
        messages = db.query(StaffAgentMessage).filter(
            StaffAgentMessage.session_id == session.id,
        ).order_by(StaffAgentMessage.id.asc()).limit(80).all()
    locked = bool(session and session.locked_at)
    can_write = (visit.status or "open") != "closed" and bool(visit.customer_id) and bool(visit.pet_id)
    return {
        "ok": True,
        "llm_configured": llm_configured,
        "speech_configured": speech_configured,
        "can_write": can_write,
        "locked": locked and can_write,
        "identity": {
            "customer_id": customer.id if customer else None,
            "customer_name": (customer.name if customer else "") or "未命名客户",
            "pet_id": pet.id,
            "pet_name": pet.name or "未命名",
            "pet_species": _SPECIES_ZH.get(pet.species or "", "其他"),
            "pet_breed": pet.breed or "",
            "pet_gender": _GENDER_ZH.get(pet.gender or "", "未知"),
            "visit_id": visit.id,
            "visit_date": visit.visit_date or "",
            "visit_status": visit.status or "open",
            "visit_status_label": _STATUS_ZH.get(visit.status or "open", "进行中"),
            "locked": locked and can_write,
        },
        "visit": {
            "id": visit.id,
            "date": visit.visit_date or "",
            "status": visit.status or "open",
            "vet_name": visit.vet_name or "",
            **{field: str(getattr(visit, field) or "") for field in VISIT_FIELDS},
        },
        "messages": [public_message(row) for row in messages],
    }
