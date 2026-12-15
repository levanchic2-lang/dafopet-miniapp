"""电脑端电子疫苗本 / 电子驱虫本。

覆盖预览与 PDF、作废排除、无记录、缺字段「—」、下次提醒只看每类最近一次、
文件名带宠物名，以及未登录和跨店访问被拒。
用虚构档案，不读生产库。
"""

import os
import re
import sys
import tempfile
from datetime import date
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-health-booklet-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(Path(TEMP_DIR.name) / "uploads")
os.environ["ADMIN_PASSWORD"] = "health-booklet-test"
os.environ["SESSION_SECRET"] = "health-booklet-session"

from fastapi.testclient import TestClient
import pymupdf

from app.database import Base, SessionLocal, engine
import app.main as main_module
from app.main import app
from app.models import (
    AdminUser,
    Customer,
    DewormingRecord,
    InventoryItem,
    Pet,
    RabiesVaccineRecord,
    Vaccination,
)
from app.services.exam_report_names import content_disposition
from app.services.health_booklets import (
    booklet_pdf_filename,
    build_deworming_booklet,
    build_vaccine_booklet,
    render_booklet_html,
    render_booklet_pdf,
    split_deworm_batch,
)
from app.services.immunization_certificate import build_certificate_data
from app.time_utils import beijing_today


def _disposition_filename(response) -> str:
    header = response.headers["content-disposition"]
    assert header.isascii(), header
    marker = "filename*=utf-8''"
    lower = header.lower()
    assert marker in lower, header
    encoded = header[lower.index(marker) + len(marker):].split(";", 1)[0].strip().strip('"')
    return unquote(encoded)


def _reminder_block(html: str) -> str:
    matched = re.search(
        r'<div class="reminders" id="due-reminders">.*?</table>\s*</div>',
        html,
        re.S,
    )
    assert matched, html[:500]
    return matched.group(0)


def _record_table(html: str) -> str:
    matched = re.search(r'<table class="records">.*?</table>', html, re.S)
    assert matched, "缺少记录表"
    return matched.group(0)


def _row(html: str, marker: str) -> str:
    matched = re.search(rf"<tr>.*?{re.escape(marker)}.*?</tr>", html, re.S)
    assert matched, marker
    return matched.group(0)


def _login(client: TestClient, username: str, password: str) -> None:
    page = client.get("/admin/login")
    assert page.status_code == 200, page.text[:300]
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
    logged_in = client.post("/admin/login", data={
        "username": username,
        "password": password,
        "csrf_token": token,
    })
    assert logged_in.status_code == 303, logged_in.text[:300]


def _pdf_text(content: bytes) -> list[str]:
    document = pymupdf.open(stream=content, filetype="pdf")
    try:
        return [page.get_text() for page in document]
    finally:
        document.close()


assert split_deworm_batch("主人说不要写出来\n批号：OLD-BATCH\n其他") == "OLD-BATCH"
assert split_deworm_batch("批号:ZX9") == "ZX9"
assert split_deworm_batch("没有批号") == ""
assert split_deworm_batch("") == ""
assert booklet_pdf_filename("电子疫苗本", "小/花:*?", date(2026, 12, 15)) == "电子疫苗本_小花_20261215.pdf"
assert booklet_pdf_filename("电子驱虫本", "   ", date(2026, 12, 15)) == "电子驱虫本_未命名_20261215.pdf"
header = content_disposition("attachment", "电子疫苗本_小满_20261215.pdf")
assert header.isascii()
assert unquote(header.split("''", 1)[1]) == "电子疫苗本_小满_20261215.pdf"

wide_rows = []
for index in range(40):
    wide_rows.append({
        "cells": [
            {"text": f"2024-{(index % 12) + 1:02d}-01"},
            {"text": f"测试疫苗{index:02d}", "secondary": "猫三联疫苗"},
            {"text": "第1针"},
            {"text": f"BATCH{index:02d}"},
            {"text": "测试厂家"},
            {"text": "测试医生"},
            {"text": "2099-01-01"},
        ]
    })
