"""检查报告下载文件名：下载时补宠物名，不改已保存的文件和 original_name。"""

import hashlib
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-exam-report-name-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
UPLOAD_DIR = Path(TEMP_DIR.name) / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(UPLOAD_DIR)
os.environ["ADMIN_PASSWORD"] = "exam-report-name-test"
os.environ["SESSION_SECRET"] = "exam-report-name-session"

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.database import Base, SessionLocal, engine
import app.main as main_module
from app.main import app, templates
from app.models import (
    AdminUser,
    Customer,
    ExamOrder,
    ExamReport,
    MicroscopyReport,
    Pet,
    Visit,
)
from app.services.exam_report_names import (
    content_disposition,
    exam_report_download_name,
    sanitize_pet_filename,
)
from app.services import insurance_materials as materials


def _unit_names():
    assert sanitize_pet_filename('小/花:*?"<>|\n猫') == "小花猫"
    assert sanitize_pet_filename("///") == ""
    assert sanitize_pet_filename("  \n\t  ") == ""
    assert exam_report_download_name("血常规报告_豆豆.pdf", "豆豆") == "血常规报告_豆豆.pdf"
    assert exam_report_download_name("显微镜报告_皮肤检查.pdf", "豆豆") == "豆豆_显微镜报告_皮肤检查.pdf"
    assert exam_report_download_name("B超报告_全腹部B超检查.pdf", "豆豆") == "豆豆_B超报告_全腹部B超检查.pdf"
    assert exam_report_download_name("X光报告_DR片拍摄.pdf", "豆豆") == "豆豆_X光报告_DR片拍摄.pdf"
    assert exam_report_download_name("豆豆_外送化验.pdf", "豆豆") == "豆豆_外送化验.pdf"
    assert exam_report_download_name("外送生化.pdf", "豆豆") == "豆豆_外送生化.pdf"
    assert exam_report_download_name("显微镜报告_皮肤检查.pdf", '小/花:*?"<>|\n猫') == "小花猫_显微镜报告_皮肤检查.pdf"
    assert exam_report_download_name("外送生化.pdf", "") == "外送生化.pdf"
    assert exam_report_download_name("外送生化.pdf", None) == "外送生化.pdf"
    assert exam_report_download_name("外送生化.pdf", "   ") == "外送生化.pdf"
    assert exam_report_download_name("外送生化.pdf", "///") == "外送生化.pdf"
    assert exam_report_download_name("", "豆豆") == ""
    header = content_disposition("attachment", "豆豆_显微镜报告_皮肤检查.pdf")
    assert header.isascii(), header
    assert header.startswith("attachment; filename*=UTF-8''")
    assert unquote(header.split("''", 1)[1]) == "豆豆_显微镜报告_皮肤检查.pdf"
    inline = content_disposition("inline", "豆豆_显微镜报告_皮肤检查.pdf")
    assert inline.startswith("inline; filename*=UTF-8''")
    assert unquote(inline.split("''", 1)[1]) == "豆豆_显微镜报告_皮肤检查.pdf"


def _disposition_filename(response) -> str:
    header = response.headers["content-disposition"]
    assert header.isascii(), header
    marker = "filename*=utf-8''"
    lower = header.lower()
    assert marker in lower, header
    encoded = header[lower.index(marker) + len(marker):].split(";", 1)[0].strip().strip('"')
    return unquote(encoded)


def _write_pdf(name: str, payload: bytes) -> Path:
    path = UPLOAD_DIR / name
    path.write_bytes(payload)
    return path


def _report(order_id: int, path: Path, original_name: str, label: str) -> ExamReport:
    return ExamReport(
        exam_order_id=order_id,
        file_path=str(path),
        original_name=original_name,
        file_type="pdf",
        item_label=label,
        uploaded_by="测试",
        uploaded_at=datetime(2026, 12, 1, 2, 0, 0),
    )


_unit_names()

