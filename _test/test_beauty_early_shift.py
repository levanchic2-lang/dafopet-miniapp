"""美容早班：平日仍是 13:00–22:00，早班日整段服务须在 18:00 前结束。"""

import os
import re
import sys
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="beauty-early-shift-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(Path(TEMP_DIR.name) / "uploads")
os.environ["SESSION_SECRET"] = "beauty-early-shift-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"
os.environ["AI_CS_API_KEY"] = "test-ai-cs-key"

from fastapi.testclient import TestClient
from passlib.hash import bcrypt

from app.database import Base, SessionLocal, engine
import app.main as main_module
from app.main import app
from app.models import AdminUser, Appointment, AppointmentStatus, AuditLog, CalendarBlock, Customer, Pet
from app.services.wecom_agent import tool_create_appointment


@asynccontextmanager
async def _test_lifespan(_app):
    yield


app.router.lifespan_context = _test_lifespan
Base.metadata.create_all(bind=engine)

HG = "大风动物医院（横岗店）"
DH = "大风动物医院（东环店）"
TODAY = datetime.now().date()
KEY = {"X-AI-CS-Key": "test-ai-cs-key"}
MESSAGE = "当天为早班，美容只能约 09:00–18:00（须在 18:00 前结束）"


def _day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def _db():
    return SessionLocal()


def _slots(store: str, day: str, service: str, duration: int) -> list[str]:
    db = _db()
    try:
        return main_module._beauty_slots_for_date(db, store, day, service, duration)
    finally:
        db.close()


def _add_block(**kwargs) -> int:
    db = _db()
    try:
        row = CalendarBlock(**kwargs)
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def _add_appt(**kwargs) -> int:
    payload = {
        "customer_name": "测试联系人",
        "phone": "13800008888",
        "pet_name": "豆豆",
        "pet_gender": "male",
        "status": AppointmentStatus.confirmed.value,
        "category": "beauty",
        "service_name": "犬洗护",
        "duration_minutes": 60,
        "store": HG,
    }
    payload.update(kwargs)
    db = _db()
    try:
        row = Appointment(**payload)
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def _seed():
    db = _db()
    try:
        customer = Customer(name="测试联系人", phone="13800008888", wechat_openid="cust-openid")
        db.add(customer)
        db.flush()
        pet = Pet(customer_id=customer.id, name="豆豆", species="dog", gender="male", store="横岗店")
        db.add(pet)
        db.add_all([
            AdminUser(
                username="admin", password_hash=bcrypt.hash("test123456"),
                role="superadmin", store="", is_active=True,
            ),
            AdminUser(
                username="staff_hg", password_hash=bcrypt.hash("test123456"),
                role="staff", store="横岗店", display_name="横岗前台", is_active=True,
            ),
            AdminUser(
                username="wecom_hg", password_hash=bcrypt.hash("test123456"),
                role="staff", store="横岗店", wecom_userid="wecom-hg", is_active=True,
            ),
        ])
        db.commit()
        return customer.id, pet.id
    finally:
        db.close()


CUSTOMER_ID, PET_ID = _seed()
client = TestClient(app, follow_redirects=False)


def _login_admin():
    page = client.get("/admin/login")
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    login = client.post("/admin/login", data={
        "username": "admin", "password": "test123456", "csrf_token": token,
    })
    assert login.status_code == 303, login.text
    page = client.get("/admin/calendar")
    assert page.status_code == 200, page.text
    match = re.search(r'const CSRF = ("(?:\\.|[^"\\])*")', page.text)
    assert match, "日历页没有 CSRF"
    import json
    return json.loads(match.group(1))


CSRF = _login_admin()
main_module.wechat_code2session = lambda code: {"openid": f"openid-{code}"}


def _staff_headers():
    login = client.post("/api/staff-miniapp/login", json={
        "username": "staff_hg", "password": "test123456", "code": "hg",
    })
    assert login.status_code == 200, login.text
    return {"Authorization": f"Bearer {login.json()['token']}"}


STAFF = _staff_headers()