wide_html = render_booklet_html({
    "kind": "vaccine",
    "title": "电子疫苗本",
    "section_title": "免疫接种记录",
    "store_caption": "接种门店",
    "store_label": "大风动物医院（东环店）",
    "pet_name": "分页测试",
    "issued_at": "2026-12-15 12:00",
    "download_url": "",
    "info_pairs": [("宠物", "分页测试"), ("主人", "测试主人")],
    "columns": ["序", "接种日期", "疫苗类型和品牌", "针次", "批号", "厂家", "接种医生", "下次日期"],
    "col_widths": ["5%", "12%", "20%", "9%", "13%", "15%", "12%", "14%"],
    "rows": wide_rows,
    "reminders": [{"label": "猫三联疫苗", "text": "2099-01-01"}],
    "notice": "本页依据医院系统有效记录生成。",
}, for_pdf=True)
assert "table-header-group" in wide_html
assert 'counter(page)' in wide_html
wide_pdf = render_booklet_pdf(wide_html)
assert wide_pdf.startswith(b"%PDF")
wide_pages = _pdf_text(wide_pdf)
assert len(wide_pages) >= 2, len(wide_pages)
assert "接种日期" in wide_pages[0]
assert "接种日期" in wide_pages[1]
assert "页" in wide_pages[0] and "页" in wide_pages[1]

main_module._acquire_scheduler_lock = lambda: False
Base.metadata.create_all(bind=engine)

db = SessionLocal()
owner = Customer(name="测试主人", phone="13800138000")
db.add(owner)
db.flush()
xiaoman = Pet(
    customer_id=owner.id, name="小满", species="cat", breed="英国短毛猫",
    gender="female", birthday_estimate="2022-04-18", color_pattern="蓝白",
    medical_record_no="DC26050001", microchip_id="", store="东环店",
)
doubao = Pet(
    customer_id=owner.id, name="豆包", species="dog", breed="柴犬",
    gender="male", birthday_estimate="约两岁", color_pattern="",
    medical_record_no="DC26050002", microchip_id="CHIP-001", store="东环店",
)
empty_pet = Pet(
    customer_id=owner.id, name="空空", species="cat", store="东环店",
)
sibling = Pet(
    customer_id=owner.id, name="大黄", species="cat", store="东环店",
)
other_store = Pet(
    customer_id=owner.id, name="横岗猫", species="cat", store="横岗店",
)
no_store = Pet(
    customer_id=owner.id, name="无店宠物", species="cat", store="",
)
slash_pet = Pet(
    customer_id=owner.id, name="小/花", species="cat", store="东环店",
)
script_pet = Pet(
    customer_id=owner.id, name="小<script>", species="cat", store="东环店",
)
db.add_all([xiaoman, doubao, empty_pet, sibling, other_store, no_store, slash_pet, script_pet])
db.flush()

rabies_item = InventoryItem(name="狂犬对照库存", category="vaccine", manufacturer="库存厂家", store="东环店")
stock_only = InventoryItem(name="六联库存", category="vaccine", manufacturer="仅库存厂家", store="东环店")
single_item = InventoryItem(name="单针库存", category="vaccine", manufacturer="单针厂家", store="东环店")
db.add_all([rabies_item, stock_only, single_item])
db.flush()
rabies_reg = RabiesVaccineRecord(
    customer_id=owner.id, pet_id=xiaoman.id, cert_no="深免测0001",
    vaccine_manufacturer="狂犬厂家", vaccine_batch_no="登记批号",
    staff_name="登记医生", clinic_store="横岗店",
)
db.add(rabies_reg)
db.flush()

