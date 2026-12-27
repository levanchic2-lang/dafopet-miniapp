"""我的订单列表分页/搜索/封面，以及本人照片权限与缩略图。"""

import os
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-my-apps-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
UPLOAD_DIR = Path(TEMP_DIR.name) / "uploads"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["UPLOAD_DIR"] = str(UPLOAD_DIR)
os.environ["SESSION_SECRET"] = "my-applications-list-detail-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"
os.environ["LEGACY_MINIAPP_COMPAT"] = "1"

from fastapi.testclient import TestClient
from PIL import Image

import app.main as main_module
from app.database import Base, SessionLocal, engine
from app.main import _SESSION_SECRET, app
from app.models import Application, ApplicationStatus, MediaFile, MediaKind
from app.services.my_applications import build_media_url


@asynccontextmanager
async def _test_lifespan(_app):
    yield


app.router.lifespan_context = _test_lifespan
Base.metadata.create_all(bind=engine)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


def _fake_code2session(code: str) -> dict:
    mapping = {
        "owner-code": "openid-owner",
        "stranger-code": "openid-stranger",
    }
    if code not in mapping:
        raise RuntimeError("bad code")
    return {"openid": mapping[code]}


main_module.wechat_code2session = _fake_code2session


def _jpeg(path: Path, size=(800, 600), color=(120, 80, 40)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, "JPEG", quality=90)


def _add_app(db, **kwargs) -> Application:
    defaults = dict(
        applicant_name="救助人甲",
        phone="13800001111",
        address="深圳市龙华区民治街道",
        cat_gender="female",
        cat_nickname="小橘",
        health_note="左耳剪缺，亲人",
        clinic_store="大风动物医院（东环店）",
        location_address="民治地铁站附近",
        post_surgery_plan="原放回捕捉地",
        wechat_openid="openid-owner",
        status=ApplicationStatus.pending_manual.value,
        showcase_consent=False,
    )
    defaults.update(kwargs)
    row = Application(**defaults)
    db.add(row)
    db.flush()
    return row


def _add_media(db, app_id: int, kind: str, name: str, **kwargs) -> MediaFile:
    path = UPLOAD_DIR / str(app_id) / name
    _jpeg(path, color=kwargs.pop("color", (120, 80, 40)))
    media = MediaFile(
        application_id=app_id,
        kind=kind,
        stored_path=str(path),
        original_name=name,
        is_current=kwargs.pop("is_current", True),
        restart_pending=kwargs.pop("restart_pending", False),
        superseded_at=kwargs.pop("superseded_at", None),
    )
    db.add(media)
    db.flush()
    return media


db = SessionLocal()

# 封面优先级：申请照 > 术前 > 术后；superseded / 非当前 不得入选
cover_app = _add_app(
    db,
    cat_nickname="封面猫",
    status=ApplicationStatus.approved.value,
    post_surgery_plan="封面猫术后送回原捕捉点",
)
_add_media(db, cover_app.id, MediaKind.surgery_after.value, "after.jpg", color=(10, 10, 10))
_add_media(db, cover_app.id, MediaKind.surgery_before.value, "before.jpg", color=(20, 20, 20))
current_apply = _add_media(db, cover_app.id, MediaKind.application_image.value, "apply.jpg", color=(200, 120, 40))
_add_media(
    db,
    cover_app.id,
    MediaKind.application_image.value,
    "old.jpg",
    is_current=False,
    superseded_at=datetime.utcnow(),
    color=(1, 1, 1),
)
_add_media(
    db,
    cover_app.id,
    MediaKind.application_image.value,
    "pending.jpg",
    is_current=False,
    restart_pending=True,
    color=(2, 2, 2),
)

before_only = _add_app(db, cat_nickname="术前猫", status=ApplicationStatus.scheduled.value)
before_media = _add_media(db, before_only.id, MediaKind.surgery_before.value, "only-before.jpg")

after_only = _add_app(db, cat_nickname="术后猫", status=ApplicationStatus.surgery_completed.value)
after_media = _add_media(db, after_only.id, MediaKind.surgery_after.value, "only-after.jpg")