def _errors(store, day, clock, duration, category="beauty", service="犬洗护", exclude_id=None):
    db = _db()
    try:
        return main_module._availability_errors(
            db, store=store, appointment_date=day, appointment_time=clock,
            duration_minutes=duration, category=category, service_name=service,
            exclude_id=exclude_id,
        )
    finally:
        db.close()


def test_plain_day_stays_13_to_22():
    day = _day(2)
    short = _slots(HG, day, "犬洗护", 60)
    long = _slots(HG, day, "犬造型", 210)
    assert short[0] == "13:00"
    assert "09:00" not in short and "12:30" not in short
    assert short[-1] == "21:00"
    listed = client.get("/api/appointments/beauty-slots", params={
        "service": "犬洗护", "pet_size": "小型犬（4–10kg）", "coat_length": "短毛",
        "date": day, "store": HG,
    })
    assert listed.status_code == 200, listed.text
    assert listed.json()["work_window"] == {
        "start": "13:00", "end": "22:00", "early_shift": False, "day_off": False,
    }
    assert listed.json()["available_slots"][0] == "13:00"
    assert "18:30" in long and "19:00" not in long
    assert _errors(HG, day, "10:00", 60) == []


def test_early_shift_window_and_210_minutes():
    day = _day(3)
    _add_block(
        title="美容早班", block_date=day, store="横岗店", track="beauty",
        block_kind="early_shift", start_time="", end_time="",
    )
    hour = _slots(HG, day, "犬洗护", 60)
    long = _slots(HG, day, "犬造型", 210)
    assert hour[0] == "09:00"
    assert "08:30" not in hour
    assert "17:00" in hour and "17:30" not in hour
    assert "14:30" in long and "15:00" not in long
    assert "09:00" in long
    listed = client.get("/api/appointments/beauty-slots", params={
        "service": "犬造型", "pet_size": "大型犬（25kg 以上）", "coat_length": "短毛",
        "date": day, "store": HG,
    })
    assert listed.status_code == 200, listed.text
    assert listed.json()["work_window"]["early_shift"] is True
    assert listed.json()["work_window"]["start"] == "09:00"
    assert listed.json()["work_window"]["end"] == "18:00"
    assert "14:30" in listed.json()["available_slots"]
    assert "15:00" not in listed.json()["available_slots"]
    assert MESSAGE in _errors(HG, day, "08:30", 60)
    assert MESSAGE in _errors(HG, day, "15:00", 210)
    assert _errors(HG, day, "14:30", 210) == []
    dh = _slots(DH, day, "犬洗护", 60)
    assert dh[0] == "13:00" and "09:00" not in dh


def test_all_store_early_shift_and_rest_wins():
    day = _day(4)
    _add_block(
        title="美容早班", block_date=day, store="", track="beauty",
        block_kind="early_shift",
    )
    assert _slots(HG, day, "犬洗护", 60)[0] == "09:00"
    assert _slots(DH, day, "犬洗护", 60)[0] == "09:00"
    _add_block(title="美容师休息", block_date=day, store="横岗店", track="beauty", block_kind="")
    assert _slots(HG, day, "犬洗护", 60) == []
    assert _slots(DH, day, "犬洗护", 60)[0] == "09:00"
    errors = _errors(HG, day, "09:00", 60)
    assert errors and "美容师休息" in errors[0]
    assert MESSAGE not in errors[0]


def test_medical_lines_ignore_early_shift():
    day = _day(3)
    db = _db()
    try:
        for category in ("outpatient", "tnr", "surgery"):
            assert main_module._check_beauty_work_window(
                db, HG, day, "10:00", 60, category,
            ) is None
    finally:
        db.close()


def test_cancel_early_shift_restores_default_and_rest_can_still_be_set():
    day = _day(5)
    early = client.post("/api/staff-miniapp/calendar/beauty-early-shift", headers=STAFF, json={
        "date": day, "store": DH,
    })
    assert early.status_code == 200, early.text
    assert _slots(HG, day, "犬洗护", 60)[0] == "09:00"
    assert _slots(DH, day, "犬洗护", 60)[0] == "13:00"
    off = client.post("/api/staff-miniapp/calendar/beauty-day-off", headers=STAFF, json={"date": day})
    assert off.status_code == 200, off.text
    assert off.json()["already_exists"] is False
    assert _slots(HG, day, "犬洗护", 60) == []
    cancelled_off = client.post("/api/staff-miniapp/calendar/beauty-mark/cancel", headers=STAFF, json={
        "date": day, "kind": "day_off",
    })
    assert cancelled_off.status_code == 200, cancelled_off.text
    assert _slots(HG, day, "犬洗护", 60)[0] == "09:00"
    cancelled_early = client.post("/api/staff-miniapp/calendar/beauty-mark/cancel", headers=STAFF, json={
        "date": day, "kind": "early_shift",
    })
    assert cancelled_early.status_code == 200, cancelled_early.text
    assert _slots(HG, day, "犬洗护", 60)[0] == "13:00"


