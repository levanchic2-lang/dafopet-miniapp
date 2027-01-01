"""领养管理闭环：新增入口、暂不公开、签署建档、重复签署、草稿协议、多图。

使用独立 sqlite，不含真实客户信息。
"""

import base64
import inspect
import io
import os
import re
import sys
import tempfile
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote

from PIL import Image


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-adoption-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["SESSION_SECRET"] = "adoption-closed-loop-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"

from fastapi.testclient import TestClient
from passlib.hash import bcrypt

import app.main as main_module
from app.database import SessionLocal, _assert_adoption_schema, _migrate_adoption_tables, init_db
from app.main import app
from app.models import AdminUser, AdoptionAgreementTemplate, AdoptionPet, Customer, Pet, SmsVerificationCode
from app.services.adoption import DRAFT_MARK, DRAFT_TEMPLATE_BODY, save_signature_png


init_db()


def csrf(html: str) -> str:
    match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert match, f"页面缺少 CSRF token: {html[:500]}"
    return match.group(1)


def login() -> TestClient:
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)
    client.__enter__()
    page = client.get("/admin/login")
    assert page.status_code == 200
    resp = client.post("/admin/login", data={
        "username": "adopt_admin",
        "password": "test123456",
        "csrf_token": csrf(page.text),
    })
    assert resp.status_code == 303, resp.text[:300]
    return client


def jpeg_bytes(color=(80, 90, 100)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 40), color).save(buf, "JPEG")
    return buf.getvalue()


def png_signature() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (120, 40), (20, 20, 20)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


SENT = {"code": "", "phone": ""}


def _fake_sms(phone: str, code: str):
    SENT["code"] = code
    SENT["phone"] = phone
    return True, ""


main_module._send_binding_sms = _fake_sms


def public_client() -> TestClient:
    client = TestClient(app, base_url="https://testserver", follow_redirects=False)
    client.__enter__()
    return client


def send_sign_code(client: TestClient, pet_id: int, phone: str) -> str:
    resp = client.post(f"/api/adoption/{pet_id}/sign/send-code", json={"phone": phone})
    assert resp.status_code == 200, resp.text
    assert resp.json().get("ok") is True, resp.text
    assert SENT["phone"] == phone
    assert SENT["code"]
    return SENT["code"]


def sign_online(client: TestClient, pet_id: int, *, name: str, phone: str, **extra):
    code = send_sign_code(client, pet_id, phone)
    payload = {
        "name": name,
        "phone": phone,
        "sms_code": code,
        "signature": png_signature(),
    }
    payload.update(extra)
    return client.post(f"/api/adoption/{pet_id}/sign", json=payload)


def create_pet(client: TestClient, *, name: str, status: str = "available", images: int = 1) -> int:
    page = client.get("/admin/adoption/new")
    assert page.status_code == 200
    files = []
    data = {
        "csrf_token": csrf(page.text),
        "name": name,
        "species": "cat",
        "breed": "田园",
        "age_estimate": "2岁",
        "gender": "female",
        "personality": "亲人",
        "health_note": "精神好",
        "requirements": "稳定住所",
        "sterilized": "yes",
        "vaccinated": "yes",
        "dewormed": "no",
        "status": status,
    }
    for n in range(1, images + 1):
        files.append((f"image{n}", (f"p{n}.jpg", jpeg_bytes((40 * n, 80, 90)), "image/jpeg")))
    resp = client.post("/admin/adoption/new", data=data, files=files)
    assert resp.status_code == 303, resp.text[:400]
    db = SessionLocal()
    try:
        pet = db.query(AdoptionPet).filter(AdoptionPet.name == name).order_by(AdoptionPet.id.desc()).first()
        assert pet is not None
        return pet.id
    finally:
        db.close()


