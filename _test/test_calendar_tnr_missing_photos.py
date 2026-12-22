"""日历「TNR 待传照」抽屉接口 + 日历跳转 /admin?q={id} 精准定位。"""

import os
import re
import sys
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-missing-photos-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(Path(TEMP_DIR.name) / "uploads")
os.environ["SESSION_SECRET"] = "tnr-missing-photos-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient
from passlib.hash import bcrypt

from app.database import Base, SessionLocal, engine
from app.main import _tnr_missing_after_photos, app
from app.models import AdminUser, Application, Appointment, MediaFile


@asynccontextmanager
async def _test_lifespan(_app):
    yield


app.router.lifespan_context = _test_lifespan
Base.metadata.create_all(bind=engine)

DH = "大风动物医院（东环店）"
HG = "大风动物医院（横岗店）"
TODAY = datetime.now().date()


def _day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


def _app(db, status: str, store: str = DH, nickname: str = "", **extra) -> Application:
    row = Application(
        applicant_name="待传照申请人",
        phone="13800005555",
        address="深圳",
        cat_nickname=nickname or "测试猫",
        cat_gender="female",
        clinic_store=store,
        status=status,
        **extra,
    )
    db.add(row)
    db.flush()
    return row


def _appt(db, app_row, day: str, store: str = DH, status: str = "confirmed",
          category: str = "tnr", time: str = "14:00") -> Appointment:
    row = Appointment(
        category=category,
        status=status,
        service_name="TNR 手术安排",
        customer_name="待传照申请人",
        phone="13800005555",
        pet_name="小花",
        pet_gender="female",
        store=store,
        appointment_date=day,
        appointment_time=time,
        duration_minutes=60,
        related_application_id=app_row.id if app_row is not None else None,
    )
    db.add(row)
    db.flush()
    return row


def _media(db, app_row, kind: str = "surgery_after", **extra) -> MediaFile:
    row = MediaFile(application_id=app_row.id, kind=kind, stored_path="/tmp/x.jpg", **extra)
    db.add(row)
    db.flush()
    return row


def _seed() -> dict:
    db = SessionLocal()
    try:
        ids = {}
        a = _app(db, "scheduled")
        _appt(db, a, _day(-5))
        ids["overdue"] = a.id

        a = _app(db, "arrived_verified", store=HG)
        _appt(db, a, _day(0), store=HG)
        ids["today_hg"] = a.id

        a = _app(db, "scheduled")
        _appt(db, a, _day(1))
        ids["future"] = a.id

        a = _app(db, "scheduled")
        _appt(db, a, _day(-3), status="cancelled")
        _appt(db, a, _day(-2), status="no_show")
        ids["cancelled_appt"] = a.id

        a = _app(db, "surgery_completed")
        _appt(db, a, _day(-4))
        ids["completed"] = a.id

        a = _app(db, "scheduled")
        _appt(db, a, _day(-6))
        _media(db, a, "surgery_before")
        _media(db, a, "surgery_after")
        ids["has_after"] = a.id

        a = _app(db, "scheduled")
        _appt(db, a, _day(-7))
        _media(db, a, "surgery_after", is_current=False)
        _media(db, a, "surgery_after", restart_pending=True)
        ids["stale_after_only"] = a.id

        a = _app(db, "scheduled")
        _appt(db, a, _day(-8), category="outpatient")
        ids["outpatient"] = a.id

        a = _app(db, "scheduled")
        _appt(db, a, _day(-40), time="10:00")
        _appt(db, a, _day(-10), time="15:00")
        _appt(db, a, _day(-10), time="11:00")
        ids["dup"] = a.id

        a = _app(db, "approved")
        _appt(db, a, _day(-45))
        ids["old45"] = a.id

        a = _app(db, "quarantined")
        _appt(db, a, _day(-20))
        ids["quarantined"] = a.id

        a = _app(db, "rejected", store=HG)
        _appt(db, a, _day(-15), store=HG)
        ids["rejected"] = a.id

        orphan = _appt(db, None, _day(-2))
        ids["orphan_appt"] = orphan.id
        db.commit()
        return ids
    finally:
        db.close()