def test_setting_early_lists_outside_appointments_without_deleting():
    day = _day(6)
    early_id = _add_appt(
        appointment_date=day, appointment_time="08:30", duration_minutes=60,
        pet_name="豆豆", service_name="犬洗护", customer_name="不出现的姓名", phone="13800007777",
    )
    late_id = _add_appt(
        appointment_date=day, appointment_time="17:00", duration_minutes=90,
        pet_name="豆豆", service_name="犬造型",
    )
    inside_id = _add_appt(
        appointment_date=day, appointment_time="14:00", duration_minutes=60,
        pet_name="豆豆", service_name="犬洗护",
    )
    marked = client.post("/api/calendar/blocks/create", json={
        "csrf_token": CSRF, "date": day, "store": "横岗店", "block_kind": "early_shift",
    })
    assert marked.status_code == 200, marked.text
    body = marked.json()
    assert body["ok"] is True
    assert "不会自动取消或改约" in body["warning"]
    assert f"#{early_id}" in body["warning"] and f"#{late_id}" in body["warning"]
    assert f"#{inside_id}" not in body["warning"]
    assert "13800007777" not in body["warning"]
    assert "不出现的姓名" not in body["warning"]
    db = _db()
    try:
        kept = db.get(Appointment, early_id)
        assert kept.appointment_time == "08:30"
        assert db.get(Appointment, late_id).appointment_time == "17:00"
        assert db.query(Appointment).filter(Appointment.id.in_([early_id, late_id, inside_id])).count() == 3
    finally:
        db.close()


def test_setting_day_off_lists_existing_beauty_without_deleting():
    day = _day(7)
    appt_id = _add_appt(appointment_date=day, appointment_time="15:00", duration_minutes=60, store=DH)
    marked = client.post("/api/calendar/blocks/create", json={
        "csrf_token": CSRF, "date": day, "store": "东环店", "track": "beauty", "title": "美容师休息",
    })
    assert marked.status_code == 200, marked.text
    assert f"#{appt_id}" in marked.json()["warning"]
    assert "不会自动取消或改约" in marked.json()["warning"]
    db = _db()
    try:
        assert db.get(Appointment, appt_id).status == AppointmentStatus.confirmed.value
    finally:
        db.close()


def test_rest_suppresses_new_early_shift_but_keeps_the_record():
    day = _day(8)
    _add_block(title="美容师休息", block_date=day, store="", track="all", block_kind="")
    marked = client.post("/api/calendar/blocks/create", json={
        "csrf_token": CSRF, "date": day, "store": "横岗店", "block_kind": "early_shift",
    })
    assert marked.status_code == 200, marked.text
    assert marked.json()["day_off_active"] is True
    assert "当天已设美容师休息，早班不生效" in marked.json()["warning"]
    assert _slots(HG, day, "犬洗护", 60) == []
    db = _db()
    try:
        row = db.query(CalendarBlock).filter(
            CalendarBlock.block_date == day, CalendarBlock.block_kind == "early_shift",
        ).one()
        assert row.store == "横岗店"
    finally:
        db.close()


