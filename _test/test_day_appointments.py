"""每日汇报只读当日预约：鉴权、日期门店筛选、排除已取消、以及返回里没有个人信息。"""

import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-day-appointments-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["SESSION_SECRET"] = "day-appointments-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"
os.environ["REPORTS_READONLY_TOKEN"] = "test-readonly-token"

from fastapi.testclient import TestClient

from app.database import SessionLocal, init_db
from app.main import _pwd_ctx, app
from app.models import AdminUser, Appointment, CalendarBlock, Customer, Pet

TOKEN = "test-readonly-token"
URL = "/api/reports/day-appointments"
DAY = "2026-11-08"
OTHER_DAY = "2026-11-09"
HG_FULL = "大风动物医院（横岗店）"
DH_FULL = "大风动物医院（东环店）"
SECRETS = [
    "机密客户张三",
    "PHONE13900001111",
    "机密宠物豆豆",
    "NOTEABCSECRET",
    "OPENIDSECRETXYZ",
    "PROXYNAMESECRET",
    "PROXYPHONESECRET",
    "东环机密客户",
    "东环机密电话",
    "东环机密宠物",
    "BLOCKTITLESECRET",
    "BLOCKNOTESECRET",
]
BANNED_KEYS = {
    "id", "name", "phone", "phones_extra", "customer_name", "pet_name",
    "customer_id", "pet_id", "notes", "note", "openid", "wechat_openid",
    "is_proxy", "proxy_name", "proxy_phone", "proxy_relation",
    "phone_number", "related_application_id", "blocks", "block",
}
ALLOWED_ITEM_KEYS = {
    "time", "duration_minutes", "store", "category", "category_label",
    "service_name", "status", "status_label",
}


def auth_headers(token=TOKEN):
    return {"X-Reports-Token": token}


def fetch(client, token=TOKEN, **params):
    headers = auth_headers(token) if token is not None else {}
    return client.get(URL, headers=headers, params=params)


def body_of(resp):
    assert resp.status_code == 200, resp.text[:500]
    return resp.json()


