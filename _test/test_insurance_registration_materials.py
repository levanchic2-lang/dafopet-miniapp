"""挂号转入的病历，保险材料包要带上对应挂号单。"""

import json
import sys
import tempfile
import zipfile
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.database import Base
from app.models import (
    Customer,
    InsuranceMaterialShare,
    InsuranceMaterialSnapshot,
    Invoice,
    Pet,
    Visit,
    WalkInRegistration,
)
from app.services import insurance_materials as materials


def invoice_rows(manifest):
    return [
        row for row in manifest
        if row["kind"] in ("invoice", "registration_invoice")
    ]


def pack(db, visit_id, upload_dir):
    rendered = []
    original_upload_dir = materials.settings.upload_dir
    original_render_pdf = materials._render_pdf
    original_pdf_to_jpegs = materials._pdf_to_jpegs

    def fake_render_pdf(_templates, template_name, context, out_path, _db):
        inv = context.get("inv")
        rendered.append({
            "template": template_name,
            "invoice_id": inv.id if inv is not None else None,
            "invoice_visit_id": inv.visit_id if inv is not None else None,
        })
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"fake pdf")

    def fake_pdf_to_jpegs(pdf_path, image_dir, stem, files, base_dir, source_kind, source_label, dpi=200):
        image_dir.mkdir(parents=True, exist_ok=True)
        image_path = image_dir / f"{stem}_第01页.jpg"
        image_path.write_bytes(b"fake jpg")
        materials._add_manifest_file(
            files, f"{source_kind}_image", f"{source_label} · 第 1 页（图片版）", image_path, base_dir,
        )

    try:
        materials.settings.upload_dir = upload_dir
        materials._render_pdf = fake_render_pdf
        materials._pdf_to_jpegs = fake_pdf_to_jpegs
        _share, snapshot = materials.generate_insurance_material_snapshot(
            db=db,
            templates=object(),
            visit_id=visit_id,
            generated_by="test",
            visit_type_zh={},
            inv_status_zh={},
            inv_pay_zh={},
            detect_report_style=lambda _items: {},
            print_clinic_store=lambda _visit, _pet: "横岗店",
            payment_balance_hints=lambda _db, _payments: {},
        )
        manifest = json.loads(snapshot.manifest_json)
        zip_path = Path(upload_dir) / snapshot.zip_path
        with zipfile.ZipFile(zip_path) as zf:
            zip_names = zf.namelist()
        return manifest, rendered, snapshot, zip_names
    finally:
        materials.settings.upload_dir = original_upload_dir
        materials._render_pdf = original_render_pdf
        materials._pdf_to_jpegs = original_pdf_to_jpegs


def add_visit(db, name):
    customer = Customer(name=name, phone="13900001111")
    db.add(customer)
    db.flush()
    pet = Pet(customer_id=customer.id, name=name, species="cat", store="横岗店")
    db.add(pet)
    db.flush()
    visit = Visit(
        customer_id=customer.id,
        pet_id=pet.id,
        visit_date="2026-10-05",
        store="横岗店",
        status="closed",
    )
    db.add(visit)
    db.flush()
    return customer, pet, visit


def add_invoice(db, customer, pet, invoice_no, *, visit_id=None, payment_status="paid"):
    inv = Invoice(
        invoice_no=invoice_no,
        customer_id=customer.id,
        pet_id=pet.id,
        visit_id=visit_id,
        invoice_date="2026-10-05",
        subtotal=10,
        total_amount=10,
        payment_status=payment_status,
    )
    db.add(inv)
    db.flush()
    return inv


def add_registration(db, customer, pet, visit, invoice, *, status="converted"):
    reg = WalkInRegistration(
        customer_id=customer.id,
        pet_id=pet.id,
        store="横岗店",
        biz_date="2026-10-05",
        kind="normal",
        fee_amount=10,
        status=status,
        visit_id=visit.id if visit is not None else None,
        invoice_id=invoice.id if invoice is not None else None,
    )
    db.add(reg)
    db.flush()
    return reg


