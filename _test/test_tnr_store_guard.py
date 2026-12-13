"""客户 TNR 预约门店必须和申请一致，除非带上新版确认标记。员工改约不受这条限制。"""

import os
import re
import sys
import tempfile
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-store-guard-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(Path(TEMP_DIR.name) / "uploads")
os.environ["SESSION_SECRET"] = "tnr-store-guard-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient
from passlib.hash import bcrypt

from app.database import Base, SessionLocal, engine
import app.main as main_module
from app.main import app
from app.models import AdminUser, Application, Appointment, AuditLog
from app.services.tnr_stores import (
    STORE_OVERRIDE_ACK,
    address_store_warning,
    canonical_short,
    customer_booking_store_check,
    result_item_name,
    same_store,
)
from app.services.wechat_miniapp import build_application_result_data
from app.time_utils import beijing_today


@asynccontextmanager
async def _test_lifespan(_app):
    yield


app.router.lifespan_context = _test_lifespan
Base.metadata.create_all(bind=engine)

DH = "大风动物医院（东环店）"
HG = "大风动物医院（横岗店）"
OPENID = "openid-store-guard"


def _fake_wechat(code: str) -> dict:
    if isinstance(code, str) and code.startswith("as-"):
        return {"openid": code[3:]}
    raise RuntimeError("bad code")


main_module.wechat_code2session = _fake_wechat
try:
    import app.services.wecom_notify as wecom_notify
    wecom_notify.notify_appointment_created = lambda *_args, **_kwargs: None
except Exception:
    pass


def _day(offset: int = 3) -> str:
    return (beijing_today() + timedelta(days=offset)).isoformat()


def _detail(response) -> str:
    body = response.json()
    detail = body.get("detail", body)
    if isinstance(detail, list):
        return str(detail)
    return str(detail)