main_module._acquire_scheduler_lock = lambda: False
Base.metadata.create_all(bind=engine)

db = SessionLocal()
customer = Customer(name="报告下载测试", phone="13900004444")
db.add(customer)
db.flush()
doudou = Pet(customer_id=customer.id, name="豆豆", species="cat", store="横岗店")
slash_cat = Pet(customer_id=customer.id, name='小/花:*?"<>|\n猫', species="cat", store="横岗店")
blank_pet = Pet(customer_id=customer.id, name="   ", species="cat", store="横岗店")
db.add_all([doudou, slash_cat, blank_pet])
db.flush()
doudou_visit = Visit(customer_id=customer.id, pet_id=doudou.id, visit_date="2026-12-01", store="横岗店", status="open")
slash_visit = Visit(customer_id=customer.id, pet_id=slash_cat.id, visit_date="2026-12-01", store="横岗店", status="open")
blank_visit = Visit(customer_id=customer.id, pet_id=blank_pet.id, visit_date="2026-12-01", store="横岗店", status="open")
no_pet_visit = Visit(customer_id=customer.id, pet_id=None, visit_date="2026-12-01", store="横岗店", status="open")
orphan_visit = Visit(customer_id=customer.id, pet_id=doudou.id, visit_date="2026-12-02", store="横岗店", status="open")
db.add_all([doudou_visit, slash_visit, blank_visit, no_pet_visit, orphan_visit])
db.flush()

def _order(visit_id: int, token: str) -> ExamOrder:
    return ExamOrder(visit_id=visit_id, items_json="[]", status="completed", upload_token=token)


doudou_order = _order(doudou_visit.id, "tok-doudou")
slash_order = _order(slash_visit.id, "tok-slash")
blank_order = _order(blank_visit.id, "tok-blank")
no_pet_order = _order(no_pet_visit.id, "tok-nopet")
orphan_order = _order(orphan_visit.id, "tok-orphan")
fallback_order = _order(no_pet_visit.id, "tok-fallback")
db.add_all([doudou_order, slash_order, blank_order, no_pet_order, orphan_order, fallback_order])
db.flush()

files = {
    "cbc": _write_pdf("cbc.pdf", b"%PDF cbc"),
    "micro": _write_pdf("micro.pdf", b"%PDF micro"),
    "us": _write_pdf("us.pdf", b"%PDF us"),
    "xray": _write_pdf("xray.pdf", b"%PDF xray"),
    "named_upload": _write_pdf("named-upload.pdf", b"%PDF named"),
    "plain_upload": _write_pdf("plain-upload.pdf", b"%PDF plain"),
    "slash": _write_pdf("slash.pdf", b"%PDF slash"),
    "blank": _write_pdf("blank.pdf", b"%PDF blank"),
    "no_pet": _write_pdf("no-pet.pdf", b"%PDF noper"),
    "orphan": _write_pdf("orphan.pdf", b"%PDF orphan"),
    "fallback": _write_pdf("fallback.pdf", b"%PDF fallback"),
}
digests = {key: hashlib.sha256(path.read_bytes()).hexdigest() for key, path in files.items()}