db.add_all([
    Vaccination(
        customer_id=owner.id, pet_id=xiaoman.id, vaccine_type="rabies",
        vaccine_name="旧狂犬", dose_number=1, vaccinated_date="2020-01-01",
        next_due_date="2021-01-01", batch_no="OLD-R", vet_name="旧医生", status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=xiaoman.id, vaccine_type="rabies",
        vaccine_name="新狂犬", dose_number=99, vaccinated_date="2024-06-01",
        next_due_date="", batch_no="NEW-R", vet_name="新医生", status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=xiaoman.id, vaccine_type="combo",
        vaccine_name="旧联苗", dose_number=1, vaccinated_date="2023-01-01",
        next_due_date="2024-01-01", batch_no="OLD-C", vet_name="旧医生", status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=xiaoman.id, vaccine_type="combo",
        vaccine_name="新联苗", dose_number=2, vaccinated_date="2025-06-01",
        next_due_date="2020-06-01", batch_no="NEW-C", vet_name="新医生", status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=xiaoman.id, vaccine_type="canine_8",
        vaccine_name="厂家对照苗", dose_number=1, vaccinated_date="2026-05-01",
        next_due_date="2099-01-01", batch_no="", vet_name="",
        inventory_item_id=rabies_item.id, rabies_record_id=rabies_reg.id, status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=xiaoman.id, vaccine_type="combo_6",
        vaccine_name="仅库存苗", dose_number=1, vaccinated_date="2026-05-02",
        next_due_date="2099-06-01", batch_no="STK-1", vet_name="库存医生",
        inventory_item_id=stock_only.id, status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=xiaoman.id, vaccine_type="other",
        vaccine_name="缺字段苗", dose_number=0, vaccinated_date="2026-03-01",
        next_due_date="", batch_no="", vet_name="", status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=xiaoman.id, vaccine_type="rabies",
        vaccine_name="作废苗不应出现", dose_number=1, vaccinated_date="2026-07-01",
        next_due_date="2099-07-01", status="voided",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=xiaoman.id, vaccine_type="deworming",
        vaccine_name="历史驱虫不应出现", dose_number=1, vaccinated_date="2026-07-02",
        next_due_date="2099-07-02", status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=doubao.id, vaccine_type="rabies",
        vaccine_name="单针苗", dose_number=1, vaccinated_date="2026-01-15",
        next_due_date="2099-01-15", batch_no="B1", vet_name="单针医生",
        inventory_item_id=single_item.id, status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=sibling.id, vaccine_type="rabies",
        vaccine_name="大黄专属苗", dose_number=1, vaccinated_date="2026-01-01",
        next_due_date="2099-01-01", status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=other_store.id, vaccine_type="rabies",
        vaccine_name="横岗专属苗", dose_number=1, vaccinated_date="2026-01-01",
        next_due_date="2099-01-01", status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=slash_pet.id, vaccine_type="other",
        vaccine_name="斜杠苗", dose_number=1, vaccinated_date="2026-01-01",
        status="active",
    ),
    Vaccination(
        customer_id=owner.id, pet_id=script_pet.id, vaccine_type="other",
        vaccine_name="转义苗", dose_number=1, vaccinated_date="2026-01-01",
        status="active",
    ),
    DewormingRecord(
        customer_id=owner.id, pet_id=xiaoman.id, deworm_type="external",
        deworm_date="2024-01-01", next_due_date="2000-01-01", product_name="旧体外",
        dose="1支", vet_name="医生甲", notes="主人说不要写出来\n批号：OLD-BATCH\n其他",
        status="active",
    ),
    DewormingRecord(
        customer_id=owner.id, pet_id=xiaoman.id, deworm_type="external",
        deworm_date="2026-08-01", next_due_date="", product_name="新体外",
        dose="", vet_name="", notes="", status="active",
    ),
    DewormingRecord(
        customer_id=owner.id, pet_id=xiaoman.id, deworm_type="internal",
        deworm_date="2026-10-01", next_due_date="2020-11-01", product_name="体内药",
        dose="1片", vet_name="医生乙", notes="批号：IN-1", status="active",
    ),
    DewormingRecord(
        customer_id=owner.id, pet_id=xiaoman.id, deworm_type="combo",
        deworm_date="2026-11-01", next_due_date="2099-05-01", product_name="同驱药",
        dose="0.8ml", vet_name="医生乙", notes="批号：AVK-1", status="active",
    ),
    DewormingRecord(
        customer_id=owner.id, pet_id=xiaoman.id, deworm_type="external",
        deworm_date="2026-12-01", product_name="作废驱虫", status="voided",
    ),
    DewormingRecord(
        customer_id=owner.id, pet_id=sibling.id, deworm_type="external",
        deworm_date="2026-02-01", product_name="大黄驱虫", next_due_date="2099-02-01",
        status="active",
    ),
])
db.add(AdminUser(
    username="donghuan_staff",
    password_hash=main_module._pwd_ctx.hash("staff-pass"),
    role="staff",
    store="东环店",
    is_active=True,
))
db.commit()