def test_staff_calendar_splits_closures_and_early_shifts():
    day = _day(9)
    _add_block(title="全店美容休", block_date=day, store="", track="beauty", block_kind="")
    _add_block(
        title="美容早班", block_date=_day(10), store="横岗店", track="beauty", block_kind="early_shift",
    )
    listed = client.get("/api/staff-miniapp/calendar", headers=STAFF, params={"start": day, "days": 2})
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert any(item["date"] == day and item["store"] == "" for item in body["blocks"])
    assert all(item["kind"] != "early_shift" for item in body["blocks"])
    assert any(item["date"] == _day(10) and item["kind"] == "early_shift" for item in body["early_shifts"])
    all_store = client.post("/api/staff-miniapp/calendar/beauty-mark/cancel", headers=STAFF, json={
        "date": day, "kind": "day_off",
    })
    assert all_store.status_code == 400
    assert "全部门店" in all_store.text


def test_manual_create_and_reschedule_honor_window_and_override():
    day = _day(11)
    _add_block(
        title="美容早班", block_date=day, store="横岗店", track="beauty", block_kind="early_shift",
    )
    common = {
        "csrf_token": CSRF, "category": "beauty", "service_name": "犬造型",
        "customer_name": "测试联系人", "phone": "13800008888", "pet_name": "豆豆",
        "pet_gender": "male", "store": HG, "appointment_date": day,
        "duration_minutes": "210", "no_archive": "1",
    }
    rejected = client.post("/admin/appointments/create", data={**common, "appointment_time": "15:00"})
    assert rejected.status_code == 303
    assert "当天为早班" in unquote(rejected.headers["location"])
    accepted = client.post("/admin/appointments/create", data={**common, "appointment_time": "14:30"})
    assert accepted.status_code == 303
    assert "appointment_ok=create" in accepted.headers["location"]
    plain = client.post("/admin/appointments/create", data={
        **common, "appointment_date": _day(2), "appointment_time": "10:00", "duration_minutes": "60",
    })
    assert plain.status_code == 303, plain.headers.get("location")
    assert "appointment_ok=create" in plain.headers["location"]

    appt_id = _add_appt(appointment_date=day, appointment_time="14:00", duration_minutes=60, category="grooming")
    blocked = client.post(f"/admin/appointments/{appt_id}/reschedule", data={
        "csrf_token": CSRF, "new_store": HG, "new_date": day, "new_time": "19:00",
        "new_duration": "60",
    })
    assert blocked.status_code == 303
    assert "当天为早班" in unquote(blocked.headers["location"])
    forced = client.post(f"/admin/appointments/{appt_id}/reschedule", data={
        "csrf_token": CSRF, "new_store": HG, "new_date": day, "new_time": "19:00",
        "new_duration": "60", "override": "on",
    })
    assert forced.status_code == 303
    assert "appointment_err" not in unquote(forced.headers["location"])
    db = _db()
    try:
        row = db.get(Appointment, appt_id)
        assert row.appointment_time == "19:00"
        audit = db.query(AuditLog).filter(AuditLog.action == "appointment_reschedule").order_by(AuditLog.id.desc()).first()
        assert audit and "override" in (audit.detail or "")
        assert "当天为早班" in (audit.detail or "")
    finally:
        db.close()

    another = _add_appt(appointment_date=day, appointment_time="10:00", duration_minutes=60)
    calendar_blocked = client.post(f"/api/calendar/appt/{another}/reschedule", json={
        "csrf_token": CSRF, "date": day, "time": "17:30",
    })
    assert calendar_blocked.json()["ok"] is False
    assert "当天为早班" in calendar_blocked.json()["error"]
    calendar_forced = client.post(f"/api/calendar/appt/{another}/reschedule", json={
        "csrf_token": CSRF, "date": day, "time": "17:30", "override": True,
    })
    assert calendar_forced.json()["ok"] is True


