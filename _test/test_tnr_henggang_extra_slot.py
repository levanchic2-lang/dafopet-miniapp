"""横岗店临时每日名额：默认每天 2 个，打开后每天 3 个，关闭后恢复 2 个。东环店始终 2 个。"""

import os
import re
import sys
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-henggang-extra-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(Path(TEMP_DIR.name) / "uploads")
os.environ["SESSION_SECRET"] = "tnr-henggang-extra-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient
from passlib.hash import bcrypt
from sqlalchemy import text

from app.database import SessionLocal, engine, init_db
import app.main as main_module
from app.main import _check_tnr_constraints, _tnr_daily_max, app
from app.models import AdminUser, Application, Appointment, AppointmentCategory, TnrStoreConfig


@asynccontextmanager
async def _test_lifespan(_app):
    yield


app.router.lifespan_context = _test_lifespan
init_db()

DH = "大风动物医院（东环店）"
HG = "大风动物医院（横岗店）"
DAY = (datetime.now().date() + timedelta(days=4)).isoformat()
DAY2 = (datetime.now().date() + timedelta(days=5)).isoformat()
OPENID = "openid-tnr-extra"
HG_INDEX = 1
DH_INDEX = 0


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


def _detail(response) -> str:
    body = response.json()
    detail = body.get("detail", body)
    if isinstance(detail, list):
        return str(detail)
    return str(detail)