def confirm_template(client: TestClient) -> None:
    page = client.get("/admin/adoption/template")
    token = csrf(page.text)
    save = client.post("/admin/adoption/template", data={
        "csrf_token": token,
        "title": "领养协议",
        "body_text": "测试用领养协议正文，仅用于自动化测试，非正式法律文本。",
    })
    assert save.status_code == 303
    page = client.get("/admin/adoption/template")
    confirm = client.post("/admin/adoption/template/confirm", data={"csrf_token": csrf(page.text)})
    assert confirm.status_code == 303
    api = client.get("/api/adoption/agreement")
    assert api.status_code == 200
    assert api.json()["ready"] is True


db = SessionLocal()
db.add(AdminUser(
    username="adopt_admin",
    password_hash=bcrypt.hash("test123456"),
    role="superadmin",
    store="",
    is_active=True,
))
db.commit()
db.close()


def test_add_entry_visible_with_and_without_records():
    client = login()
    empty = client.get("/admin/adoption")
    assert empty.status_code == 200
    html = empty.text
    assert "新增动物" in html
    assert 'href="/admin/adoption/new"' in html
    assert "图像识别结论仅供辅助参考" not in html
    create_pet(client, name="入口猫", status="paused")
    listed = client.get("/admin/adoption")
    assert listed.status_code == 200
    assert "新增动物" in listed.text
    assert 'href="/admin/adoption/new"' in listed.text
    other = client.get("/admin")
    if other.status_code == 200:
        assert "图像识别结论仅供辅助参考" in other.text
    client.__exit__(None, None, None)


def test_paused_hidden_from_public_list_and_cannot_sign():
    client = login()
    pet_id = create_pet(client, name="隐身猫", status="paused")
    public = client.get("/api/adoption")
    assert public.status_code == 200
    ids = [row["id"] for row in public.json()]
    assert pet_id not in ids
    detail = client.get(f"/api/adoption/{pet_id}")
    assert detail.status_code == 404
    sign = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人甲",
        "phone": "13800001001",
        "signature": png_signature(),
    })
    assert sign.status_code in {404, 409}
    client.__exit__(None, None, None)


def test_draft_template_cannot_sign():
    client = login()
    db = SessionLocal()
    tpl = db.query(AdoptionAgreementTemplate).first()
    tpl.body_text = DRAFT_TEMPLATE_BODY
    tpl.status = "draft"
    db.commit()
    db.close()
    pet_id = create_pet(client, name="草稿猫", status="available")
    agreement = client.get("/api/adoption/agreement")
    assert agreement.json()["ready"] is False
    assert DRAFT_MARK in agreement.json()["body_text"]
    sign = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人乙",
        "phone": "13800001002",
        "address": "测试地址",
        "signature": png_signature(),
    })
    assert sign.status_code == 409
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "available"
    db.close()
    client.__exit__(None, None, None)


def test_sign_success_archives_customer_and_blocks_repeat():
    client = login()
    confirm_template(client)
    pet_id = create_pet(client, name="闭环猫", status="available", images=3)
    public = client.get("/api/adoption")
    assert pet_id in [row["id"] for row in public.json()]
    detail = client.get(f"/api/adoption/{pet_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["sterilized"] == "yes"
    assert body["vaccinated"] == "yes"
    assert body["dewormed"] == "no"
    assert 3 in body["image_indexes"]
    img3 = client.get(f"/api/adoption/{pet_id}/image/3")
    assert img3.status_code == 200
    assert "adopter_name" not in body
    assert "adopter_phone" not in body

    first = sign_online(
        client, pet_id, name="测试领养人丙", phone="13800001003", address="测试路1号",
    )
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "adopted"

    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "adopted"
    assert pet.customer_id
    assert pet.medical_pet_id
    customer = db.get(Customer, pet.customer_id)
    medical = db.get(Pet, pet.medical_pet_id)
    assert customer.phone == "13800001003"
    assert customer.name == "测试领养人丙"
    assert medical.name == "闭环猫"
    assert medical.customer_id == customer.id
    assert medical.is_neutered is True
    db.close()

    adopted_detail = client.get(f"/api/adoption/{pet_id}")
    assert adopted_detail.status_code == 200
    assert adopted_detail.json()["status"] == "adopted"
    assert adopted_detail.json()["status_zh"] == "已领养"
    assert "测试领养人丙" not in adopted_detail.text
    assert "13800001003" not in adopted_detail.text
    public_after = client.get("/api/adoption")
    assert pet_id not in [row["id"] for row in public_after.json()]

    second = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人丁",
        "phone": "13800001004",
        "signature": png_signature(),
    })
    assert second.status_code == 409
    assert "已被领养" in second.text

    admin = client.get(f"/admin/adoption/{pet_id}")
    assert admin.status_code == 200
    assert "已领养" in admin.text
    assert "测试领养人丙" in admin.text
    assert "13800001003" in admin.text
    client.__exit__(None, None, None)