def test_staff_customer_and_wecom_writes_use_the_same_window():
    day = _day(12)
    _add_block(
        title="美容早班", block_date=day, store="横岗店", track="beauty", block_kind="early_shift",
    )
    created = client.post("/api/staff-miniapp/appointments", headers=STAFF, json={
        "category": "grooming", "service_name": "犬洗护",
        "customer_id": CUSTOMER_ID, "pet_id": PET_ID,
        "appointment_date": day, "appointment_time": "15:00", "duration_minutes": 60,
    })
    assert created.status_code == 200, created.text
    appt_id = created.json()["appointment"]["id"]
    moved = client.post(f"/api/staff-miniapp/appointments/{appt_id}/reschedule", headers=STAFF, json={
        "date": day, "time": "19:00",
    })
    assert moved.status_code == 400
    assert "当天为早班" in moved.text
    lengthened = client.post(f"/api/staff-miniapp/appointments/{appt_id}/service", headers=STAFF, json={
        "service_name": "犬造型", "duration": 210,
    })
    assert lengthened.status_code == 400
    assert "当天为早班" in lengthened.text

    pending = _add_appt(
        appointment_date=day, appointment_time="14:00", duration_minutes=60,
        status=AppointmentStatus.pending.value, wechat_openid="cust-openid",
        customer_id=CUSTOMER_ID, pet_id=PET_ID,
    )
    outpatient = _add_appt(
        appointment_date=day, appointment_time="11:00", duration_minutes=60,
        category="outpatient", service_name="复诊", status=AppointmentStatus.pending.value,
        wechat_openid="cust-openid", customer_id=CUSTOMER_ID, pet_id=PET_ID,
    )
    main_module.wechat_code2session = lambda code: {"openid": "cust-openid"}
    customer_blocked = client.post(f"/api/wechat/appointments/{pending}/update", json={
        "code": "login-code", "appointment_time": "20:00",
    })
    assert customer_blocked.status_code == 400
    assert "当天为早班" in customer_blocked.text
    customer_medical = client.post(f"/api/wechat/appointments/{outpatient}/update", json={
        "code": "login-code", "appointment_time": "10:00",
    })
    assert customer_medical.status_code == 200, customer_medical.text

    db = _db()
    try:
        rejected = tool_create_appointment(
            db, "wecom-hg", PET_ID, "beauty", day, "19:00",
            service_name="犬洗护", duration_minutes=60,
        )
        assert rejected.startswith("❌") and "当天为早班" in rejected
        pending_text = tool_create_appointment(
            db, "wecom-hg", PET_ID, "beauty", _day(2), "11:00",
            service_name="犬洗护", duration_minutes=60,
        )
        assert "即将新建预约" in pending_text
        medical = tool_create_appointment(
            db, "wecom-hg", PET_ID, "outpatient", day, "16:30",
            service_name="复诊", duration_minutes=30,
        )
        assert "即将新建预约" in medical
    finally:
        db.close()


def test_ai_cs_slots_booking_and_rules_follow_the_day():
    plain = _day(2)
    early = _day(3)
    ensured = client.post("/api/calendar/blocks/create", json={
        "csrf_token": CSRF, "date": early, "store": "横岗店", "block_kind": "early_shift",
    })
    assert ensured.status_code == 200, ensured.text
    slots = client.get("/api/ai-cs/slots/beauty", headers=KEY, params={
        "store": "横岗店", "date": plain, "service_name": "犬洗护",
        "pet_size": "小型犬（4–10kg）", "coat_length": "短毛",
    })
    assert slots.status_code == 200, slots.text
    assert slots.json()["rules"]["window"] == "13:00–22:00"
    assert "09:00" not in slots.json()["slots"]
    booked = client.post("/api/ai-cs/appointments", headers=KEY, json={
        "openid": "cust-openid", "store": "横岗店", "date": plain, "time": "09:00",
        "kind": "beauty", "pet_id": PET_ID, "service_name": "犬洗护",
        "pet_size": "小型犬（4–10kg）", "coat_length": "短毛",
    })
    assert booked.status_code == 400
    assert booked.json()["error_code"] == "outside_hours"
    assert "13:00–22:00" in booked.json()["message"]

    early_slots = client.get("/api/ai-cs/slots/beauty", headers=KEY, params={
        "store": "横岗店", "date": early, "service_name": "犬造型",
        "pet_size": "大型犬（25kg 以上）", "coat_length": "短毛",
    })
    assert early_slots.status_code == 200, early_slots.text
    assert early_slots.json()["rules"]["window"] == "09:00–18:00"
    names = early_slots.json()["slots"]
    assert "09:00" in names and "14:30" in names and "15:00" not in names
    too_late = client.post("/api/ai-cs/appointments", headers=KEY, json={
        "openid": "cust-openid", "store": "横岗店", "date": early, "time": "15:00",
        "kind": "beauty", "pet_id": PET_ID, "service_name": "犬造型",
        "pet_size": "大型犬（25kg 以上）", "coat_length": "短毛",
    })
    assert too_late.status_code == 400
    assert "当天为早班" in too_late.json()["message"]
    group = client.get("/api/ai-cs/slots/beauty", headers=KEY, params={
        "store": "横岗店", "date": early,
        "pets": '[{"service_name":"犬洗护","pet_size":"中大型犬（15–25kg）","coat_length":"短毛"},{"service_name":"犬洗护","pet_size":"中大型犬（15–25kg）","coat_length":"短毛"}]',
    })
    assert group.status_code == 200, group.text
    starts = [item["start"] for item in group.json()["groups"]]
    assert "15:00" in starts and "15:30" not in starts
    assert group.json()["rules"]["window"] == "09:00–18:00"