def _application(db, nickname: str, store: str, phone: str) -> Application:
    row = Application(
        applicant_name="测试申请人",
        phone=phone,
        address="深圳",
        cat_nickname=nickname,
        cat_gender="female",
        clinic_store=store,
        status="approved",
        wechat_openid=OPENID,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _appt(db, store: str, day: str, when: str, status: str = "confirmed", pet: str = "猫") -> Appointment:
    row = Appointment(
        category=AppointmentCategory.tnr.value,
        status=status,
        service_name="TNR 手术安排",
        customer_name="测试申请人",
        phone="13800004000",
        pet_name=pet,
        pet_gender="female",
        store=store,
        appointment_date=day,
        appointment_time=when,
        duration_minutes=60,
        wechat_openid=OPENID,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _set_extra(enabled: bool) -> None:
    db = SessionLocal()
    try:
        cfg = db.query(TnrStoreConfig).filter(TnrStoreConfig.store_name == HG).first()
        if cfg is None:
            cfg = TnrStoreConfig(store_name=HG, tnr_monthly_quota=30, tnr_accepting=True)
            db.add(cfg)
        cfg.tnr_extra_daily_slot = enabled
        db.commit()
    finally:
        db.close()


def _login(client: TestClient) -> str:
    db = SessionLocal()
    try:
        if db.query(AdminUser).filter(AdminUser.username == "extra_admin").first() is None:
            db.add(AdminUser(
                username="extra_admin",
                password_hash=bcrypt.hash("test123456"),
                role="superadmin",
                store="",
                is_active=True,
            ))
            db.commit()
    finally:
        db.close()
    login_page = client.get("/admin/login")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', login_page.text)
    assert token, login_page.text[:500]
    logged_in = client.post("/admin/login", data={
        "username": "extra_admin",
        "password": "test123456",
        "csrf_token": token.group(1),
    }, follow_redirects=False)
    assert logged_in.status_code == 303, logged_in.text
    page = client.get("/admin/appointments")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert token, page.text[:500]
    return token.group(1)


def _payload(app_id: int, store: str, when: str, day: str, phone: str) -> dict:
    return {
        "code": "as-" + OPENID,
        "category": "tnr",
        "service_name": "TNR 手术安排",
        "customer_name": "测试申请人",
        "phone": phone,
        "pet_name": "小花",
        "pet_gender": "female",
        "store": store,
        "appointment_date": day,
        "appointment_time": when,
        "duration_minutes": 60,
        "related_application_id": app_id,
    }


def test_schema_has_extra_slot_default_off():
    with engine.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(tnr_store_configs)")).fetchall()}
    assert "tnr_extra_daily_slot" in cols
    db = SessionLocal()
    try:
        assert _tnr_daily_max(db, HG) == 2
        assert _tnr_daily_max(db, "横岗店") == 2
        assert _tnr_daily_max(db, DH) == 2
        cfg = db.query(TnrStoreConfig).filter(TnrStoreConfig.store_name == HG).first()
        assert cfg is not None
        assert bool(cfg.tnr_extra_daily_slot) is False
    finally:
        db.close()


def test_default_henggang_third_rejected_donghuan_always_two():
    db = SessionLocal()
    try:
        _appt(db, HG, DAY, "11:00", pet="横1")
        _appt(db, HG, DAY, "12:00", pet="横2")
        third = _check_tnr_constraints(
            db, category="tnr", store=HG, appointment_date=DAY, appointment_time="13:00",
        )
        assert third and "每日上限 2" in third
        cancelled = _appt(db, HG, DAY, "14:00", status="cancelled", pet="横取消")
        noshow = _appt(db, HG, DAY, "15:00", status="no_show", pet="横爽约")
        still = _check_tnr_constraints(
            db, category="tnr", store=HG, appointment_date=DAY, appointment_time="13:00",
        )
        assert still and "每日上限 2" in still
        db.delete(cancelled)
        db.delete(noshow)
        db.commit()

        _appt(db, DH, DAY, "13:00", pet="东1")
        _appt(db, DH, DAY, "14:00", pet="东2")
        dong_third = _check_tnr_constraints(
            db, category="tnr", store=DH, appointment_date=DAY, appointment_time="15:00",
        )
        assert dong_third and "每日上限 2" in dong_third
    finally:
        db.close()


def test_open_allows_third_rejects_fourth_then_close_restores():
    _set_extra(True)
    db = SessionLocal()
    try:
        assert _tnr_daily_max(db, HG) == 3
        assert _tnr_daily_max(db, DH) == 2
        third = _check_tnr_constraints(
            db, category="tnr", store=HG, appointment_date=DAY, appointment_time="13:00",
        )
        assert third is None
        _appt(db, HG, DAY, "13:00", pet="横3")
        fourth = _check_tnr_constraints(
            db, category="tnr", store=HG, appointment_date=DAY, appointment_time="14:00",
        )
        assert fourth and "每日上限 3" in fourth
        dong_third = _check_tnr_constraints(
            db, category="tnr", store=DH, appointment_date=DAY, appointment_time="15:00",
        )
        assert dong_third and "每日上限 2" in dong_third
        kept_ids = [
            row.id for row in db.query(Appointment).filter(
                Appointment.store == HG,
                Appointment.appointment_date == DAY,
                Appointment.status == "confirmed",
            ).all()
        ]
        assert len(kept_ids) == 3
    finally:
        db.close()

    _set_extra(False)
    db = SessionLocal()
    try:
        assert _tnr_daily_max(db, HG) == 2
        still_three = db.query(Appointment).filter(
            Appointment.store == HG,
            Appointment.appointment_date == DAY,
            Appointment.status == "confirmed",
        ).count()
        assert still_three == 3
        blocked = _check_tnr_constraints(
            db, category="tnr", store=HG, appointment_date=DAY, appointment_time="14:00",
        )
        assert blocked and "每日上限 2" in blocked
        other_day = _check_tnr_constraints(
            db, category="tnr", store=HG, appointment_date=DAY2, appointment_time="11:00",
        )
        assert other_day is None
    finally:
        db.close()


def test_donghuan_extra_flag_does_not_raise_limit():
    db = SessionLocal()
    try:
        cfg = db.query(TnrStoreConfig).filter(TnrStoreConfig.store_name == DH).first()
        if cfg is None:
            cfg = TnrStoreConfig(store_name=DH, tnr_monthly_quota=30, tnr_accepting=True)
            db.add(cfg)
        cfg.tnr_extra_daily_slot = True
        db.commit()
        assert _tnr_daily_max(db, DH) == 2
        blocked = _check_tnr_constraints(
            db, category="tnr", store=DH, appointment_date=DAY, appointment_time="15:00",
        )
        assert blocked and "每日上限 2" in blocked
        cfg.tnr_extra_daily_slot = False
        db.commit()
    finally:
        db.close()


def test_http_toggle_page_create_and_reschedule():
    _set_extra(False)
    client = TestClient(app)
    token = _login(client)

    page = client.get("/admin/appointments")
    assert page.status_code == 200, page.text[:400]
    html = page.text
    assert "开启临时名额" in html
    assert f"/admin/tnr-quota/{HG_INDEX}/extra-daily" in html
    assert f"/admin/tnr-quota/{DH_INDEX}/extra-daily" not in html
    assert "横岗店每日上限 2 台" in html
    assert "点击关闭预约" in html

    denied_dh = client.post(
        f"/admin/tnr-quota/{DH_INDEX}/extra-daily",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert denied_dh.status_code == 400

    opened = client.post(
        f"/admin/tnr-quota/{HG_INDEX}/extra-daily",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert opened.status_code == 302, opened.text
    refreshed = client.get("/admin/appointments")
    assert "关闭临时名额" in refreshed.text
    assert "临时名额已开启" in refreshed.text
    assert "横岗店每日上限 3 台" in refreshed.text
    db = SessionLocal()
    try:
        cfg = db.query(TnrStoreConfig).filter(TnrStoreConfig.store_name == HG).first()
        assert cfg is not None and bool(cfg.tnr_extra_daily_slot) is True
        assert bool(cfg.tnr_accepting) is True
    finally:
        db.close()

    db = SessionLocal()
    try:
        apps = [
            _application(db, f"客{i}", HG, f"1380000410{i}")
            for i in range(4)
        ]
        app_ids = [row.id for row in apps]
        phones = [row.phone for row in apps]
        mover = _application(db, "改约猫", HG, "13800004199")
        mover_id = mover.id
    finally:
        db.close()

    times = ["11:00", "12:00", "13:00", "14:00"]
    created_ids = []
    for idx in range(3):
        created = client.post(
            "/api/appointments/create",
            json=_payload(app_ids[idx], HG, times[idx], DAY2, phones[idx]),
        )
        assert created.status_code == 200, created.text
        created_ids.append(created.json()["appointment"]["id"])
    fourth = client.post(
        "/api/appointments/create",
        json=_payload(app_ids[3], HG, times[3], DAY2, phones[3]),
    )
    assert fourth.status_code == 400, fourth.text
    assert "每日上限 3" in _detail(fourth)

    token = _login(client)
    admin_fourth = client.post("/admin/appointments/create", data={
        "csrf_token": token,
        "category": "tnr",
        "service_name": "TNR 手术安排",
        "customer_name": "代约客户",
        "phone": "13800004200",
        "pet_name": "代约猫",
        "pet_gender": "female",
        "store": HG,
        "appointment_date": DAY2,
        "appointment_time": "14:00",
        "duration_minutes": "60",
        "notes": "",
        "redirect_after": "admin",
    }, follow_redirects=False)
    assert admin_fourth.status_code in (303, 400)
    if admin_fourth.status_code == 303:
        loc = admin_fourth.headers.get("location", "")
        assert "err=" in loc or "每日上限" in loc
    else:
        assert "每日上限 3" in admin_fourth.text

    mover_created = client.post(
        "/api/appointments/create",
        json=_payload(mover_id, HG, "11:00", DAY, "13800004199"),
    )
    # DAY 已有 3 个有效横岗预约，改约入口同样受上限约束
    assert mover_created.status_code == 400, mover_created.text

    close = client.post(
        f"/admin/tnr-quota/{HG_INDEX}/extra-daily",
        data={"csrf_token": token},
        follow_redirects=False,
    )
    assert close.status_code == 302
    closed_page = client.get("/admin/appointments")
    assert "开启临时名额" in closed_page.text
    assert "横岗店每日上限 2 台" in closed_page.text

    db = SessionLocal()
    try:
        kept = db.query(Appointment).filter(
            Appointment.store == HG,
            Appointment.appointment_date == DAY2,
            Appointment.status.notin_(["cancelled", "no_show"]),
        ).count()
        assert kept == 3
        cfg = db.query(TnrStoreConfig).filter(TnrStoreConfig.store_name == HG).first()
        assert cfg is not None and bool(cfg.tnr_extra_daily_slot) is False
    finally:
        db.close()

    blocked_after_close = client.post(
        "/api/appointments/create",
        json=_payload(app_ids[3], HG, "14:00", DAY2, phones[3]),
    )
    assert blocked_after_close.status_code == 400, blocked_after_close.text
    assert "每日上限 2" in _detail(blocked_after_close)

    token = _login(client)
    reschedule = client.post(
        f"/admin/appointments/{created_ids[0]}/reschedule",
        data={
            "csrf_token": token,
            "next": "/admin/appointments",
            "new_date": DAY2,
            "new_time": "15:00",
        },
        follow_redirects=False,
    )
    # 同日改到空时段：当天已有 3 个，关闭后上限 2，应拒绝（排除自身后仍有 2 个）
    assert reschedule.status_code in (303, 400)
    if reschedule.status_code == 303:
        loc = reschedule.headers.get("location", "")
        assert "err=" in loc
    db = SessionLocal()
    try:
        row = db.get(Appointment, created_ids[0])
        assert row is not None
        assert row.appointment_time == "11:00"
        same_day = db.query(Appointment).filter(
            Appointment.store == HG,
            Appointment.appointment_date == DAY2,
            Appointment.status.notin_(["cancelled", "no_show"]),
        ).count()
        assert same_day == 3
    finally:
        db.close()


if __name__ == "__main__":
    test_schema_has_extra_slot_default_off()
    test_default_henggang_third_rejected_donghuan_always_two()
    test_open_allows_third_rejects_fourth_then_close_restores()
    test_donghuan_extra_flag_does_not_raise_limit()
    test_http_toggle_page_create_and_reschedule()
    print("ok")
