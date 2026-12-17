"""处方住院：列表、统计口径，以及开方前的已有住院单提示。"""

import os
import re
import sys
import tempfile
import uuid
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-rx-hosp-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["SESSION_SECRET"] = "rx-hosp-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"
os.environ["ADMIN_PASSWORD"] = "rx-hosp-admin"
os.environ["REPORTS_READONLY_TOKEN"] = "rx-hosp-token"

from fastapi.testclient import TestClient

from app.database import SessionLocal, init_db
from app.main import _pwd_ctx, app
from app.models import (
    AdminUser,
    Customer,
    Hospitalization,
    InventoryItem,
    Invoice,
    InvoiceItem,
    Pet,
    Prescription,
    PrescriptionItem,
    Visit,
)
from app.services.business_summary import build_business_summary
from app.services.prescription_hospitalization import is_hospitalization_item_name

DAY = "2031-04-02"


def bj_utc(hour=10):
    return datetime(2031, 4, 2, hour, 0) - timedelta(hours=8)


def token():
    return uuid.uuid4().hex


def test_name_is_exact():
    assert is_hospitalization_item_name("住院")
    assert is_hospitalization_item_name(" 住院 ")
    assert is_hospitalization_item_name("\u3000住院")
    assert not is_hospitalization_item_name("猫住院")
    assert not is_hospitalization_item_name("犬住院＜5kg")
    assert not is_hospitalization_item_name("住院部罐头")
    assert not is_hospitalization_item_name("护理等级")
    assert not is_hospitalization_item_name("住院护理")