IDS = _seed()


def _app_ids(rows) -> list:
    return [r["app_id"] for r in rows]


def _mine(rows) -> list:
    mine = set(v for k, v in IDS.items() if k != "orphan_appt")
    return [r for r in rows if r["app_id"] in mine]


def _login(client: TestClient, username: str, role: str = "superadmin", store: str = "") -> None:
    db = SessionLocal()
    try:
        if db.query(AdminUser).filter(AdminUser.username == username).first() is None:
            db.add(AdminUser(
                username=username,
                password_hash=bcrypt.hash("test123456"),
                role=role,
                store=store,
                is_active=True,
            ))
            db.commit()
    finally:
        db.close()
    page = client.get("/admin/login")
    token = re.search(r'name="csrf_token"\s+value="([^"]+)"', page.text)
    assert token, page.text[:300]
    resp = client.post("/admin/login", data={
        "username": username, "password": "test123456", "csrf_token": token.group(1),
    }, follow_redirects=False)
    assert resp.status_code == 303, resp.text[:300]


def test_main_list_filters_and_dedup():
    db = SessionLocal()
    try:
        data = _tnr_missing_after_photos(db)
    finally:
        db.close()
    assert data["count"] == len(data["items"])
    ids = _app_ids(_mine(data["items"]))
    expected = {IDS["overdue"], IDS["today_hg"], IDS["stale_after_only"], IDS["dup"], IDS["old45"]}
    assert set(ids) == expected
    assert len(ids) == len(set(ids)), "同一申请只能出现一次"
    for k in ("future", "cancelled_appt", "completed", "has_after", "outpatient", "quarantined", "rejected"):
        assert IDS[k] not in ids, k

    by_id = {r["app_id"]: r for r in data["items"]}
    dup = by_id[IDS["dup"]]
    assert dup["date"] == _day(-10) and dup["time"] == "15:00"
    assert dup["days_overdue"] == 10 and not dup["is_today"]
    today_row = by_id[IDS["today_hg"]]
    assert today_row["is_today"] and today_row["days_overdue"] == 0
    assert today_row["store_short"] == "横岗店"
    assert today_row["app_status_zh"] == "到院已核对"
    assert today_row["appt_status_zh"] == "已确认"
    assert today_row["customer_name"] and today_row["phone"] and today_row["pet_name"]
    assert by_id[IDS["overdue"]]["url"] == f"/admin?q={IDS['overdue']}#app-{IDS['overdue']}"

    dates = [r["date"] for r in data["items"]]
    assert dates == sorted(dates), "按预约日期从旧到新"


def test_others_bucket_not_counted():
    db = SessionLocal()
    try:
        data = _tnr_missing_after_photos(db)
    finally:
        db.close()
    assert data["others_count"] == len(data["others"])
    other_apps = _app_ids(data["others"])
    assert IDS["quarantined"] in other_apps
    assert IDS["rejected"] in other_apps
    orphan = [r for r in data["others"] if r["appt_id"] == IDS["orphan_appt"]]
    assert len(orphan) == 1
    assert orphan[0]["app_id"] is None and orphan[0]["url"] == ""
    assert orphan[0]["reason"] == "未关联申请"
    main_appt_ids = {r["appt_id"] for r in data["items"]}
    assert IDS["orphan_appt"] not in main_appt_ids
    assert IDS["quarantined"] not in _app_ids(data["items"])
    quarantined = [r for r in data["others"] if r["app_id"] == IDS["quarantined"]][0]
    assert quarantined["url"] == f"/admin?q={IDS['quarantined']}#app-{IDS['quarantined']}"