no_media = _add_app(
    db,
    cat_nickname="无图老单",
    address="横岗街道松柏路",
    health_note="夜间出没",
    clinic_store="大风动物医院（横岗店）",
    status=ApplicationStatus.rejected.value,
)

secret_app = _add_app(
    db,
    cat_nickname="保密猫",
    status=ApplicationStatus.surgery_completed.value,
    showcase_consent=False,
)
secret_apply = _add_media(db, secret_app.id, MediaKind.application_image.value, "secret-apply.jpg")
secret_before = _add_media(db, secret_app.id, MediaKind.surgery_before.value, "secret-before.jpg")
secret_after = _add_media(db, secret_app.id, MediaKind.surgery_after.value, "secret-after.jpg")

# 110 条分页样本，跨页边界
bulk_ids = []
base_time = datetime.utcnow() - timedelta(days=40)
for i in range(110):
    row = _add_app(
        db,
        cat_nickname=f"批量猫{i:03d}",
        status=ApplicationStatus.pending_ai.value if i % 2 == 0 else ApplicationStatus.cancelled.value,
        created_at=base_time + timedelta(hours=i),
        updated_at=base_time + timedelta(hours=i),
        address=f"测试路{i}号",
        health_note=f"批量备注{i}",
    )
    bulk_ids.append(row.id)

db.commit()
cover_app_id = cover_app.id
before_only_id = before_only.id
after_only_id = after_only.id
no_media_id = no_media.id
secret_app_id = secret_app.id
current_apply_id = current_apply.id
before_media_id = before_media.id
after_media_id = after_media.id
secret_apply_id = secret_apply.id
secret_before_id = secret_before.id
secret_after_id = secret_after.id
db.close()

client = TestClient(app)


def _list(**payload):
    body = {"code": "owner-code"}
    body.update(payload)
    res = client.post("/api/wechat/my-apps", json=body)
    assert res.status_code == 200, res.text
    return res.json()


# 旧客户端不传分页参数时不崩溃，仍返回 items
legacy = client.post("/api/wechat/my-apps", json={"code": "owner-code"})
assert legacy.status_code == 200, legacy.text
legacy_body = legacy.json()
assert "items" in legacy_body and isinstance(legacy_body["items"], list)
assert legacy_body["page_size"] == 50
assert "total" in legacy_body and "has_more" in legacy_body and "counts" in legacy_body

# 100+ 订单分页
page1 = _list(page=1, page_size=20, status_group="all")
assert page1["page"] == 1
assert page1["page_size"] == 20
assert page1["total"] >= 110
assert len(page1["items"]) == 20
assert page1["has_more"] is True
page2 = _list(page=2, page_size=20)
assert len(page2["items"]) == 20
ids1 = {item["id"] for item in page1["items"]}
ids2 = {item["id"] for item in page2["items"]}
assert ids1.isdisjoint(ids2)
last_page = (page1["total"] + 19) // 20
tail = _list(page=last_page, page_size=20)
assert tail["has_more"] is False
assert 1 <= len(tail["items"]) <= 20

# 搜索：猫名 / 订单号 / 地点 / 流浪状况
by_name = _list(page=1, page_size=20, q="封面猫")
assert [item["id"] for item in by_name["items"]] == [cover_app_id]
by_id = _list(page=1, page_size=20, q=str(cover_app_id))
assert cover_app_id in {item["id"] for item in by_id["items"]}
by_hash = _list(page=1, page_size=20, q=f"#{cover_app_id}")
assert cover_app_id in {item["id"] for item in by_hash["items"]}
by_addr = _list(page=1, page_size=20, q="松柏路")
assert no_media_id in {item["id"] for item in by_addr["items"]}
by_note = _list(page=1, page_size=20, q="夜间出没")
assert no_media_id in {item["id"] for item in by_note["items"]}
by_plan = _list(page=1, page_size=20, q="封面猫术后送回原捕捉点")
assert [item["id"] for item in by_plan["items"]] == [cover_app_id]