def test_phone_match_does_not_merge_by_name():
    client = login()
    confirm_template(client)
    db = SessionLocal()
    existing = Customer(name="同名路人", phone="13800001005", source="manual")
    other = Customer(name="测试领养人戊", phone="13800001006", source="manual")
    db.add_all([existing, other])
    db.commit()
    existing_id = existing.id
    other_id = other.id
    db.close()

    pet_id = create_pet(client, name="匹配猫", status="available")
    resp = sign_online(client, pet_id, name="测试领养人戊", phone="13800001005")
    assert resp.status_code == 200, resp.text
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.customer_id == existing_id
    assert pet.customer_id != other_id
    db.close()
    client.__exit__(None, None, None)


def test_more_than_two_photos():
    client = login()
    pet_id = create_pet(client, name="六图猫", status="available", images=4)
    detail = client.get(f"/api/adoption/{pet_id}")
    assert detail.status_code == 200
    assert detail.json()["image_count"] == 4
    for n in range(1, 5):
        img = client.get(f"/api/adoption/{pet_id}/image/{n}")
        assert img.status_code == 200, n
    client.__exit__(None, None, None)


def test_sign_requires_sms_and_does_not_archive_on_failure():
    client = login()
    confirm_template(client)
    pet_id = create_pet(client, name="验证猫", status="available")
    before_customers = SessionLocal().query(Customer).count()
    missing = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人己",
        "phone": "13800001007",
        "signature": png_signature(),
    })
    assert missing.status_code == 400
    wrong = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人己",
        "phone": "13800001007",
        "sms_code": "000000",
        "signature": png_signature(),
    })
    assert wrong.status_code == 400
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "available"
    assert pet.customer_id is None
    assert pet.medical_pet_id is None
    assert db.query(Customer).count() == before_customers
    db.close()

    code = send_sign_code(client, pet_id, "13800001007")
    other_phone = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人己",
        "phone": "13800001008",
        "sms_code": code,
        "signature": png_signature(),
    })
    assert other_phone.status_code == 400
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "available"
    assert pet.customer_id is None
    db.close()

    ok = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人己",
        "phone": "13800001007",
        "sms_code": code,
        "signature": png_signature(),
    })
    assert ok.status_code == 200, ok.text
    replay = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人己",
        "phone": "13800001007",
        "sms_code": code,
        "signature": png_signature(),
    })
    assert replay.status_code == 409
    client.__exit__(None, None, None)