doudou_reports = [
    _report(doudou_order.id, files["cbc"], "血常规报告_豆豆.pdf", "血常规"),
    _report(doudou_order.id, files["micro"], "显微镜报告_皮肤检查.pdf", "皮肤检查"),
    _report(doudou_order.id, files["us"], "B超报告_全腹部B超检查.pdf", "全腹部B超检查"),
    _report(doudou_order.id, files["xray"], "X光报告_DR片拍摄.pdf", "DR片拍摄"),
    _report(doudou_order.id, files["named_upload"], "豆豆_外送化验.pdf", "外送化验"),
    _report(doudou_order.id, files["plain_upload"], "外送生化.pdf", "外送生化"),
]
db.add_all(doudou_reports)
slash_report = _report(slash_order.id, files["slash"], "显微镜报告_耳道分泌.pdf", "耳道分泌")
blank_report = _report(blank_order.id, files["blank"], "外送空名.pdf", "外送")
no_pet_report = _report(no_pet_order.id, files["no_pet"], "外送无宠物.pdf", "外送")
orphan_report = _report(orphan_order.id, files["orphan"], "外送失联.pdf", "外送")
fallback_report = _report(fallback_order.id, files["fallback"], "显微镜报告_粪检.pdf", "粪检")
db.add_all([slash_report, blank_report, no_pet_report, orphan_report, fallback_report])
db.flush()
db.add(MicroscopyReport(
    exam_order_id=fallback_order.id,
    exam_report_id=fallback_report.id,
    pet_id=doudou.id,
    visit_id=no_pet_visit.id,
    item_label="粪检",
))
db.flush()
staff = AdminUser(
    username="staff_exam_name",
    password_hash="not-used",
    role="staff",
    store="",
    display_name="报告测试",
    is_active=True,
    miniapp_token_hash=main_module._staff_token_hash("exam-report-staff-token"),
    miniapp_token_created_at=datetime.now(timezone.utc).replace(tzinfo=None),
)
db.add(staff)
db.commit()
orphan_order_id = orphan_order.id
with engine.begin() as conn:
    conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
    conn.execute(text("UPDATE exam_orders SET visit_id = 999999 WHERE id = :id"), {"id": orphan_order_id})

stored_names = {row.id: row.original_name for row in db.query(ExamReport).all()}
stored_paths = {row.id: row.file_path for row in db.query(ExamReport).all()}
ids = {
    "doudou_order": doudou_order.id,
    "slash_order": slash_order.id,
    "blank_order": blank_order.id,
    "no_pet_order": no_pet_order.id,
    "orphan_order": orphan_order.id,
    "fallback_order": fallback_order.id,
    "doudou_pet": doudou.id,
    "micro": next(row.id for row in doudou_reports if row.original_name.startswith("显微镜")),
    "cbc": next(row.id for row in doudou_reports if row.original_name.startswith("血常规")),
    "us": next(row.id for row in doudou_reports if row.original_name.startswith("B超")),
    "xray": next(row.id for row in doudou_reports if row.original_name.startswith("X光")),
    "named_upload": next(row.id for row in doudou_reports if row.original_name == "豆豆_外送化验.pdf"),
    "plain_upload": next(row.id for row in doudou_reports if row.original_name == "外送生化.pdf"),
    "slash": slash_report.id,
    "blank": blank_report.id,
    "no_pet": no_pet_report.id,
    "orphan": orphan_report.id,
    "fallback": fallback_report.id,
    "insurance_visit": doudou_visit.id,
}
db.close()

expected = {
    "cbc": "血常规报告_豆豆.pdf",
    "micro": "豆豆_显微镜报告_皮肤检查.pdf",
    "us": "豆豆_B超报告_全腹部B超检查.pdf",
    "xray": "豆豆_X光报告_DR片拍摄.pdf",
    "named_upload": "豆豆_外送化验.pdf",
    "plain_upload": "豆豆_外送生化.pdf",
    "slash": "小花猫_显微镜报告_耳道分泌.pdf",
    "blank": "外送空名.pdf",
    "no_pet": "外送无宠物.pdf",
    "orphan": "外送失联.pdf",
    "fallback": "豆豆_显微镜报告_粪检.pdf",
}


def _assert_download(client, key: str, download: int):
    response = client.get(f"/admin/exam-reports/{ids[key]}/file", params={"download": download})
    assert response.status_code == 200, response.text[:300]
    assert _disposition_filename(response) == expected[key]
    disposition = "attachment" if download else "inline"
    assert response.headers["content-disposition"].lower().startswith(disposition)
    assert response.content == files[key].read_bytes()