def test_partial_closure_and_cat_dryer_still_apply_inside_early_window():
    day = _day(13)
    _add_block(
        title="美容早班", block_date=day, store="横岗店", track="beauty", block_kind="early_shift",
    )
    _add_block(
        title="请假", block_date=day, store="横岗店", track="beauty",
        start_time="14:00", end_time="16:00", block_kind="",
    )
    open_slots = _slots(HG, day, "犬洗护", 60)
    assert "09:00" in open_slots and "13:00" in open_slots
    assert "14:00" not in open_slots and "15:30" not in open_slots
    assert "16:00" in open_slots
    _add_appt(
        appointment_date=day, appointment_time="09:00", duration_minutes=120,
        service_name="猫洗护", pet_name="小白",
    )
    after_cat = _slots(HG, day, "犬洗护", 60)
    assert "09:00" not in after_cat and "09:30" not in after_cat
    assert "10:00" in after_cat


def test_mobile_edit_uses_the_same_window_and_keeps_note_edits():
    day = _day(14)
    ensured = client.post("/api/calendar/blocks/create", json={
        "csrf_token": CSRF, "date": day, "store": "横岗店", "block_kind": "early_shift",
    })
    assert ensured.status_code == 200, ensured.text
    inside = _add_appt(appointment_date=day, appointment_time="14:00", duration_minutes=60)
    outside = _add_appt(appointment_date=day, appointment_time="19:00", duration_minutes=60)
    blocked = client.post(f"/m/appointment/{inside}/edit", data={
        "csrf_token": CSRF, "new_store": HG, "new_date": day, "new_time": "19:00",
        "new_duration": "60", "new_category": "beauty", "new_service_name": "犬洗护",
    })
    assert blocked.status_code == 303
    assert "当天为早班" in unquote(blocked.headers["location"])
    noted = client.post(f"/m/appointment/{outside}/edit", data={
        "csrf_token": CSRF, "new_store": HG, "new_date": day, "new_time": "19:00",
        "new_duration": "60", "new_category": "beauty", "new_service_name": "犬洗护",
        "new_notes": "只改备注",
    })
    assert noted.status_code == 303
    assert "当天为早班" not in unquote(noted.headers["location"])
    db = _db()
    try:
        assert db.get(Appointment, outside).notes == "只改备注"
        assert db.get(Appointment, inside).appointment_time == "14:00"
    finally:
        db.close()


def test_calendar_pages_show_early_shift_apart_from_closure():
    day = _day(3)
    ensured = client.post("/api/calendar/blocks/create", json={
        "csrf_token": CSRF, "date": day, "store": "横岗店", "block_kind": "early_shift",
    })
    assert ensured.status_code == 200, ensured.text
    page = client.get("/admin/calendar")
    assert "早班（09:00–18:00）" in page.text
    assert "取消这一天的美容早班" in page.text
    rules = client.get("/admin/appointments")
    assert rules.status_code == 200
    assert "09:00" in rules.text and "18:00" in rules.text
    day = _day(3)
    events = client.get("/api/calendar/events", params={"start": day, "end": day, "store": "横岗店"})
    assert events.status_code == 200, events.text
    kinds = [item.get("block_kind") for item in events.json()["blocks"]]
    assert "early_shift" in kinds
    mobile = client.get("/m/calendar")
    assert mobile.status_code == 200
    assert "美容早班 09:00–18:00" in mobile.text