def test_sms_code_expires_and_cannot_reuse_binding_code():
    client = login()
    confirm_template(client)
    pet_id = create_pet(client, name="过期猫", status="available")
    code = send_sign_code(client, pet_id, "13800001009")
    db = SessionLocal()
    row = (
        db.query(SmsVerificationCode)
        .filter(
            SmsVerificationCode.phone == "13800001009",
            SmsVerificationCode.purpose == "adoption_sign",
            SmsVerificationCode.used == False,  # noqa: E712
        )
        .one()
    )
    row.expires_at = row.expires_at - timedelta(minutes=10)
    db.commit()
    db.close()
    expired = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人庚",
        "phone": "13800001009",
        "sms_code": code,
        "signature": png_signature(),
    })
    assert expired.status_code == 400
    db = SessionLocal()
    assert db.get(AdoptionPet, pet_id).status == "available"
    db.close()

    db = SessionLocal()
    db.add(Customer(name="绑定客户", phone="13800001010", source="manual"))
    db.commit()
    db.close()
    bind = client.post("/api/customer-binding/send-code", json={"phone": "13800001010"})
    assert bind.status_code == 200
    assert bind.json().get("ok") is True, bind.text
    stolen = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人辛",
        "phone": "13800001010",
        "sms_code": SENT["code"],
        "signature": png_signature(),
    })
    assert stolen.status_code == 400
    db = SessionLocal()
    assert db.get(AdoptionPet, pet_id).status == "available"
    db.close()
    client.__exit__(None, None, None)


def test_paused_media_hidden_from_public_but_admin_can_preview():
    client = login()
    pet_id = create_pet(client, name="隐身媒体猫", status="paused", images=2)
    video = Path(TEMP_DIR.name) / "paused.mp4"
    video.write_bytes(b"fake-video")
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    pet.video_path = str(video)
    db.commit()
    db.close()

    guest = public_client()
    assert guest.get(f"/api/adoption/{pet_id}").status_code == 404
    assert guest.get(f"/api/adoption/{pet_id}/image/1").status_code == 404
    assert guest.get(f"/api/adoption/{pet_id}/image/2").status_code == 404
    assert guest.get(f"/api/adoption/{pet_id}/video").status_code == 404
    guest.__exit__(None, None, None)

    assert client.get(f"/api/adoption/{pet_id}/image/1").status_code == 200
    assert client.get(f"/api/adoption/{pet_id}/video").status_code == 200
    page = client.get(f"/admin/adoption/{pet_id}")
    assert page.status_code == 200
    assert f"/api/adoption/{pet_id}/image/1" in page.text
    client.__exit__(None, None, None)


def test_signature_must_be_png_and_leaves_no_file():
    client = login()
    confirm_template(client)
    pet_id = create_pet(client, name="签名猫", status="available")
    jpeg = base64.b64encode(jpeg_bytes()).decode("ascii")
    before = set(Path("data/adoption").glob(f"sign_{pet_id}_*")) if Path("data/adoption").exists() else set()
    try:
        save_signature_png(jpeg, pet_id)
        raise AssertionError("非 PNG 签名应被拒绝")
    except Exception as exc:
        assert "PNG" in str(exc)
    code = send_sign_code(client, pet_id, "13800001011")
    bad = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人壬",
        "phone": "13800001011",
        "sms_code": code,
        "signature": jpeg,
    })
    assert bad.status_code == 400
    after = set(Path("data/adoption").glob(f"sign_{pet_id}_*")) if Path("data/adoption").exists() else set()
    assert after == before
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "available"
    assert pet.customer_id is None
    unused = (
        db.query(SmsVerificationCode)
        .filter(
            SmsVerificationCode.phone == "13800001011",
            SmsVerificationCode.purpose == "adoption_sign",
            SmsVerificationCode.used == False,  # noqa: E712
        )
        .one()
    )
    assert unused.attempt_count == 0
    db.close()
    retry = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人壬",
        "phone": "13800001011",
        "sms_code": code,
        "signature": png_signature(),
    })
    assert retry.status_code == 200, retry.text
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "adopted"
    assert pet.customer_id
    db.close()
    client.__exit__(None, None, None)