def csrf_from(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, html[:400]
    return match.group(1)


def login(client, username, password):
    page = client.get("/admin/login")
    client.post("/admin/login", data={
        "username": username,
        "password": password,
        "csrf_token": csrf_from(page.text),
    }, follow_redirects=False)


def add_visit(db, customer, pet, store):
    visit = Visit(
        customer_id=customer.id, pet_id=pet.id, visit_date=DAY,
        store=store, status="open", vet_name="演示医生",
    )
    db.add(visit)
    db.flush()
    return visit


def add_rx(db, visit, customer, pet, lines, status="issued", prescribed_date=DAY):
    presc = Prescription(
        visit_id=visit.id if visit else None,
        customer_id=customer.id, pet_id=pet.id,
        prescribed_date=prescribed_date, vet_name="演示医生",
        status=status, total_amount=sum(qty * price for _, qty, price, _item in lines),
        created_by="demo",
    )
    db.add(presc)
    db.flush()
    for name, qty, price, item in lines:
        db.add(PrescriptionItem(
            prescription_id=presc.id,
            item_id=item.id if item else None,
            drug_name=name,
            quantity_num=qty,
            unit_price=price,
            subtotal=round(qty * price, 2),
            item_unit="天",
        ))
    db.flush()
    return presc


def add_hosp(db, visit, customer, pet, status, store):
    row = Hospitalization(
        pet_id=pet.id, customer_id=customer.id,
        visit_id=visit.id if visit else None,
        store=store, status=status, admitted_at=bj_utc(),
        billing_days=4, daily_rate_override=80, rate_label="猫住院",
        staff_token=token(), owner_token=token(), created_by="demo",
    )
    db.add(row)
    db.flush()
    return row


def seed(db):
    stay_item = InventoryItem(
        name="住院", category="nursing", order_type="prescription",
        is_service=True, unit="天", sell_price=80, store="横岗店",
    )
    east_item = InventoryItem(
        name="住院", category="nursing", order_type="prescription",
        is_service=True, unit="天", sell_price=70, store="东环店",
    )
    can = InventoryItem(
        name="住院部罐头", category="product", order_type="product",
        unit="罐", sell_price=15, store="横岗店",
    )
    old_cat = InventoryItem(
        name="猫住院", category="nursing", order_type="manual",
        is_service=True, unit="天", sell_price=60, store="横岗店",
    )
    db.add_all([stay_item, east_item, can, old_cat])
    db.flush()

    owner_a = Customer(name="演示主人甲", phone="13800001111")
    owner_b = Customer(name="演示主人乙", phone="13800002222")
    owner_c = Customer(name="演示主人丙", phone="13800003333")
    db.add_all([owner_a, owner_b, owner_c])
    db.flush()
    cat = Pet(customer_id=owner_a.id, name="演示猫圆圆", species="cat", store="横岗店")
    dog = Pet(customer_id=owner_b.id, name="演示犬球球", species="dog", store="横岗店")
    east = Pet(customer_id=owner_c.id, name="演示猫东东", species="cat", store="东环店")
    db.add_all([cat, dog, east])
    db.flush()

    visit_plain = add_visit(db, owner_a, cat, "横岗店")
    visit_both = add_visit(db, owner_b, dog, "横岗店")
    visit_cancel = add_visit(db, owner_a, cat, "横岗店")
    visit_multi = add_visit(db, owner_a, cat, "横岗店")
    visit_twice_a = add_visit(db, owner_a, cat, "横岗店")
    visit_twice_b = add_visit(db, owner_a, cat, "横岗店")
    visit_east = add_visit(db, owner_c, east, "东环店")
    visit_noise = add_visit(db, owner_a, cat, "横岗店")

    plain = add_rx(db, visit_plain, owner_a, cat, [("住院", 11, 80, stay_item)])
    both = add_rx(db, visit_both, owner_b, dog, [("住院", 5, 80, stay_item)])
    add_hosp(db, visit_both, owner_b, dog, "admitted", "横岗店")
    cancelled = add_hosp(db, visit_cancel, owner_a, cat, "cancelled", "横岗店")
    add_rx(db, visit_cancel, owner_a, cat, [("住院", 2, 80, stay_item)])
    add_rx(db, visit_multi, owner_a, cat, [
        ("住院", 3, 80, stay_item),
        ("住院", 2, 70, stay_item),
    ])
    add_rx(db, visit_twice_a, owner_a, cat, [("住院", 1, 80, stay_item)])
    add_rx(db, visit_twice_b, owner_a, cat, [("住院", 4, 80, stay_item)])
    add_rx(db, visit_east, owner_c, east, [("住院", 6, 70, east_item)])
    add_rx(db, visit_noise, owner_a, cat, [
        ("猫住院", 8, 60, old_cat),
        ("住院部罐头", 2, 15, can),
        ("护理等级", 1, 40, None),
    ], status="issued")
    add_rx(db, visit_plain, owner_a, cat, [("住院", 9, 80, stay_item)], status="draft")
    add_rx(db, visit_plain, owner_a, cat, [("住院", 7, 80, stay_item)], status="voided")

    invoice = Invoice(
        customer_id=owner_a.id, pet_id=cat.id, store="横岗店",
        invoice_date=DAY, subtotal=880, total_amount=880,
        payment_status="paid", payment_method="cash", paid_at=bj_utc(),
    )
    db.add(invoice)
    db.flush()
    db.add(InvoiceItem(
        invoice_id=invoice.id, ref_type="prescription", ref_id=plain.id,
        description="住院", quantity=11, unit_price=80, subtotal=880,
    ))
    db.add(AdminUser(
        username="east_staff",
        password_hash=_pwd_ctx.hash("east-pass-123"),
        role="staff",
        store="东环店",
    ))
    db.commit()
    return {
        "plain_id": plain.id,
        "both_id": both.id,
        "cancelled_id": cancelled.id,
        "cat_id": cat.id,
        "dog_id": dog.id,
        "visit_plain": visit_plain.id,
        "visit_both": visit_both.id,
        "visit_cancel": visit_cancel.id,
        "owner_a": owner_a.id,
        "stay_item": stay_item.id,
    }


def assert_script_once(html: str, pet_id: int):
    """处方页脚本以前嵌在 body 里，基础模板会再输出一次，监听和弹层都变成两份。"""
    assert html.count("function addDrugRow") == 1
    assert html.count("var _drugRowCount") == 1
    assert html.count("function queueRxHospResubmit") == 1
    assert html.count('id="presc-form"') == 1
    assert html.count('id="preview-modal"') == 1
    assert html.count('id="tpl-picker-modal"') == 1
    assert html.count('id="other-presc-modal"') == 1
    assert html.count('id="save-tpl-modal"') == 1
    main_end = html.find("</main>")
    script_at = html.find("function addDrugRow")
    assert main_end > 0 and script_at > main_end
    assert html.count(f"const PRESC_PET_ID = {pet_id};") == 1


def operations_on(payload, day=DAY):
    for bucket in payload["buckets"]:
        if bucket["period_start"] == day:
            return bucket["operations"], bucket["revenue"]
    raise AssertionError(day)


def test_statistics_and_board_and_warning():
    init_db()
    with SessionLocal() as db:
        ids = seed(db)

    with SessionLocal() as db:
        everyone = build_business_summary(
            db, date_from=DAY, date_to=DAY, store="全部", grain="day",
        )
    ops, revenue = operations_on(everyone)
    # 11 + 2（取消的正式单不算占用）+ 3+2 + 1 + 4 + 东环 6。同一病例已有在院单的 5 天不计入。
    assert ops["prescription_hospitalization_count"] == 6
    assert ops["prescription_hospitalization_days"] == 29
    assert ops["hospitalization_admit_count"] == 1
    categories = {row["ref_type"]: row["amount"] for row in revenue["by_category"]}
    assert categories.get("prescription") == 880
    assert "hospitalization" not in categories
    text = str(everyone)
    assert "13800001111" not in text
    assert "演示猫圆圆" not in text

    with SessionLocal() as db:
        heng = build_business_summary(
            db, date_from=DAY, date_to=DAY, store="横岗店", grain="day",
        )
    heng_ops, _heng_revenue = operations_on(heng)
    assert heng_ops["prescription_hospitalization_count"] == 5
    assert heng_ops["prescription_hospitalization_days"] == 23

    with SessionLocal() as edit_db:
        row = edit_db.query(PrescriptionItem).filter(
            PrescriptionItem.prescription_id == ids["plain_id"],
            PrescriptionItem.drug_name == "住院",
        ).one()
        row.quantity_num = 12
        row.subtotal = 960
        edit_db.commit()
    with SessionLocal() as db:
        changed = build_business_summary(
            db, date_from=DAY, date_to=DAY, store="全部", grain="day",
        )
    changed_ops, _changed_revenue = operations_on(changed)
    assert changed_ops["prescription_hospitalization_days"] == 30
    assert changed_ops["prescription_hospitalization_count"] == 6

    client = TestClient(app, base_url="https://testserver")
    login(client, "admin", "rx-hosp-admin")
    admitted = client.get("/admin/inpatient?status=admitted")
    assert admitted.status_code == 200
    assert "住院中" in admitted.text
    assert "处方住院" in admitted.text
    board = client.get("/admin/inpatient?status=rx")
    assert board.status_code == 200
    assert "处方住院" in board.text
    assert "开方日期" in board.text
    assert "演示猫圆圆" in board.text
    assert "12 天" in board.text
    assert "已有住院单" in board.text
    assert "猫住院" not in board.text
    assert "住院部罐头" not in board.text
    assert "护理等级" not in board.text
    assert "入院日期" not in board.text
    empty = client.get("/admin/inpatient?status=rx&q=没有这只演示动物")
    assert "暂无处方住院" in empty.text

    login(client, "east_staff", "east-pass-123")
    east_board = client.get("/admin/inpatient?status=rx")
    assert east_board.status_code == 200
    assert "演示猫东东" in east_board.text
    assert "演示猫圆圆" not in east_board.text
    assert "13800001111" not in east_board.text

    login(client, "admin", "rx-hosp-admin")
    warned = client.get(
        "/api/prescription-hospitalization-check",
        params={"pet_id": ids["dog_id"], "visit_id": ids["visit_both"]},
    )
    body = warned.json()
    assert body["has_existing"] is True
    assert "已有住院单" in body["message"]
    assert "仍可保存" in body["message"]
    assert "演示" not in body["message"]

    admitted_elsewhere = client.get(
        "/api/prescription-hospitalization-check",
        params={"pet_id": ids["dog_id"], "visit_id": ids["visit_plain"]},
    )
    assert admitted_elsewhere.json()["has_existing"] is True

    cancelled_only = client.get(
        "/api/prescription-hospitalization-check",
        params={"pet_id": ids["cat_id"], "visit_id": ids["visit_cancel"]},
    )
    assert cancelled_only.json()["has_existing"] is False

    unified = client.get(f"/admin/visits/{ids['visit_both']}/unified-order")
    assert unified.status_code == 200
    assert "prescription-hospitalization-check" in unified.text
    assert unified.text.count("仍要继续开单吗") == 1
    assert unified.text.count("function queueRxHospResubmit") == 1
    assert unified.text.count('id="uoForm"') == 1
    page = client.get(f"/admin/prescriptions/create?visit_id={ids['visit_both']}&pet_id={ids['dog_id']}")
    assert page.status_code == 200
    assert 'id="rx-hosp-warn"' in page.text
    assert_script_once(page.text, pet_id=ids["dog_id"])
    before = None
    with SessionLocal() as db:
        before = db.query(Hospitalization).count()
    saved = client.post("/admin/prescriptions/create", data={
        "csrf_token": csrf_from(page.text),
        "visit_id": ids["visit_both"],
        "customer_id": ids["owner_a"],
        "pet_id": ids["dog_id"],
        "prescribed_date": DAY,
        "vet_name": "演示医生",
        "status": "issued",
        "drug_name_0": "住院",
        "item_id_0": str(ids["stay_item"]),
        "quantity_num_0": "2",
        "unit_price_0": "80",
    }, follow_redirects=False)
    assert saved.status_code == 303
    with SessionLocal() as db:
        assert db.query(Hospitalization).count() == before
        created = db.query(Prescription).filter(
            Prescription.visit_id == ids["visit_both"],
            Prescription.id != ids["both_id"],
        ).all()
        assert created
        assert any(
            item.drug_name == "住院" and item.quantity_num == 2
            for presc in created for item in presc.items
        )
        locked_id = created[0].id
        created[0].status = "dispensed"
        db.commit()
    locked_page = client.get(f"/admin/prescriptions/{locked_id}")
    assert locked_page.status_code == 200
    assert 'data-rx-hosp="1"' in locked_page.text
    assert locked_page.text.count("function confirmCopyRxHosp") == 1
    assert locked_page.text.count("function queueRxHospResubmit") == 1
    assert_script_once(locked_page.text, pet_id=ids["dog_id"])


def _chrome_executable() -> str:
    for path in (
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ):
        if os.path.exists(path):
            return path
    return ""


def test_browser_desktop_hosp_submit():
    """电脑端真实浏览器：选「住院」后保存必须发出 POST。"""
    chrome = _chrome_executable()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sync_playwright = None
    if not chrome or sync_playwright is None:
        reason = "未安装 Chrome 或 playwright，跳过浏览器端到端"
        print("SKIP", reason)
        if os.environ.get("PYTEST_CURRENT_TEST"):
            import pytest
            pytest.skip(reason)
        return

    import socket
    import subprocess
    import time
    import urllib.request
    from urllib.parse import unquote_plus

    from app.database import engine

    init_db()
    with SessionLocal() as db:
        item = InventoryItem(
            name="住院", category="nursing", order_type="prescription",
            is_service=True, is_active=True, unit="天", sell_price=80, store="横岗店",
        )
        db.add(item)
        db.flush()
        owner = Customer(name="提交主人", phone="13900004017")
        db.add(owner)
        db.flush()
        cat = Pet(customer_id=owner.id, name="提交猫", species="cat", store="横岗店")
        dog = Pet(customer_id=owner.id, name="提交犬", species="dog", store="横岗店")
        db.add_all([cat, dog])
        db.flush()
        v_create = add_visit(db, owner, cat, "横岗店")
        v_double = add_visit(db, owner, cat, "横岗店")
        v_edit = add_visit(db, owner, cat, "横岗店")
        v_copy = add_visit(db, owner, cat, "横岗店")
        v_uo = add_visit(db, owner, cat, "横岗店")
        v_warn = add_visit(db, owner, dog, "横岗店")
        v_warn_edit = add_visit(db, owner, dog, "横岗店")
        v_warn_copy = add_visit(db, owner, dog, "横岗店")
        v_warn_uo = add_visit(db, owner, dog, "横岗店")
        v_anchor = add_visit(db, owner, dog, "横岗店")
        edit_rx = add_rx(db, v_edit, owner, cat, [("护理观察", 1, 10, None)])
        copy_rx = add_rx(db, v_copy, owner, cat, [("住院", 1, 80, item)], status="dispensed")
        warn_edit = add_rx(db, v_warn_edit, owner, dog, [("护理观察", 1, 10, None)])
        warn_copy = add_rx(db, v_warn_copy, owner, dog, [("住院", 1, 80, item)], status="dispensed")
        add_hosp(db, v_anchor, owner, dog, "admitted", "横岗店")
        db.commit()
        ids = {
            "item": item.id,
            "cat": cat.id,
            "dog": dog.id,
            "v_create": v_create.id,
            "v_double": v_double.id,
            "v_edit": v_edit.id,
            "v_copy": v_copy.id,
            "v_uo": v_uo.id,
            "v_warn": v_warn.id,
            "v_warn_edit": v_warn_edit.id,
            "v_warn_copy": v_warn_copy.id,
            "v_warn_uo": v_warn_uo.id,
            "edit_rx": edit_rx.id,
            "copy_rx": copy_rx.id,
            "warn_edit": warn_edit.id,
            "warn_copy": warn_copy.id,
            "hosp": db.query(Hospitalization).filter(Hospitalization.pet_id == dog.id).count(),
        }
    engine.dispose()

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    log_path = Path(TEMP_DIR.name) / "browser-server.log"
    log = open(log_path, "w", encoding="utf-8")
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(ROOT),
        env=os.environ.copy(),
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    base = f"http://127.0.0.1:{port}"

    def lines_of(visit_id):
        last = None
        for _ in range(15):
            try:
                with SessionLocal() as db:
                    rows = (
                        db.query(Prescription)
                        .filter(Prescription.visit_id == visit_id)
                        .order_by(Prescription.id)
                        .all()
                    )
                    return [
                        (row.id, row.status, [(it.drug_name, it.quantity_num) for it in row.items])
                        for row in rows
                    ]
            except Exception as exc:
                last = exc
                time.sleep(0.2)
        raise last

    def hosp_n():
        with SessionLocal() as db:
            return db.query(Hospitalization).filter(Hospitalization.pet_id == ids["dog"]).count()

    try:
        started = False
        for _ in range(80):
            try:
                urllib.request.urlopen(base + "/admin/login", timeout=1)
                started = True
                break
            except Exception:
                time.sleep(0.25)
        if not started:
            raise AssertionError(log_path.read_text(encoding="utf-8", errors="replace")[-2000:])

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=chrome,
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            page = browser.new_context(viewport={"width": 1440, "height": 1000}).new_page()
            page.set_default_timeout(15000)
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))

            def ready():
                page.wait_for_function(
                    "() => getComputedStyle(document.documentElement).visibility !== 'hidden'",
                    timeout=10000,
                )

            def open_page(url):
                page.goto(base + url)
                ready()

            def decoded(req):
                return unquote_plus(req.post_data or "")

            def submit_form(button, url_part, mode="none"):
                seen = []
                posts = []

                def on_dialog(dialog):
                    seen.append(dialog.message)
                    if mode == "accept":
                        assert "已有住院单" in dialog.message, dialog.message
                        dialog.accept()
                    elif mode == "dismiss":
                        assert "已有住院单" in dialog.message, dialog.message
                        dialog.dismiss()
                    else:
                        dialog.dismiss()
                        raise AssertionError("不应出现确认框：" + dialog.message)

                def on_request(req):
                    if req.method == "POST" and url_part in req.url:
                        posts.append(req)

                page.on("dialog", on_dialog)
                page.on("request", on_request)
                try:
                    if mode == "dismiss":
                        button.click()
                        for _ in range(50):
                            if seen:
                                break
                            page.wait_for_timeout(100)
                        assert seen, "应弹出已有住院单确认框"
                        page.wait_for_timeout(500)
                        assert posts == [], [r.url for r in posts]
                        return None
                    with page.expect_request(
                        lambda req: req.method == "POST" and url_part in req.url,
                        timeout=15000,
                    ):
                        button.click()
                    page.wait_for_load_state("domcontentloaded")
                    page.wait_for_timeout(300)
                    assert len(posts) == 1, [r.url for r in posts]
                    if mode == "accept":
                        assert seen and "已有住院单" in seen[0]
                    else:
                        assert not seen
                    body = decoded(posts[0])
                    assert "csrf_token=" in (posts[0].post_data or "")
                    return body
                finally:
                    page.remove_listener("dialog", on_dialog)
                    page.remove_listener("request", on_request)

            def choose_stay():
                with page.expect_response(
                    lambda r: "prescription-hospitalization-check" in r.url and r.ok,
                    timeout=8000,
                ):
                    page.fill('input[name="drug_name_0"]', "住院")
                page.wait_for_selector("#dropdown_0 .inv-dropdown-item")
                picked = page.evaluate(
                    """() => {
                      const items = [...document.querySelectorAll('#dropdown_0 .inv-dropdown-item')];
                      const hit = items.find(el => {
                        const line = (el.innerText || '').split('\\n')[0].replace(/\\s*\\[.*$/, '').trim();
                        return line === '住院';
                      });
                      if (!hit) return items.map(el => el.innerText).join(' || ');
                      hit.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true}));
                      return '';
                    }"""
                )
                assert picked == "", picked
                assert page.input_value("#item_id_0")
                page.wait_for_timeout(400)

            def type_stay():
                with page.expect_response(
                    lambda r: "prescription-hospitalization-check" in r.url and r.ok,
                    timeout=8000,
                ):
                    page.fill('input[name="drug_name_0"]', "住院")

            page.goto(base + "/admin/login")
            page.fill('input[name="username"]', "admin")
            page.fill('input[name="password"]', "rx-hosp-admin")
            page.click('button[type="submit"]')
            page.wait_for_url("**/admin/**")

            open_page(f"/admin/prescriptions/create?visit_id={ids['v_create']}&pet_id={ids['cat']}")
            html = page.content()
            assert html.count("function addDrugRow") == 1
            assert html.count("function queueRxHospResubmit") == 1
            assert page.locator("#preview-modal").count() == 1
            assert page.locator("#presc-form").count() == 1
            assert page.locator("#tpl-picker-modal").count() == 1
            choose_stay()
            assert "show" not in (page.locator("#rx-hosp-warn").get_attribute("class") or "")
            save = page.locator("#presc-form button.submit-main")
            blocked = []

            def remember_blocked(req):
                if req.method == "POST":
                    blocked.append(req.url)

            page.on("request", remember_blocked)
            save.click()
            page.wait_for_timeout(500)
            page.remove_listener("request", remember_blocked)
            assert not any("/admin/prescriptions/create" in url for url in blocked)
            assert "/admin/prescriptions/create" in page.url
            page.fill('input[name="vet_name"]', "演示医生")
            page.fill('input[name="unit_price_0"]', "80")
            page.fill('input[name="quantity_num_0"]', "2")
            page.wait_for_function("() => document.getElementById('grand-total').textContent.indexOf('160.00') >= 0")
            page.locator("button", has_text="添加一行").click()
            assert page.locator("#drug-tbody tr").count() == 2
            page.locator("#drug-tbody tr").nth(1).locator(".del-btn").click()
            assert page.locator("#drug-tbody tr").count() == 1
            page.locator("button", has_text="预览").click()
            page.wait_for_selector("#preview-modal.show")
            assert "住院" in page.locator("#preview-body").inner_text()
            page.locator("#preview-modal .uk-btn").click()
            body = submit_form(save, "/admin/prescriptions/create")
            assert "住院" in body
            assert "vet_name=演示医生" in body
            assert f"/admin/visits/{ids['v_create']}" in page.url
            assert "处方单已开具" in unquote_plus(page.url)
            saved = lines_of(ids["v_create"])
            assert len(saved) == 1
            assert saved[0][2] == [("住院", 2)]
            assert hosp_n() == ids["hosp"]

            open_page(f"/admin/prescriptions/create?visit_id={ids['v_double']}&pet_id={ids['cat']}")
            choose_stay()
            page.fill('input[name="vet_name"]', "演示医生")
            page.fill('input[name="quantity_num_0"]', "1")
            doubled = []

            def remember_double(req):
                if req.method == "POST" and "/admin/prescriptions/create" in req.url:
                    doubled.append(req.url)

            page.on("request", remember_double)
            page.evaluate(
                """() => {
                  const form = document.getElementById('presc-form');
                  form.requestSubmit();
                  form.requestSubmit();
                }"""
            )
            page.wait_for_url(f"**/admin/visits/{ids['v_double']}**")
            page.wait_for_timeout(400)
            page.remove_listener("request", remember_double)
            assert len(doubled) == 1
            assert len(lines_of(ids["v_double"])) == 1

            open_page(f"/admin/prescriptions/create?visit_id={ids['v_warn']}&pet_id={ids['dog']}")
            choose_stay()
            page.wait_for_selector("#rx-hosp-warn.show")
            assert "已有住院单" in page.locator("#rx-hosp-warn").inner_text()
            page.fill('input[name="vet_name"]', "演示医生")
            before_warn = lines_of(ids["v_warn"])
            submit_form(page.locator("#presc-form button.submit-main"), "/admin/prescriptions/create", "dismiss")
            assert "/admin/prescriptions/create" in page.url
            assert lines_of(ids["v_warn"]) == before_warn
            assert page.locator("#presc-form button.submit-main").is_enabled()
            page.fill('input[name="drug_name_0"]', "护理观察")
            body = submit_form(page.locator("#presc-form button.submit-main"), "/admin/prescriptions/create")
            assert "护理观察" in body
            assert lines_of(ids["v_warn"])[0][2][0][0] == "护理观察"

            open_page(f"/admin/prescriptions/create?visit_id={ids['v_warn']}&pet_id={ids['dog']}")
            choose_stay()
            page.wait_for_selector("#rx-hosp-warn.show")
            page.fill('input[name="vet_name"]', "演示医生")
            page.fill('input[name="quantity_num_0"]', "3")
            body = submit_form(page.locator("#presc-form button.submit-main"), "/admin/prescriptions/create", "accept")
            assert "住院" in body
            assert "quantity_num_0=3" in body
            names = [item[0] for row in lines_of(ids["v_warn"]) for item in row[2]]
            assert names.count("住院") == 1
            assert hosp_n() == ids["hosp"]

            open_page(f"/admin/prescriptions/{ids['edit_rx']}")
            body = submit_form(page.locator("#presc-form button.submit-main"), f"/admin/prescriptions/{ids['edit_rx']}/edit")
            assert "护理观察" in body
            assert lines_of(ids["v_edit"])[0][2][0][0] == "护理观察"
            open_page(f"/admin/prescriptions/{ids['edit_rx']}")
            type_stay()
            assert "show" not in (page.locator("#rx-hosp-warn").get_attribute("class") or "")
            body = submit_form(page.locator("#presc-form button.submit-main"), f"/admin/prescriptions/{ids['edit_rx']}/edit")
            assert "住院" in body
            assert lines_of(ids["v_edit"])[0][2][0][0] == "住院"
            assert "已保存" in unquote_plus(page.url)

            open_page(f"/admin/prescriptions/{ids['warn_edit']}")
            type_stay()
            page.wait_for_selector("#rx-hosp-warn.show")
            submit_form(
                page.locator("#presc-form button.submit-main"),
                f"/admin/prescriptions/{ids['warn_edit']}/edit",
                "dismiss",
            )
            assert lines_of(ids["v_warn_edit"])[0][2][0][0] == "护理观察"
            body = submit_form(
                page.locator("#presc-form button.submit-main"),
                f"/admin/prescriptions/{ids['warn_edit']}/edit",
                "accept",
            )
            assert "住院" in body
            assert lines_of(ids["v_warn_edit"])[0][2][0][0] == "住院"

            open_page(f"/admin/prescriptions/{ids['copy_rx']}")
            assert page.locator("#presc-form button.submit-main").count() == 0 or not page.locator("#presc-form button.submit-main").is_visible()
            before_copy = len(lines_of(ids["v_copy"]))
            body = submit_form(page.locator('form[action*="copy-as-new"] button'), "/copy-as-new")
            assert "csrf_token=" in body
            assert "已复制为新单" in unquote_plus(page.url)
            copied = lines_of(ids["v_copy"])
            assert len(copied) == before_copy + 1
            assert copied[-1][2][0][0] == "住院"

            open_page(f"/admin/prescriptions/{ids['warn_copy']}")
            before_warn_copy = len(lines_of(ids["v_warn_copy"]))
            submit_form(page.locator('form[action*="copy-as-new"] button'), "/copy-as-new", "dismiss")
            assert len(lines_of(ids["v_warn_copy"])) == before_warn_copy
            assert f"/admin/prescriptions/{ids['warn_copy']}" in page.url
            body = submit_form(page.locator('form[action*="copy-as-new"] button'), "/copy-as-new", "accept")
            assert "csrf_token=" in body
            assert len(lines_of(ids["v_warn_copy"])) == before_warn_copy + 1

            def add_unified_stay():
                page.fill("#itemSearch", "住院")
                page.wait_for_selector(".uo-result")
                message = page.evaluate(
                    """() => {
                      const rows = [...document.querySelectorAll('.uo-result')];
                      const hit = rows.find(el => (el.innerText || '').split('\\n')[0].trim() === '住院' && !el.classList.contains('blocked'));
                      if (!hit) return rows.map(el => el.innerText.replace(/\\s+/g, ' ')).join(' || ');
                      hit.click();
                      return '';
                    }"""
                )
                assert message == "", message
                page.wait_for_function("() => !document.getElementById('submitBtn').disabled")

            open_page(f"/admin/visits/{ids['v_uo']}/unified-order")
            assert page.content().count("仍要继续开单吗") == 1
            assert page.content().count("function queueRxHospResubmit") == 1
            if not page.input_value('input[name="vet_name"]'):
                page.fill('input[name="vet_name"]', "演示医生")
            add_unified_stay()
            body = submit_form(page.locator("#submitBtn"), "/unified-order")
            assert "item_id" in body
            assert "csrf_token=" in body
            assert "/admin/unified-orders/" in page.url
            assert lines_of(ids["v_uo"])[-1][2][0][0] == "住院"

            open_page(f"/admin/visits/{ids['v_warn_uo']}/unified-order")
            if not page.input_value('input[name="vet_name"]'):
                page.fill('input[name="vet_name"]', "演示医生")
            add_unified_stay()
            before_uo = len(lines_of(ids["v_warn_uo"]))
            submit_form(page.locator("#submitBtn"), "/unified-order", "dismiss")
            assert f"/admin/visits/{ids['v_warn_uo']}/unified-order" in page.url
            assert len(lines_of(ids["v_warn_uo"])) == before_uo
            assert page.locator("#submitBtn").is_enabled()
            body = submit_form(page.locator("#submitBtn"), "/unified-order", "accept")
            assert "item_id" in body
            assert "/admin/unified-orders/" in page.url
            assert len(lines_of(ids["v_warn_uo"])) == before_uo + 1
            assert hosp_n() == ids["hosp"]
            assert not errors, errors
            browser.close()
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
        log.close()


if __name__ == "__main__":
    test_name_is_exact()
    test_statistics_and_board_and_warning()
    test_browser_desktop_hosp_submit()
    print("prescription hospitalization tests ok")