with TestClient(app, base_url="https://testserver", follow_redirects=False) as client:
    login_page = client.get("/admin/login")
    assert login_page.status_code == 200, login_page.text[:300]
    csrf = re.search(r'name="csrf_token" value="([^"]+)"', login_page.text).group(1)
    login = client.post("/admin/login", data={
        "username": "admin", "password": "exam-report-name-test", "csrf_token": csrf,
    })
    assert login.status_code == 303, login.text[:300]

    for key in expected:
        _assert_download(client, key, 1)
        _assert_download(client, key, 0)

    page = client.get(f"/admin/exam-orders/{ids['doudou_order']}")
    assert page.status_code == 200, page.text[:500]
    for key in ("cbc", "micro", "us", "xray", "named_upload", "plain_upload"):
        assert f'download="{expected[key]}"' in page.text
    assert 'download="显微镜报告_皮肤检查.pdf"' not in page.text
    assert 'download="B超报告_全腹部B超检查.pdf"' not in page.text
    assert 'download="X光报告_DR片拍摄.pdf"' not in page.text
    assert 'download="豆豆_血常规报告_豆豆.pdf"' not in page.text
    assert 'download="豆豆_豆豆_外送化验.pdf"' not in page.text
    assert 'download="外送生化.pdf"' not in page.text

    slash_page = client.get(f"/admin/exam-orders/{ids['slash_order']}")
    assert slash_page.status_code == 200, slash_page.text[:500]
    assert 'download="小花猫_显微镜报告_耳道分泌.pdf"' in slash_page.text
    assert 'download="显微镜报告_耳道分泌.pdf"' not in slash_page.text

    blank_page = client.get(f"/admin/exam-orders/{ids['blank_order']}")
    assert 'download="外送空名.pdf"' in blank_page.text
    no_pet_page = client.get(f"/admin/exam-orders/{ids['no_pet_order']}")
    assert 'download="外送无宠物.pdf"' in no_pet_page.text
    orphan_page = client.get(f"/admin/exam-orders/{ids['orphan_order']}")
    assert 'download="外送失联.pdf"' in orphan_page.text
    fallback_page = client.get(f"/admin/exam-orders/{ids['fallback_order']}")
    assert 'download="豆豆_显微镜报告_粪检.pdf"' in fallback_page.text
    assert 'download="显微镜报告_粪检.pdf"' not in fallback_page.text

    for template_name in ("uk/exam_detail.html", "admin_exam_order_detail.html"):
        source = (ROOT / "templates" / template_name).read_text(encoding="utf-8")
        assert 'download="{{ rpt.original_name' not in source
        assert "exam_download_name" in source

    rendered_old = templates.env.from_string(
        "{{ (name or '') | exam_download_name(pet) }}"
    ).render(name="显微镜报告_皮肤检查.pdf", pet="豆豆")
    assert rendered_old == "豆豆_显微镜报告_皮肤检查.pdf"

    headers = {"Authorization": "Bearer exam-report-staff-token"}
    staff_file = client.get(f"/api/staff-miniapp/reports/{ids['micro']}/file", headers=headers)
    assert staff_file.status_code == 200, staff_file.text[:300]
    assert _disposition_filename(staff_file) == "豆豆_显微镜报告_皮肤检查.pdf"
    assert staff_file.content == files["micro"].read_bytes()
    staff_slash = client.get(f"/api/staff-miniapp/reports/{ids['slash']}/file", headers=headers)
    assert _disposition_filename(staff_slash) == "小花猫_显微镜报告_耳道分泌.pdf"
    staff_cbc = client.get(f"/api/staff-miniapp/reports/{ids['cbc']}/file", headers=headers)
    assert _disposition_filename(staff_cbc) == "血常规报告_豆豆.pdf"
    pet_detail = client.get(f"/api/staff-miniapp/pets/{ids['doudou_pet']}", headers=headers)
    assert pet_detail.status_code == 200, pet_detail.text[:300]
    by_stored_name = {row["name"]: row["download_name"] for row in pet_detail.json()["reports"]}
    assert by_stored_name["血常规报告_豆豆.pdf"] == "血常规报告_豆豆.pdf"
    assert by_stored_name["显微镜报告_皮肤检查.pdf"] == "豆豆_显微镜报告_皮肤检查.pdf"
    assert by_stored_name["B超报告_全腹部B超检查.pdf"] == "豆豆_B超报告_全腹部B超检查.pdf"
    assert by_stored_name["X光报告_DR片拍摄.pdf"] == "豆豆_X光报告_DR片拍摄.pdf"
    assert by_stored_name["豆豆_外送化验.pdf"] == "豆豆_外送化验.pdf"
    assert by_stored_name["外送生化.pdf"] == "豆豆_外送生化.pdf"
    assert all(row["name"] == stored_names[row["id"]] for row in pet_detail.json()["reports"])