def test_phone_must_be_mainland_mobile():
    client = login()
    confirm_template(client)
    pet_id = create_pet(client, name="号码猫", status="available")
    short = client.post(f"/api/adoption/{pet_id}/sign/send-code", json={"phone": "1380000"})
    assert short.status_code == 200
    assert short.json()["ok"] is False
    landline = client.post(f"/api/adoption/{pet_id}/sign", json={
        "name": "测试领养人癸",
        "phone": "07551234567",
        "sms_code": "123456",
        "signature": png_signature(),
    })
    assert landline.status_code == 400
    db = SessionLocal()
    assert db.get(AdoptionPet, pet_id).status == "available"
    db.close()

    paper_id = create_pet(client, name="补录猫", status="paused")
    page = client.get(f"/admin/adoption/{paper_id}")
    bad_paper = client.post(
        f"/admin/adoption/{paper_id}/adopt",
        data={
            "csrf_token": csrf(page.text),
            "adopter_name": "测试领养人子",
            "adopter_phone": "13800001",
        },
        files={"agreement": ("agree.pdf", b"%PDF-1.4 test", "application/pdf")},
    )
    assert bad_paper.status_code == 303
    assert "手机号" in unquote(bad_paper.headers.get("location", ""))
    db = SessionLocal()
    pet = db.get(AdoptionPet, paper_id)
    assert pet.status == "paused"
    assert pet.customer_id is None
    db.close()
    client.__exit__(None, None, None)


def test_undo_adoption_keeps_records_and_can_republish():
    client = login()
    confirm_template(client)
    pet_id = create_pet(client, name="纠错猫", status="available")
    signed = sign_online(client, pet_id, name="测试领养人丑", phone="13800001012")
    assert signed.status_code == 200, signed.text
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    customer_id = pet.customer_id
    medical_pet_id = pet.medical_pet_id
    signature_path = pet.signature_path
    agreement_text = pet.signed_agreement_text
    db.close()
    assert customer_id and medical_pet_id and signature_path

    guest = public_client()
    denied = guest.post(f"/admin/adoption/{pet_id}/undo-adopt", data={"confirm_undo": "yes"})
    assert denied.status_code in {303, 401, 403}
    guest.__exit__(None, None, None)

    page = client.get(f"/admin/adoption/{pet_id}")
    assert "撤销已领养" in page.text
    missing_confirm = client.post(
        f"/admin/adoption/{pet_id}/undo-adopt",
        data={"csrf_token": csrf(page.text)},
    )
    assert missing_confirm.status_code == 303
    db = SessionLocal()
    assert db.get(AdoptionPet, pet_id).status == "adopted"
    db.close()

    undone = client.post(
        f"/admin/adoption/{pet_id}/undo-adopt",
        data={"csrf_token": csrf(page.text), "confirm_undo": "yes"},
    )
    assert undone.status_code == 303
    db = SessionLocal()
    pet = db.get(AdoptionPet, pet_id)
    assert pet.status == "paused"
    assert pet.customer_id == customer_id
    assert pet.medical_pet_id == medical_pet_id
    assert pet.signature_path == signature_path
    assert pet.signed_agreement_text == agreement_text
    assert pet.adopter_name == "测试领养人丑"
    assert db.get(Customer, customer_id) is not None
    assert db.get(Pet, medical_pet_id) is not None
    db.close()

    guest = public_client()
    assert guest.get(f"/api/adoption/{pet_id}").status_code == 404
    assert guest.get(f"/api/adoption/{pet_id}/image/1").status_code == 404
    guest.__exit__(None, None, None)

    page = client.get(f"/admin/adoption/{pet_id}")
    assert "测试领养人丑" in page.text
    saved = client.post(
        f"/admin/adoption/{pet_id}/edit",
        data={
            "csrf_token": csrf(page.text),
            "name": "纠错猫",
            "species": "cat",
            "breed": "田园",
            "age_estimate": "2岁",
            "gender": "female",
            "personality": "亲人",
            "health_note": "精神好",
            "requirements": "稳定住所",
            "sterilized": "yes",
            "vaccinated": "yes",
            "dewormed": "no",
            "status": "available",
        },
    )
    assert saved.status_code == 303
    public = client.get("/api/adoption")
    assert pet_id in [row["id"] for row in public.json()]
    client.__exit__(None, None, None)