fixed_today = date(2026, 12, 15)
vaccine_data = build_vaccine_booklet(db, xiaoman, today=fixed_today)
deworm_data = build_deworming_booklet(db, xiaoman, today=fixed_today)
vaccine_reminders = {item["label"]: item["text"] for item in vaccine_data["reminders"]}
deworm_reminders = {item["label"]: item["text"] for item in deworm_data["reminders"]}
assert vaccine_reminders["狂犬疫苗"] == "—"
assert vaccine_reminders["联苗"] == "2020-06-01（已到期）"
assert "2021-01-01" not in vaccine_reminders["狂犬疫苗"]
assert "2024-01-01" not in vaccine_reminders["联苗"]
assert vaccine_reminders["犬八联疫苗"] == "2099-01-01"
assert "已到期" not in vaccine_reminders["犬八联疫苗"]
assert deworm_reminders["体外驱虫"] == "—"
assert "2000-01-01" not in deworm_reminders["体外驱虫"]
assert deworm_reminders["体内驱虫"] == "2020-11-01（已到期）"
assert deworm_reminders["同驱"] == "2099-05-01"
assert vaccine_data["store_label"] == "大风动物医院（东环店）"
assert "芯片号" not in {label for label, _value in vaccine_data["info_pairs"]}
assert ("狂犬免疫证号", "深免测0001") in vaccine_data["info_pairs"]
names = []
for row in vaccine_data["rows"]:
    names.append(row["cells"][1]["text"])
assert "作废苗不应出现" not in names
assert "历史驱虫不应出现" not in names
assert "大黄专属苗" not in names
certificate = build_certificate_data(db, xiaoman)
assert any(row["vaccine_name"] == "历史驱虫不应出现" for row in certificate["vaccinations"])

single = build_vaccine_booklet(db, doubao, today=fixed_today)
assert len(single["rows"]) == 1
assert ("芯片号", "CHIP-001") in single["info_pairs"]
assert ("年龄", "约两岁") in single["info_pairs"]
empty_data = build_vaccine_booklet(db, empty_pet, today=fixed_today)
assert empty_data["empty"] is True
assert empty_data["rows"] == []
no_store_data = build_vaccine_booklet(db, no_store, today=fixed_today)
assert no_store_data["store_label"] == "大风动物医院"

ids = {
    "customer": owner.id,
    "xiaoman": xiaoman.id,
    "doubao": doubao.id,
    "empty": empty_pet.id,
    "sibling": sibling.id,
    "other_store": other_store.id,
    "no_store": no_store.id,
    "slash": slash_pet.id,
    "script": script_pet.id,
}
new_rabies = db.query(Vaccination).filter(Vaccination.vaccine_name == "新狂犬").one()
new_external = db.query(DewormingRecord).filter(DewormingRecord.product_name == "新体外").one()
ids["vacc"] = new_rabies.id
ids["deworm"] = new_external.id
db.close()