check = SessionLocal()
try:
    for report_id, original_name in stored_names.items():
        row = check.get(ExamReport, report_id)
        assert row.original_name == original_name
        assert row.file_path == stored_paths[report_id]
        assert Path(row.file_path).is_file()
finally:
    check.close()
for key, path in files.items():
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digests[key]


def _insurance_names():
    src = files["micro"]
    out_dir = UPLOAD_DIR / "insurance-copy"
    out_dir.mkdir(parents=True, exist_ok=True)
    order = SimpleNamespace(id=12, reports=[
        SimpleNamespace(
            file_path=str(src),
            file_type="pdf",
            item_label="皮肤检查",
            original_name="显微镜报告_皮肤检查.pdf",
        ),
    ])
    original_pdf_to_jpegs = materials._pdf_to_jpegs
    captured = {}

    def fake_pdf_to_jpegs(pdf_path, image_dir, stem, file_rows, base_dir, source_kind, source_label, dpi=200):
        captured["stem"] = stem
        captured["copied"] = pdf_path.read_bytes()

    try:
        materials._pdf_to_jpegs = fake_pdf_to_jpegs
        rows = []
        materials._copy_original_exam_files(None, order, out_dir, out_dir / "图片版", rows, pet_name="豆豆")
    finally:
        materials._pdf_to_jpegs = original_pdf_to_jpegs
    assert rows[0]["filename"].startswith("豆豆_原始检查附件_EX000012_1_")
    assert "皮肤检查" in rows[0]["filename"]
    assert captured["stem"].startswith("豆豆_原始检查附件_EX000012_1_")
    assert captured["copied"] == src.read_bytes()
    assert src.read_bytes() == b"%PDF micro"

    same = SimpleNamespace(id=13, reports=[
        SimpleNamespace(
            file_path=str(files["named_upload"]),
            file_type="pdf",
            item_label="豆豆外送化验",
            original_name="豆豆_外送化验.pdf",
        ),
    ])
    plain_rows = []
    materials._pdf_to_jpegs = lambda *args, **kwargs: None
    try:
        materials._copy_original_exam_files(None, same, out_dir, out_dir / "图片版", plain_rows, pet_name="豆豆")
        empty_rows = []
        materials._copy_original_exam_files(None, order, out_dir, out_dir / "图片版", empty_rows, pet_name="")
    finally:
        materials._pdf_to_jpegs = original_pdf_to_jpegs
    assert not plain_rows[0]["filename"].startswith("豆豆_豆豆")
    assert plain_rows[0]["filename"].startswith("原始检查附件_EX000013_1_")
    assert empty_rows[0]["filename"].startswith("原始检查附件_EX000012_1_")
    assert exam_report_download_name("检查报告_EX000012.pdf", "豆豆") == "豆豆_检查报告_EX000012.pdf"
    assert exam_report_download_name("检查报告_EX000012.pdf", "") == "检查报告_EX000012.pdf"


_insurance_names()
print("exam report download name tests passed")