def _application(db, store: str, address: str = "深圳市龙华区龙华街道建设路1号") -> Application:
    row = Application(
        applicant_name="测试申请人",
        phone="13800007777",
        address=address,
        cat_nickname="小花",
        cat_gender="female",
        clinic_store=store,
        status="approved",
        wechat_openid=OPENID,
        id_number="440301199001011234",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _payload(app_id: int, store: str, day: str, ack: str = "") -> dict:
    body = {
        "code": "as-" + OPENID,
        "category": "tnr",
        "service_name": "TNR 手术安排",
        "customer_name": "测试申请人",
        "phone": "13800007777",
        "pet_name": "小花",
        "pet_gender": "female",
        "store": store,
        "appointment_date": day,
        "appointment_time": "15:00",
        "duration_minutes": 60,
        "related_application_id": app_id,
    }
    if ack:
        body["store_override_ack"] = ack
    return body


def test_names_and_hints():
    assert canonical_short("横岗店") == "横岗店"
    assert canonical_short("龙华店") == "东环店"
    assert canonical_short("大风动物医院(东环店)") == "东环店"
    assert same_store("横岗店", HG)
    assert same_store("龙华店", DH)
    assert address_store_warning("深圳市龙华区龙华街道建设路1号", HG) == "地址在龙华区，申请门店是横岗店"
    assert address_store_warning("深圳市龙岗区横岗街道隆盛花园", DH) == "地址在龙岗区，申请门店是东环店"
    assert address_store_warning("龙华街道建设路", HG) == ""
    assert address_store_warning("深圳市罗湖区桂园街道1号", DH) == ""
    assert address_store_warning("龙华区某处，备注曾住龙岗区", DH) == ""
    assert address_store_warning("深圳市龙岗区横岗街道", HG) == ""
    error, flag = customer_booking_store_check(DH, HG, "")
    assert error == "本申请登记的门店是东环店。"
    assert flag is None
    error, flag = customer_booking_store_check(DH, HG, "true")
    assert error == "本申请登记的门店是东环店。"
    error, flag = customer_booking_store_check("横岗店", HG, "")
    assert error is None and flag is False
    error, flag = customer_booking_store_check(DH, HG, STORE_OVERRIDE_ACK)
    assert error is None and flag is True
    error, flag = customer_booking_store_check(DH, HG, STORE_OVERRIDE_ACK, current_store=HG)
    assert error is None and flag is None
    error, flag = customer_booking_store_check("不认识的店", HG, "")
    assert error is None and flag is None
    assert result_item_name(DH) == "流浪猫TNR·东环店"
    assert result_item_name("") == "流浪猫TNR申请"
    keys = ["thing4", "time5", "time6"]
    data = build_application_result_data(
        keys,
        status_text="审核已通过",
        clinic_store=HG,
        submitted_at="2026-06-01 10:00",
        action_at="2026-06-02 11:00",
    )
    assert set(data) == set(keys)
    assert data["thing4"]["value"] == "流浪猫TNR·横岗店"
    assert "横岗" not in data["time5"]["value"]
    plain = build_application_result_data(keys, status_text="预通过（待复核）")
    assert plain["thing4"]["value"] == "流浪猫TNR申请"


def _login(client: TestClient) -> TestClient:
    db = SessionLocal()
    try:
        if db.query(AdminUser).filter(AdminUser.username == "store_admin").first() is None:
            db.add(AdminUser(
                username="store_admin",
                password_hash=bcrypt.hash("test123456"),
                role="superadmin",
                store="",
                is_active=True,
            ))
            db.commit()
    finally:
        db.close()
    page = client.get("/admin/login")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert token, page.text[:400]
    logged = client.post("/admin/login", data={
        "username": "store_admin",
        "password": "test123456",
        "csrf_token": token.group(1),
    }, follow_redirects=False)
    assert logged.status_code == 303, logged.text
    return client


def test_customer_booking_and_staff_override():
    db = SessionLocal()
    try:
        dh_app = _application(db, DH, "深圳市龙岗区横岗街道华侨新村1号")
        short_app = _application(db, "横岗店", "深圳市龙岗区横岗街道华侨新村2号")
        legacy_name = _application(db, "龙华店", "深圳市龙华区龙华街道建设路2号")
        half = _application(db, "大风动物医院(东环店)", "深圳市龙华区龙华街道建设路3号")
        dh_id, short_id, legacy_id, half_id = dh_app.id, short_app.id, legacy_name.id, half.id
    finally:
        db.close()

    client = TestClient(app)
    denied = client.post("/api/appointments/create", json=_payload(dh_id, HG, _day(4)))
    assert denied.status_code == 400, denied.text
    assert _detail(denied) == "本申请登记的门店是东环店。"

    fake_ack = client.post("/api/appointments/create", json=_payload(dh_id, HG, _day(4), ack="1"))
    assert fake_ack.status_code == 400, fake_ack.text

    allowed = client.post(
        "/api/appointments/create",
        json=_payload(dh_id, HG, _day(5), ack=STORE_OVERRIDE_ACK),
    )
    assert allowed.status_code == 200, allowed.text
    mismatch_id = allowed.json()["appointment"]["id"]

    same_short = client.post("/api/appointments/create", json=_payload(short_id, HG, _day(6)))
    assert same_short.status_code == 200, same_short.text
    longhua = client.post("/api/appointments/create", json=_payload(legacy_id, DH, _day(7)))
    assert longhua.status_code == 200, longhua.text
    halfwidth = client.post("/api/appointments/create", json=_payload(half_id, DH, _day(8)))
    assert halfwidth.status_code == 200, halfwidth.text

    db = SessionLocal()
    try:
        flagged = db.get(Appointment, mismatch_id)
        assert flagged is not None
        assert flagged.store_mismatch is True
        assert db.get(Appointment, same_short.json()["appointment"]["id"]).store_mismatch is False
        pending = Appointment(
            wechat_openid=OPENID,
            category="tnr",
            status="pending",
            service_name="TNR 手术安排",
            customer_name="测试申请人",
            phone="13800007777",
            pet_name="待改",
            pet_gender="female",
            store=HG,
            appointment_date=_day(6),
            appointment_time="15:00",
            duration_minutes=60,
            related_application_id=short_id,
        )
        sticky = Appointment(
            wechat_openid=OPENID,
            category="tnr",
            status="pending",
            service_name="TNR 手术安排",
            customer_name="测试申请人",
            phone="13800007777",
            pet_name="已换店",
            pet_gender="female",
            store=HG,
            store_mismatch=True,
            appointment_date=_day(10),
            appointment_time="15:00",
            duration_minutes=60,
            related_application_id=dh_id,
        )
        db.add(pending)
        db.add(sticky)
        db.commit()
        pending_id, sticky_id = pending.id, sticky.id
    finally:
        db.close()

    kept = client.post(
        f"/api/wechat/appointments/{sticky_id}/update",
        json={"code": "as-" + OPENID, "store": HG, "notes": "只改备注"},
    )
    assert kept.status_code == 200, kept.text
    rejected = client.post(
        f"/api/wechat/appointments/{pending_id}/update",
        json={"code": "as-" + OPENID, "store": DH},
    )
    assert rejected.status_code == 400, rejected.text
    assert _detail(rejected) == "本申请登记的门店是横岗店。"
    switched = client.post(
        f"/api/wechat/appointments/{pending_id}/update",
        json={"code": "as-" + OPENID, "store": DH, "store_override_ack": STORE_OVERRIDE_ACK},
    )
    assert switched.status_code == 200, switched.text
    db = SessionLocal()
    try:
        flagged = db.get(Appointment, sticky_id)
        assert flagged.store_mismatch is True
        assert flagged.notes == "只改备注"
        changed = db.get(Appointment, pending_id)
        assert changed.store == DH
        assert changed.store_mismatch is True
    finally:
        db.close()

    db = SessionLocal()
    try:
        staff_app = _application(db, DH, "深圳市龙华区龙华街道建设路9号")
        staff_app_id = staff_app.id
    finally:
        db.close()
    _login(client)
    form = client.get("/admin/appointments/create")
    csrf = re.search(r'name="csrf_token"\s+value="([^"]+)"', form.text)
    assert csrf, form.text[:400]
    saved = client.post("/admin/appointments/create", data={
        "csrf_token": csrf.group(1),
        "category": "tnr",
        "service_name": "TNR 手术安排",
        "customer_name": "员工代约",
        "phone": "13800008888",
        "pet_name": "员工约的猫",
        "pet_gender": "female",
        "store": HG,
        "appointment_date": _day(9),
        "appointment_time": "15:00",
        "duration_minutes": "60",
        "related_application_id": str(staff_app_id),
    }, follow_redirects=False)
    assert saved.status_code == 303, saved.text
    assert "err=" not in (saved.headers.get("location") or ""), saved.headers.get("location")
    reschedule_page = client.get("/admin/appointments")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', reschedule_page.text)
    assert token
    db = SessionLocal()
    try:
        flagged = db.get(Appointment, mismatch_id)
        flagged_date = flagged.appointment_date
    finally:
        db.close()
    moved = client.post(f"/admin/appointments/{mismatch_id}/reschedule", data={
        "csrf_token": token.group(1),
        "new_store": DH,
        "new_date": flagged_date,
        "new_time": "16:00",
        "new_duration": "60",
    }, follow_redirects=False)
    assert moved.status_code == 303, moved.text
    assert "err=" not in (moved.headers.get("location") or "")
    db = SessionLocal()
    try:
        staff_row = (
            db.query(Appointment)
            .filter(Appointment.pet_name == "员工约的猫")
            .one()
        )
        assert staff_row.store == HG
        assert staff_row.store_mismatch is False
        flagged = db.get(Appointment, mismatch_id)
        assert flagged.store == DH
        assert flagged.store_mismatch is False
    finally:
        db.close()

    review = client.get("/admin")
    assert review.status_code == 200, review.text[:300]
    assert "地址在龙岗区，申请门店是东环店" in review.text
    listed = client.get("/admin/appointments?preset=custom&df=" + _day(6) + "&dt=" + _day(6))
    assert "门店与申请不一致" in listed.text


def test_staff_store_edit_is_audited_without_rewriting_same_store():
    db = SessionLocal()
    try:
        row = _application(db, "横岗店", "深圳市龙华区民治街道1号")
        app_id = row.id
    finally:
        db.close()
    client = _login(TestClient(app))
    page = client.get("/admin")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert token
    same = client.post(f"/admin/application/{app_id}/edit-cat", data={
        "csrf_token": token.group(1),
        "cat_nickname": "小花",
        "cat_gender": "female",
        "clinic_store": HG,
    }, follow_redirects=False)
    assert same.status_code == 303, same.text
    db = SessionLocal()
    try:
        row = db.get(Application, app_id)
        assert row.clinic_store == "横岗店"
        assert db.query(AuditLog).filter(AuditLog.action == "tnr_store_change", AuditLog.application_id == app_id).count() == 0
    finally:
        db.close()
    page = client.get("/admin")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    changed = client.post(f"/admin/application/{app_id}/edit-cat", data={
        "csrf_token": token.group(1),
        "cat_nickname": "小花",
        "cat_gender": "female",
        "clinic_store": DH,
    }, follow_redirects=False)
    assert changed.status_code == 303, changed.text
    review = client.get("/admin")
    assert "把门店从 横岗店 改为 东环店" in review.text
    db = SessionLocal()
    try:
        row = db.get(Application, app_id)
        assert row.clinic_store == DH
        log = db.query(AuditLog).filter(AuditLog.action == "tnr_store_change", AuditLog.application_id == app_id).one()
        assert log.actor == "store_admin"
        assert "横岗店" in (log.detail or "")
        assert "东环店" in (log.detail or "")
    finally:
        db.close()


if __name__ == "__main__":
    test_names_and_hints()
    test_customer_booking_and_staff_override()
    test_staff_store_edit_is_audited_without_rewriting_same_store()
    print("ok")