def test_readopt_reuses_medical_pet_for_new_customer():
    client = login()
    confirm_template(client)
    pet_id = create_pet(client, name="再领养猫", status="available")
    first = sign_online(client, pet_id, name="测试领养人寅", phone="13800001013")
    assert first.status_code == 200, first.text
    db = SessionLocal()
    adoption = db.get(AdoptionPet, pet_id)
    first_customer_id = adoption.customer_id
    medical_pet_id = adoption.medical_pet_id
    pet_count = db.query(Pet).count()
    db.close()
    assert first_customer_id and medical_pet_id

    page = client.get(f"/admin/adoption/{pet_id}")
    undone = client.post(
        f"/admin/adoption/{pet_id}/undo-adopt",
        data={"csrf_token": csrf(page.text), "confirm_undo": "yes"},
    )
    assert undone.status_code == 303
    page = client.get(f"/admin/adoption/{pet_id}")
    saved = client.post(
        f"/admin/adoption/{pet_id}/edit",
        data={
            "csrf_token": csrf(page.text),
            "name": "再领养猫",
            "species": "cat",
            "breed": "田园",
            "age_estimate": "2岁",
            "gender": "female",
            "personality": "亲人",
            "health_note": "精神好",
            "requirements": "稳定住所",
            "sterilized": "yes",
            "vaccinated": "yes",
            "dewormed": "no",
            "status": "available",
        },
    )
    assert saved.status_code == 303

    second = sign_online(client, pet_id, name="测试领养人卯", phone="13800001014")
    assert second.status_code == 200, second.text
    db = SessionLocal()
    adoption = db.get(AdoptionPet, pet_id)
    medical = db.get(Pet, medical_pet_id)
    new_customer = db.get(Customer, adoption.customer_id)
    assert adoption.status == "adopted"
    assert adoption.medical_pet_id == medical_pet_id
    assert db.query(Pet).count() == pet_count
    assert medical is not None
    assert new_customer is not None
    assert new_customer.phone == "13800001014"
    assert medical.customer_id == new_customer.id
    assert medical.customer_id != first_customer_id
    assert db.get(Customer, first_customer_id) is not None
    db.close()
    client.__exit__(None, None, None)


def test_adoption_migration_failure_is_not_swallowed():
    src = inspect.getsource(_migrate_adoption_tables)
    assert "migration skipped" not in src
    assert "except Exception" not in src
    _assert_adoption_schema()
    db = SessionLocal()
    cols = {row[1] for row in db.execute(__import__("sqlalchemy").text("PRAGMA table_info(adoption_pets)")).fetchall()}
    db.close()
    for col in ("customer_id", "medical_pet_id", "signature_path", "image6_path"):
        assert col in cols


if __name__ == "__main__":
    tests = [
        test_add_entry_visible_with_and_without_records,
        test_paused_hidden_from_public_list_and_cannot_sign,
        test_draft_template_cannot_sign,
        test_sign_success_archives_customer_and_blocks_repeat,
        test_phone_match_does_not_merge_by_name,
        test_more_than_two_photos,
        test_sign_requires_sms_and_does_not_archive_on_failure,
        test_sms_code_expires_and_cannot_reuse_binding_code,
        test_paused_media_hidden_from_public_but_admin_can_preview,
        test_signature_must_be_png_and_leaves_no_file,
        test_phone_must_be_mainland_mobile,
        test_undo_adoption_keeps_records_and_can_republish,
        test_readopt_reuses_medical_pet_for_new_customer,
        test_adoption_migration_failure_is_not_swallowed,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"  ✓ {fn.__name__}")
        except Exception as exc:
            failed += 1
            print(f"  ✗ {fn.__name__}: {type(exc).__name__}: {exc}")
    sys.exit(1 if failed else 0)