def csrf_from(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    if not match:
        match = re.search(r'value="([^"]+)"[^>]*name="csrf_token"', html)
    assert match, html[:500]
    return match.group(1)


def assert_public(payload):
    text = json.dumps(payload, ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in text, secret
    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                assert key.lower() not in BANNED_KEYS, key
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(payload)
    for item in payload["appointments"]:
        assert set(item) == ALLOWED_ITEM_KEYS, item.keys()


def add_appointment(db, **kwargs):
    row = Appointment(**kwargs)
    db.add(row)
    db.flush()
    return row


def seed():
    init_db()
    with SessionLocal() as db:
        db.add(AdminUser(
            username="day_appt_admin",
            password_hash=_pwd_ctx.hash("test123456"),
            role="superadmin",
            store="",
        ))
        customer = Customer(name="机密客户张三", phone="PHONE13900001111")
        east_customer = Customer(name="东环机密客户", phone="东环机密电话")
        db.add_all([customer, east_customer])
        db.flush()
        pet = Pet(customer_id=customer.id, name="机密宠物豆豆", species="cat", store="横岗店")
        east_pet = Pet(customer_id=east_customer.id, name="东环机密宠物", species="dog", store="东环店")
        db.add_all([pet, east_pet])
        db.flush()

        common = dict(
            customer_id=customer.id,
            pet_id=pet.id,
            customer_name="机密客户张三",
            phone="PHONE13900001111",
            pet_name="机密宠物豆豆",
            notes="NOTEABCSECRET",
            wechat_openid="OPENIDSECRETXYZ",
            is_proxy=True,
            proxy_name="PROXYNAMESECRET",
            proxy_phone="PROXYPHONESECRET",
            proxy_relation="家人",
        )
        add_appointment(
            db, category="outpatient", status="pending", service_name="门诊复查",
            store=HG_FULL, appointment_date=DAY, appointment_time="09:00",
            duration_minutes=30, **common,
        )
        add_appointment(
            db, category="surgery", status="confirmed", service_name="绝育手术",
            store=HG_FULL, appointment_date=DAY, appointment_time="10:30",
            duration_minutes=90, **common,
        )
        add_appointment(
            db, category="tnr", status="arrived", service_name="TNR 手术安排",
            store="横岗店", appointment_date=DAY, appointment_time="11:00",
            duration_minutes=60, **common,
        )
        add_appointment(
            db, category="beauty", status="completed", service_name="猫洗护",
            store=HG_FULL, appointment_date=DAY, appointment_time="14:00",
            duration_minutes=60, **common,
        )
        add_appointment(
            db, category="grooming", status="no_show", service_name="造型",
            store=HG_FULL, appointment_date=DAY, appointment_time="16:00",
            duration_minutes=45, **common,
        )
        add_appointment(
            db, category="washcare", status="cancelled", service_name="已取消洗护",
            store=HG_FULL, appointment_date=DAY, appointment_time="17:00",
            duration_minutes=30, **common,
        )
        add_appointment(
            db, category="outpatient", status="confirmed", service_name="次日门诊",
            store=HG_FULL, appointment_date=OTHER_DAY, appointment_time="09:30",
            duration_minutes=30, **common,
        )
        add_appointment(
            db,
            customer_id=east_customer.id,
            pet_id=east_pet.id,
            customer_name="东环机密客户",
            phone="东环机密电话",
            pet_name="东环机密宠物",
            notes="NOTEABCSECRET",
            wechat_openid="OPENIDSECRETXYZ",
            category="outpatient",
            status="confirmed",
            service_name="东环门诊",
            store=DH_FULL,
            appointment_date=DAY,
            appointment_time="15:00",
            duration_minutes=30,
        )
        db.add(CalendarBlock(
            title="BLOCKTITLESECRET",
            block_date=DAY,
            store="横岗店",
            notes="BLOCKNOTESECRET",
        ))
        db.commit()


def test_auth(client):
    params = {"date": DAY, "store": "全部"}
    missing = client.get(URL, params=params)
    assert missing.status_code == 401, missing.text
    wrong = fetch(client, token="wrong-token", **params)
    assert wrong.status_code == 401, wrong.text
    longer = fetch(client, token="test-readonly-token-extra", **params)
    assert longer.status_code == 401, longer.text

    page = client.get("/admin/login")
    logged = client.post("/admin/login", data={
        "username": "day_appt_admin",
        "password": "test123456",
        "csrf_token": csrf_from(page.text),
    }, follow_redirects=False)
    assert logged.status_code == 303, logged.text
    still_blocked = client.get(URL, params=params)
    assert still_blocked.status_code == 401, still_blocked.text
    allowed = fetch(client, **params)
    assert allowed.status_code == 200, allowed.text
    client.get("/admin/logout", follow_redirects=False)


def test_validation(client):
    missing_date = fetch(client, store="全部")
    assert missing_date.status_code == 400, missing_date.text
    assert missing_date.status_code < 500
    bad_format = fetch(client, date="2026/11/08", store="全部")
    assert bad_format.status_code == 400, bad_format.text
    invalid_day = fetch(client, date="2026-02-31", store="全部")
    assert invalid_day.status_code == 400, invalid_day.text
    bad_store = fetch(client, date=DAY, store="龙华店")
    assert bad_store.status_code == 400, bad_store.text
    empty_store_ok = fetch(client, date=DAY, store="")
    assert empty_store_ok.status_code == 200, empty_store_ok.text
    default_store = fetch(client, date=DAY)
    assert default_store.status_code == 200, default_store.text
    assert default_store.json()["store_filter"] == "all"


def test_list_by_date_and_store(client):
    everyone = body_of(fetch(client, date=DAY, store="全部"))
    assert everyone["read_only"] is True
    assert everyone["date"] == DAY
    assert everyone["timezone"] == "Asia/Shanghai"
    assert everyone["store_filter"] == "all"
    assert_public(everyone)
    statuses = [item["status"] for item in everyone["appointments"]]
    assert "cancelled" not in statuses
    assert set(statuses) == {"pending", "confirmed", "arrived", "completed", "no_show"}
    times = [item["time"] for item in everyone["appointments"]]
    assert times == ["09:00", "10:30", "11:00", "14:00", "15:00", "16:00"]
    labels = {item["status"]: item["status_label"] for item in everyone["appointments"]}
    assert labels["pending"] == "待确认"
    assert labels["confirmed"] == "已确认"
    assert labels["arrived"] == "已到店"
    assert labels["completed"] == "已完成"
    assert labels["no_show"] == "未到店"
    categories = {item["category"]: item["category_label"] for item in everyone["appointments"]}
    assert categories["outpatient"] == "门诊预约"
    assert categories["surgery"] == "手术预约"
    assert categories["tnr"] == "TNR 预约"
    assert categories["beauty"] == "美容预约"
    assert categories["grooming"] == "造型预约"
    stores = {item["store"] for item in everyone["appointments"]}
    assert stores == {"横岗店", "东环店"}
    services = {item["service_name"] for item in everyone["appointments"]}
    assert "已取消洗护" not in services
    assert "次日门诊" not in services
    assert "东环门诊" in services
    durations = {item["time"]: item["duration_minutes"] for item in everyone["appointments"]}
    assert durations["10:30"] == 90

    heng = body_of(fetch(client, date=DAY, store="横岗店"))
    assert heng["store_filter"] == "横岗店"
    assert_public(heng)
    assert all(item["store"] == "横岗店" for item in heng["appointments"])
    assert [item["time"] for item in heng["appointments"]] == ["09:00", "10:30", "11:00", "14:00", "16:00"]
    assert "东环门诊" not in {item["service_name"] for item in heng["appointments"]}

    heng_full = body_of(fetch(client, date=DAY, store=HG_FULL))
    assert heng_full["store_filter"] == "横岗店"
    assert [item["time"] for item in heng_full["appointments"]] == [
        item["time"] for item in heng["appointments"]
    ]

    dong = body_of(fetch(client, date=DAY, store="东环店"))
    assert dong["store_filter"] == "东环店"
    assert_public(dong)
    assert len(dong["appointments"]) == 1
    assert dong["appointments"][0]["service_name"] == "东环门诊"
    assert dong["appointments"][0]["store"] == "东环店"
    assert dong["appointments"][0]["status"] == "confirmed"

    other = body_of(fetch(client, date=OTHER_DAY, store="全部"))
    assert [item["service_name"] for item in other["appointments"]] == ["次日门诊"]
    empty = body_of(fetch(client, date="2026-11-10", store="全部"))
    assert empty["appointments"] == []


def main():
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)
    client.__enter__()
    try:
        seed()
        test_auth(client)
        print("  鉴权通过")
        test_validation(client)
        print("  参数校验通过")
        test_list_by_date_and_store(client)
        print("  按日期和门店列出预约通过")
    finally:
        client.__exit__(None, None, None)
    print("day appointments ok")


if __name__ == "__main__":
    main()