def test_store_and_range_filters():
    db = SessionLocal()
    try:
        dh = _tnr_missing_after_photos(db, store="东环店")
        dh_full = _tnr_missing_after_photos(db, store=DH)
        hg = _tnr_missing_after_photos(db, store="横岗店")
        recent = _tnr_missing_after_photos(db, days=30)
    finally:
        db.close()
    assert all(r["store_short"] == "东环店" for r in dh["items"] + dh["others"])
    assert _app_ids(dh["items"]) == _app_ids(dh_full["items"])
    assert IDS["today_hg"] not in _app_ids(dh["items"])
    assert IDS["today_hg"] in _app_ids(hg["items"])
    assert IDS["overdue"] not in _app_ids(hg["items"])
    assert IDS["rejected"] in _app_ids(hg["others"])

    recent_ids = _app_ids(recent["items"])
    assert IDS["old45"] not in recent_ids
    assert IDS["dup"] in recent_ids and IDS["overdue"] in recent_ids
    assert all(r["days_overdue"] <= 30 for r in recent["items"] + recent["others"])


def test_http_auth_store_scope_and_after_upload_removal():
    anon = TestClient(app)
    denied = anon.get("/api/calendar/tnr-missing-photos")
    assert denied.status_code in (401, 303), denied.status_code

    client = TestClient(app)
    _login(client, "tnr_photo_admin")
    resp = client.get("/api/calendar/tnr-missing-photos")
    assert resp.status_code == 200, resp.text[:300]
    before = resp.json()
    assert IDS["overdue"] in _app_ids(before["items"])

    resp30 = client.get("/api/calendar/tnr-missing-photos?range=30d&store=东环店")
    assert resp30.status_code == 200
    body30 = resp30.json()
    assert IDS["old45"] not in _app_ids(body30["items"])
    assert IDS["today_hg"] not in _app_ids(body30["items"])

    db = SessionLocal()
    try:
        _media(db, db.get(Application, IDS["overdue"]), "surgery_after")
        db.commit()
    finally:
        db.close()
    after = client.get("/api/calendar/tnr-missing-photos").json()
    assert IDS["overdue"] not in _app_ids(after["items"])
    assert after["count"] == before["count"] - 1

    staff = TestClient(app)
    _login(staff, "tnr_photo_hg_staff", role="staff", store="横岗店")
    scoped = staff.get("/api/calendar/tnr-missing-photos?store=东环店").json()
    assert all(r["store_short"] == "横岗店" for r in scoped["items"] + scoped["others"])
    assert IDS["today_hg"] in _app_ids(scoped["items"])


def test_admin_q_focuses_old_application_and_calendar_links():
    db = SessionLocal()
    try:
        old = _app(db, "surgery_completed", nickname="很旧的申请")
        old.created_at = datetime.utcnow() - timedelta(days=400)
        db.flush()
        old_id = old.id
        for i in range(60):
            row = Application(
                applicant_name=f"新申请{i}",
                phone=f"139{old_id}{i:03d}",
                address="深圳",
                cat_gender="male",
                clinic_store=DH,
                status="surgery_completed",
            )
            db.add(row)
        db.commit()
    finally:
        db.close()

    client = TestClient(app)
    _login(client, "tnr_photo_admin")
    page = client.get(f"/admin?q={old_id}")
    assert page.status_code == 200, page.text[:300]
    card_ids = [int(x) for x in re.findall(r'class="card" id="app-(\d+)"', page.text)]
    assert card_ids, "列表应有申请卡片"
    assert card_ids[0] == old_id, "按 id 精确命中的申请排第一，不会掉到第 2 页"
    assert len(card_ids) == 50
    assert "tnr-focus" in page.text

    cal = client.get("/admin/calendar")
    assert cal.status_code == 200
    assert 'id="tnr-photo-btn"' in cal.text
    assert 'id="tnr-drawer"' in cal.text
    assert "/admin?q=${appt.related_app_id}#app-${appt.related_app_id}" in cal.text
    assert "/admin#app-${appt.related_app_id}" not in cal.text


if __name__ == "__main__":
    test_main_list_filters_and_dedup()
    test_others_bucket_not_counted()
    test_store_and_range_filters()
    test_http_auth_store_scope_and_after_upload_removal()
    test_admin_q_focuses_old_application_and_calendar_links()
    print("ok")