# 状态筛选与计数
all_counts = _list(page=1, page_size=20, status_group="all")["counts"]
assert all_counts["all"] == all_counts["in_progress"] + all_counts["completed"]
progress = _list(page=1, page_size=50, status_group="in_progress")
assert progress["counts"]["in_progress"] == progress["total"]
assert all(item["status"] not in {"surgery_completed", "rejected", "cancelled", "quarantined"} for item in progress["items"])
done = _list(page=1, page_size=50, status_group="completed")
assert done["counts"]["completed"] == done["total"]
assert all(item["status"] in {"surgery_completed", "rejected", "cancelled", "quarantined"} for item in done["items"])
assert no_media_id in {item["id"] for item in done["items"]}

# 封面优先级、过滤 superseded、无图返回 null、month_key
cover_item = next(item for item in _list(page=1, page_size=20, q="封面猫")["items"] if item["id"] == cover_app_id)
assert cover_item["cover_thumb_url"] and cover_item["cover_url"]
assert f"/api/wechat/app-media/{current_apply_id}" in cover_item["cover_thumb_url"]
assert cover_item["month_key"]
before_item = next(item for item in _list(page=1, page_size=20, q="术前猫")["items"])
assert f"/api/wechat/app-media/{before_media_id}" in before_item["cover_url"]
after_item = next(item for item in _list(page=1, page_size=20, q="术后猫")["items"])
assert f"/api/wechat/app-media/{after_media_id}" in after_item["cover_url"]
empty_item = next(item for item in _list(page=1, page_size=20, q="无图老单")["items"])
assert empty_item["cover_thumb_url"] is None
assert empty_item["cover_url"] is None

# 缩略图：jpeg 且尺寸受限
thumb_res = client.get(cover_item["cover_thumb_url"])
assert thumb_res.status_code == 200, thumb_res.text
assert thumb_res.headers["content-type"].startswith("image/jpeg")
thumb_img = Image.open(BytesIO(thumb_res.content))
assert max(thumb_img.size) <= 320
orig_res = client.get(cover_item["cover_url"])
assert orig_res.status_code == 200
assert orig_res.headers["content-type"].startswith("image/")

# 本人即使 showcase_consent=0 也能看详情和全部照片
detail = client.get(f"/api/app/{secret_app_id}/status", params={"code": "owner-code"})
assert detail.status_code == 200, detail.text
detail_body = detail.json()
assert detail_body["application_images"] and detail_body["application_images"][0]["id"] == secret_apply_id
assert detail_body["surgery_before_images"][0]["id"] == secret_before_id
assert detail_body["surgery_after_images"][0]["id"] == secret_after_id
for group in ("application_images", "surgery_before_images", "surgery_after_images"):
    photo = detail_body[group][0]
    assert photo["thumb_url"] and photo["url"]
    assert client.get(photo["thumb_url"]).status_code == 200
    assert client.get(photo["url"]).status_code == 200

# 非本人详情 / 照片拒绝
stranger_detail = client.get(f"/api/app/{secret_app_id}/status", params={"code": "stranger-code"})
assert stranger_detail.status_code == 403
assert "secret-apply" not in stranger_detail.text
bare = client.get(f"/api/wechat/app-media/{secret_apply_id}")
assert bare.status_code in (403, 404)
stranger_token = build_media_url(
    "http://testserver",
    _SESSION_SECRET,
    secret_apply_id,
    "openid-stranger",
    thumb=True,
)
assert client.get(stranger_token).status_code == 403

# 篡改 / 过期签名
owner_thumb = detail_body["application_images"][0]["thumb_url"]
parsed = urlparse(owner_thumb)
qs = parse_qs(parsed.query)
tampered = owner_thumb[:-1] + ("0" if owner_thumb[-1] != "0" else "1")
assert client.get(tampered).status_code == 403
expired = build_media_url(
    "http://testserver",
    _SESSION_SECRET,
    secret_apply_id,
    "openid-owner",
    thumb=True,
    ttl_seconds=60,
    now=int(time.time()) - 120,
)
assert client.get(expired).status_code == 403

# 公共 /file 仍不能匿名拿申请照
public_file = client.get(f"/file/{secret_apply_id}")
assert public_file.status_code == 403

client.close()
TEMP_DIR.cleanup()
print("my applications list/detail test passed")