with tempfile.TemporaryDirectory(dir=ROOT / "_test") as temp_dir:
    engine = create_engine(f"sqlite:///{Path(temp_dir) / 'test.db'}")
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine)()

    assert materials.manifest_kind_label("registration_invoice") == "挂号单"
    assert materials.manifest_kind_label("registration_invoice_image") == "挂号单"
    assert materials.manifest_kind_label("invoice") == "收费单"
    assert materials.manifest_kind_label("hospitalization") == "住院记录"

    customer, pet, visit = add_visit(db, "转入病历")
    direct = add_invoice(db, customer, pet, "DIRECT-1", visit_id=visit.id)
    reg_invoice = add_invoice(db, customer, pet, "REG-1", visit_id=None, payment_status="unpaid")
    second_reg_invoice = add_invoice(db, customer, pet, "REG-2", visit_id=None, payment_status="paid")
    add_registration(db, customer, pet, visit, reg_invoice)
    add_registration(db, customer, pet, visit, second_reg_invoice)
    other_customer, other_pet, other_visit = add_visit(db, "另一病历")
    other_invoice = add_invoice(db, other_customer, other_pet, "OTHER-REG", visit_id=None)
    add_registration(db, other_customer, other_pet, other_visit, other_invoice)

    bare_customer, bare_pet, bare_visit = add_visit(db, "无挂号")
    add_invoice(db, bare_customer, bare_pet, "BARE-1", visit_id=bare_visit.id)
    free_customer, free_pet, free_visit = add_visit(db, "免费挂号")
    add_registration(db, free_customer, free_pet, free_visit, None)

    dup_customer, dup_pet, dup_visit = add_visit(db, "重复关联")
    dup_invoice = add_invoice(db, dup_customer, dup_pet, "DUP-1", visit_id=dup_visit.id)
    add_registration(db, dup_customer, dup_pet, dup_visit, dup_invoice)

    filt_customer, filt_pet, filt_visit = add_visit(db, "状态过滤")
    cancelled_visit_invoice = add_invoice(
        db, filt_customer, filt_pet, "VISIT-CANCELLED", visit_id=filt_visit.id, payment_status="cancelled",
    )
    cancelled_reg_invoice = add_invoice(
        db, filt_customer, filt_pet, "REG-CANCELLED", visit_id=None, payment_status="cancelled",
    )
    refunded_reg_invoice = add_invoice(
        db, filt_customer, filt_pet, "REG-REFUNDED", visit_id=None, payment_status="refunded",
    )
    dropped_invoice = add_invoice(
        db, filt_customer, filt_pet, "REG-DROPPED", visit_id=None, payment_status="cancelled",
    )
    add_registration(db, filt_customer, filt_pet, filt_visit, cancelled_reg_invoice, status="converted")
    add_registration(db, filt_customer, filt_pet, filt_visit, refunded_reg_invoice, status="converted")
    add_registration(db, filt_customer, filt_pet, filt_visit, dropped_invoice, status="cancelled")

    old_customer, old_pet, old_visit = add_visit(db, "旧快照")
    old_reg_invoice = add_invoice(db, old_customer, old_pet, "OLD-REG", visit_id=None)
    add_registration(db, old_customer, old_pet, old_visit, old_reg_invoice)
    old_share = InsuranceMaterialShare(
        token="old-insurance-token",
        customer_id=old_customer.id,
        pet_id=old_pet.id,
        visit_id=old_visit.id,
        title="旧保险材料包",
        status="active",
        store="横岗店",
    )
    db.add(old_share)
    db.flush()
    old_manifest = json.dumps([{"kind": "medical_record", "label": "旧病历"}], ensure_ascii=False)
    old_snapshot = InsuranceMaterialSnapshot(
        share_id=old_share.id,
        version=1,
        manifest_json=old_manifest,
        zip_path="old.zip",
        file_count=1,
    )
    db.add(old_snapshot)
    db.commit()
    old_snapshot_id = old_snapshot.id
    reg_invoice_id = reg_invoice.id
    dup_invoice_id = dup_invoice.id

    manifest, rendered, _snapshot, zip_names = pack(db, visit.id, temp_dir)
    labels = [row["label"] for row in invoice_rows(manifest)]
    assert labels.count("挂号单 REG-1") == 1, labels
    assert labels.count("挂号单 REG-2") == 1, labels
    assert "收费单 DIRECT-1" in labels, labels
    assert "挂号单 OTHER-REG" not in labels, labels
    assert all(not name.endswith("收费单_REG-1.pdf") for name in zip_names)
    assert any(name.endswith("挂号单_REG-1.pdf") for name in zip_names), zip_names
    assert any(name.endswith("挂号单_REG-2.pdf") for name in zip_names), zip_names
    reg_renders = [
        row for row in rendered
        if row["template"] == "admin_invoice_print.html" and row["invoice_id"] == reg_invoice_id
    ]
    assert len(reg_renders) == 1, reg_renders
    assert reg_renders[0]["invoice_visit_id"] is None
    db.expire_all()
    assert db.get(Invoice, reg_invoice_id).visit_id is None
    image_labels = [row["label"] for row in manifest if row["kind"] == "registration_invoice_image"]
    assert any(label.startswith("挂号单 REG-1") for label in image_labels), image_labels
    print("PASS: 已转病历的挂号单进入材料包，且不改写 Invoice.visit_id")

    bare_manifest, _rendered, _snapshot, bare_zip = pack(db, bare_visit.id, temp_dir)
    assert not any(row["kind"] == "registration_invoice" for row in bare_manifest), bare_manifest
    assert "收费单 BARE-1" in [row["label"] for row in invoice_rows(bare_manifest)]
    assert not any("挂号单_" in name for name in bare_zip)
    free_manifest, _rendered, _snapshot, _free_zip = pack(db, free_visit.id, temp_dir)
    assert not any(row["kind"] == "registration_invoice" for row in free_manifest), free_manifest
    assert any(row["kind"] == "medical_record" for row in free_manifest)
    print("PASS: 没有挂号单时材料包仍能生成")

    dup_manifest, dup_rendered, _snapshot, dup_zip = pack(db, dup_visit.id, temp_dir)
    dup_labels = [row["label"] for row in invoice_rows(dup_manifest)]
    assert dup_labels == ["挂号单 DUP-1"], dup_labels
    assert sum(1 for row in dup_rendered if row["invoice_id"] == dup_invoice_id) == 1
    assert sum(1 for name in dup_zip if name.endswith("挂号单_DUP-1.pdf")) == 1
    assert not any(name.endswith("收费单_DUP-1.pdf") for name in dup_zip)
    db.expire_all()
    assert db.get(Invoice, dup_invoice_id).visit_id == dup_visit.id
    print("PASS: 同一张收费单只进包一次，并标成挂号单")

    filt_manifest, _rendered, _snapshot, _filt_zip = pack(db, filt_visit.id, temp_dir)
    filt_labels = [row["label"] for row in invoice_rows(filt_manifest)]
    assert "收费单 VISIT-CANCELLED" in filt_labels, filt_labels
    assert "挂号单 REG-CANCELLED" in filt_labels, filt_labels
    assert "挂号单 REG-REFUNDED" in filt_labels, filt_labels
    assert "挂号单 REG-DROPPED" not in filt_labels, filt_labels
    assert "收费单 REG-DROPPED" not in filt_labels, filt_labels
    assert db.get(Invoice, cancelled_visit_invoice.id).payment_status == "cancelled"
    assert db.get(Invoice, cancelled_reg_invoice.id).visit_id is None
    assert db.get(Invoice, refunded_reg_invoice.id).visit_id is None
    print("PASS: 取消和已退款的挂号单沿用收费单规则；已取消的挂号记录不进包")

    old_before = db.get(InsuranceMaterialSnapshot, old_snapshot_id).manifest_json
    old_new_manifest, _rendered, new_snapshot, _old_zip = pack(db, old_visit.id, temp_dir)
    db.expire_all()
    assert db.get(InsuranceMaterialSnapshot, old_snapshot_id).manifest_json == old_before
    assert "挂号单" not in old_before
    assert new_snapshot.version == 2
    assert any(row["label"] == "挂号单 OLD-REG" for row in old_new_manifest)
    print("PASS: 已生成的快照不改写，重新生成的新版本包含挂号单")

    db.close()
    engine.dispose()