with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
    _login(client, "admin", "health-booklet-test")

    vaccine_page = client.get(f"/admin/pets/{ids['xiaoman']}/vaccine-booklet")
    assert vaccine_page.status_code == 200, vaccine_page.text[:400]
    vaccine_html = vaccine_page.text
    assert "电子疫苗本" in vaccine_html
    assert "小满" in vaccine_html
    assert "138****8000" in vaccine_html
    assert "13800138000" not in vaccine_html
    assert "作废苗不应出现" not in vaccine_html
    assert "历史驱虫不应出现" not in vaccine_html
    assert "大黄专属苗" not in vaccine_html
    assert "横岗" not in vaccine_html
    assert "大风动物医院（东环店）" in vaccine_html
    assert "深免测0001" in vaccine_html
    assert "狂犬免疫证号" in vaccine_html
    assert "芯片号" not in vaccine_html
    assert "电子生成，无需手写签章" in vaccine_html
    assert "依据医院系统有效记录生成" in vaccine_html
    assert "下载 PDF" in vaccine_html
    assert ">打印<" in vaccine_html
    assert f"/admin/pets/{ids['xiaoman']}/vaccine-booklet.pdf" in vaccine_html
    missing = _row(vaccine_html, "缺字段苗")
    assert missing.count("—") >= 4
    assert "第0针" not in missing
    maker = _row(vaccine_html, "厂家对照苗")
    assert "狂犬厂家" in maker
    assert "库存厂家" not in maker
    assert "登记批号" in maker
    assert "登记医生" in maker
    assert "仅库存厂家" in _row(vaccine_html, "仅库存苗")
    assert "加强针" in _row(vaccine_html, "新狂犬")
    reminders = _reminder_block(vaccine_html)
    assert "2021-01-01" not in reminders
    assert "2024-01-01" not in reminders
    assert "2020-06-01（已到期）" in reminders
    assert "2099-01-01" in reminders
    assert "2021-01-01" in _record_table(vaccine_html)
    born = dict(vaccine_data["info_pairs"])["出生日期"]
    assert "2022-04-18" in born and "岁" in born
    assert born in vaccine_html

    vaccine_pdf = client.get(f"/admin/pets/{ids['xiaoman']}/vaccine-booklet.pdf")
    assert vaccine_pdf.status_code == 200, vaccine_pdf.text[:200]
    assert vaccine_pdf.headers["content-type"].startswith("application/pdf")
    assert vaccine_pdf.content.startswith(b"%PDF")
    vaccine_name = _disposition_filename(vaccine_pdf)
    assert vaccine_name == f"电子疫苗本_小满_{beijing_today().strftime('%Y%m%d')}.pdf"
    vaccine_pdf_text = "\n".join(_pdf_text(vaccine_pdf.content))
    assert "小满" in vaccine_pdf_text
    assert "作废苗不应出现" not in vaccine_pdf_text
    assert "历史驱虫不应出现" not in vaccine_pdf_text

    single_page = client.get(f"/admin/pets/{ids['doubao']}/vaccine-booklet")
    assert single_page.status_code == 200
    single_html = single_page.text
    assert "豆包" in single_html
    assert "单针苗" in single_html
    assert "芯片号" in single_html
    assert "CHIP-001" in single_html
    assert "约两岁" in single_html
    assert single_html.count('<table class="records">') == 1
    assert len(re.findall(r"<tr>", _record_table(single_html))) == 2
    single_pdf = client.get(f"/admin/pets/{ids['doubao']}/vaccine-booklet.pdf")
    assert single_pdf.status_code == 200
    assert len(_pdf_text(single_pdf.content)) == 1

    deworm_page = client.get(f"/admin/pets/{ids['xiaoman']}/deworming-booklet")
    assert deworm_page.status_code == 200, deworm_page.text[:400]
    deworm_html = deworm_page.text
    assert "电子驱虫本" in deworm_html
    assert "小满" in deworm_html
    assert "作废驱虫" not in deworm_html
    assert "大黄驱虫" not in deworm_html
    assert "主人说不要写出来" not in deworm_html
    assert "OLD-BATCH" in _record_table(deworm_html)
    assert "IN-1" in _row(deworm_html, "体内药")
    assert "AVK-1" in _row(deworm_html, "同驱药")
    assert "体外" in _row(deworm_html, "旧体外")
    assert "体内" in _row(deworm_html, "体内药")
    assert "同驱" in _row(deworm_html, "同驱药")
    fresh = _row(deworm_html, "新体外")
    assert fresh.count("—") >= 3
    deworm_reminders_html = _reminder_block(deworm_html)
    assert "2000-01-01" not in deworm_reminders_html
    assert "2020-11-01（已到期）" in deworm_reminders_html
    assert "2099-05-01" in deworm_reminders_html
    assert "2000-01-01" in _record_table(deworm_html)
    assert "驱虫门店：大风动物医院（东环店）" in deworm_html
    deworm_pdf = client.get(f"/admin/pets/{ids['xiaoman']}/deworming-booklet.pdf")
    assert deworm_pdf.status_code == 200
    assert deworm_pdf.content.startswith(b"%PDF")
    assert _disposition_filename(deworm_pdf) == f"电子驱虫本_小满_{beijing_today().strftime('%Y%m%d')}.pdf"
    deworm_pdf_text = "\n".join(_pdf_text(deworm_pdf.content))
    assert "小满" in deworm_pdf_text
    assert "作废驱虫" not in deworm_pdf_text
    assert "OLD-BATCH" in deworm_pdf_text

    empty_page = client.get(f"/admin/pets/{ids['empty']}/vaccine-booklet")
    assert empty_page.status_code == 200, empty_page.text[:400]
    assert "暂无有效记录" in empty_page.text
    assert "空空" in empty_page.text
    assert '<table class="records">' not in empty_page.text
    empty_deworm = client.get(f"/admin/pets/{ids['empty']}/deworming-booklet")
    assert empty_deworm.status_code == 200
    assert "暂无有效记录" in empty_deworm.text
    empty_pdf = client.get(f"/admin/pets/{ids['empty']}/vaccine-booklet.pdf")
    assert empty_pdf.status_code == 200
    assert empty_pdf.content.startswith(b"%PDF")
    assert "暂无有效记录" in "\n".join(_pdf_text(empty_pdf.content))

    no_store_page = client.get(f"/admin/pets/{ids['no_store']}/vaccine-booklet")
    assert no_store_page.status_code == 200
    assert 'class="store"' not in no_store_page.text
    assert "接种门店：大风动物医院" in no_store_page.text
    assert "大风动物医院（东环店）" not in no_store_page.text

    slash_pdf = client.get(f"/admin/pets/{ids['slash']}/deworming-booklet.pdf")
    assert _disposition_filename(slash_pdf) == f"电子驱虫本_小花_{beijing_today().strftime('%Y%m%d')}.pdf"
    script_page = client.get(f"/admin/pets/{ids['script']}/vaccine-booklet")
    assert script_page.status_code == 200
    assert "<script>" not in script_page.text
    assert "小&lt;script&gt;" in script_page.text

    customer_page = client.get(
        f"/admin/customers/{ids['customer']}?pet_id={ids['xiaoman']}&tab=vaccines"
    )
    assert customer_page.status_code == 200, customer_page.text[:500]
    assert f'/admin/pets/{ids["xiaoman"]}/vaccine-booklet' in customer_page.text
    assert f'/admin/pets/{ids["xiaoman"]}/deworming-booklet' in customer_page.text
    assert "预览电子疫苗本" in customer_page.text
    assert "预览电子驱虫本" in customer_page.text
    assert f'/admin/pets/{ids["doubao"]}/vaccine-booklet' not in customer_page.text
    other_pet_page = client.get(
        f"/admin/customers/{ids['customer']}?pet_id={ids['doubao']}&tab=vaccines"
    )
    assert f'/admin/pets/{ids["doubao"]}/vaccine-booklet' in other_pet_page.text
    assert f'/admin/pets/{ids["xiaoman"]}/vaccine-booklet' not in other_pet_page.text

    vacc_detail = client.get(f"/admin/vaccinations/{ids['vacc']}")
    assert vacc_detail.status_code == 200, vacc_detail.text[:400]
    assert "预览本" in vacc_detail.text
    assert f"/admin/pets/{ids['xiaoman']}/vaccine-booklet" in vacc_detail.text
    deworm_detail = client.get(f"/admin/dewormings/{ids['deworm']}")
    assert deworm_detail.status_code == 200, deworm_detail.text[:400]
    assert "预览本" in deworm_detail.text
    assert f"/admin/pets/{ids['xiaoman']}/deworming-booklet" in deworm_detail.text

    missing_pet = client.get("/admin/pets/999999/vaccine-booklet")
    assert missing_pet.status_code == 404

with TestClient(app, base_url="https://testserver", follow_redirects=False) as anon:
    denied = anon.get(f"/admin/pets/{ids['xiaoman']}/vaccine-booklet")
    assert denied.status_code == 401, denied.status_code
    denied_pdf = anon.get(f"/admin/pets/{ids['xiaoman']}/deworming-booklet.pdf")
    assert denied_pdf.status_code == 401, denied_pdf.status_code

with TestClient(app, base_url="https://testserver", follow_redirects=False) as staff:
    _login(staff, "donghuan_staff", "staff-pass")
    own = staff.get(f"/admin/pets/{ids['xiaoman']}/vaccine-booklet")
    assert own.status_code == 200, own.text[:300]
    assert "小满" in own.text
    blank_store = staff.get(f"/admin/pets/{ids['no_store']}/deworming-booklet")
    assert blank_store.status_code == 200, blank_store.status_code
    blocked = staff.get(f"/admin/pets/{ids['other_store']}/vaccine-booklet")
    assert blocked.status_code == 403, blocked.status_code
    blocked_pdf = staff.get(f"/admin/pets/{ids['other_store']}/deworming-booklet.pdf")
    assert blocked_pdf.status_code == 403, blocked_pdf.status_code
    staff_customer = staff.get(
        f"/admin/customers/{ids['customer']}?pet_id={ids['xiaoman']}&tab=vaccines"
    )
    assert staff_customer.status_code == 200, staff_customer.text[:400]
    assert f'/admin/pets/{ids["xiaoman"]}/vaccine-booklet' in staff_customer.text
    assert f'/admin/pets/{ids["other_store"]}/vaccine-booklet' not in staff_customer.text

engine.dispose()
TEMP_DIR.cleanup()
print("health booklet tests passed")
