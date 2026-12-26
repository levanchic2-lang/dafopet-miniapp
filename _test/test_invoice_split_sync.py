"""收银台拆单后，同病历再开项目不得把已拆出明细重复挂回原单。"""

import json
import os
import sys
import tempfile
import uuid
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
TEMP_DIR = tempfile.TemporaryDirectory(prefix="tnr-invoice-split-sync-")
DB_PATH = Path(TEMP_DIR.name) / "test.db"
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"
os.environ["SESSION_SECRET"] = "invoice-split-sync-test"
os.environ["SESSION_HTTPS_ONLY"] = "0"
os.environ["ADMIN_PASSWORD"] = "split-sync-test"

from app.database import Base, SessionLocal, engine
from app.main import (
    _invoice_recompute_status,
    _sync_hospitalization_invoice,
    _sync_sales_order_invoice,
    _sync_visit_invoice,
)
from app.models import (
    Customer,
    ExamOrder,
    Hospitalization,
    Invoice,
    InvoiceItem,
    Payment,
    Pet,
    Prescription,
    PrescriptionItem,
    SalesOrder,
    SalesOrderItem,
    Visit,
)


Base.metadata.create_all(bind=engine)


def _session():
    return SessionLocal()


def _seed_visit(db, suffix: str):
    customer = Customer(name=f"拆单测试主人{suffix}", phone=f"1390000{suffix}")
    db.add(customer)
    db.flush()
    pet = Pet(customer_id=customer.id, name=f"拆单测试宠{suffix}", species="cat", store="横岗店")
    db.add(pet)
    db.flush()
    visit = Visit(
        customer_id=customer.id,
        pet_id=pet.id,
        visit_date="2026-12-26",
        visit_type="outpatient",
        status="open",
        store="横岗店",
        vet_name="测试医生",
    )
    db.add(visit)
    db.flush()
    return customer, pet, visit


def _add_prescription(db, visit, drugs):
    presc = Prescription(
        visit_id=visit.id,
        customer_id=visit.customer_id,
        pet_id=visit.pet_id,
        prescribed_date="2026-12-26",
        status="issued",
        total_amount=round(sum(price * qty for _, qty, price in drugs), 2),
        created_by="test",
    )
    db.add(presc)
    db.flush()
    for name, qty, price in drugs:
        db.add(PrescriptionItem(
            prescription_id=presc.id,
            drug_name=name,
            quantity_num=qty,
            unit_price=price,
            subtotal=round(qty * price, 2),
        ))
    db.flush()
    return presc


def _add_exam(db, visit, items):
    payload = [
        {"name": name, "qty": qty, "unit_price": price}
        for name, qty, price in items
    ]
    order = ExamOrder(
        visit_id=visit.id,
        items_json=json.dumps(payload, ensure_ascii=False),
        status="pending",
        created_by="test",
        upload_token=uuid.uuid4().hex,
    )
    db.add(order)
    db.flush()
    return order


def _invoice_items(db, invoice_id):
    return db.query(InvoiceItem).filter(InvoiceItem.invoice_id == invoice_id).all()


def _visit_invoices(db, visit_id, status=None):
    q = db.query(Invoice).filter(Invoice.visit_id == visit_id)
    if status:
        q = q.filter(Invoice.payment_status == status)
    return q.order_by(Invoice.id.asc()).all()


def _line_keys(items):
    return sorted(
        (it.ref_type, int(it.ref_id or 0), it.description, round(float(it.subtotal or 0), 2))
        for it in items
    )


def _all_visit_line_keys(db, visit_id):
    keys = []
    for inv in _visit_invoices(db, visit_id):
        if inv.payment_status == "cancelled":
            continue
        keys.extend(_line_keys(_invoice_items(db, inv.id)))
    return keys


def _assert_no_duplicate_visit_lines(db, visit_id):
    seen = {}
    for inv in _visit_invoices(db, visit_id):
        if inv.payment_status == "cancelled":
            continue
        for it in _invoice_items(db, inv.id):
            key = (it.ref_type, int(it.ref_id or 0), it.description)
            seen.setdefault(key, []).append(inv.id)
    dup = {key: ids for key, ids in seen.items() if len(ids) > 1}
    assert not dup, f"同一明细挂在多张收费单上: {dup}"


def _recompute_invoice(db, inv):
    items = _invoice_items(db, inv.id)
    sub = round(sum(float(it.subtotal or 0) for it in items), 2)
    inv.subtotal = sub
    inv.total_amount = round(sub - float(inv.discount_amount or 0), 2)


def _split_invoice(db, inv, descriptions):
    chosen = [it for it in _invoice_items(db, inv.id) if it.description in descriptions]
    assert chosen, f"找不到要拆出的明细: {descriptions}"
    remain = [it for it in _invoice_items(db, inv.id) if it.id not in {row.id for row in chosen}]
    assert remain, "拆单后原单至少留一项"
    new_inv = Invoice(
        invoice_no=f"SPLIT-{inv.id}",
        customer_id=inv.customer_id,
        pet_id=inv.pet_id,
        visit_id=inv.visit_id,
        invoice_date=inv.invoice_date,
        store=inv.store,
        created_by="test",
        payment_status="unpaid",
    )
    db.add(new_inv)
    db.flush()
    for it in chosen:
        it.invoice_id = new_inv.id
    db.flush()
    _recompute_invoice(db, inv)
    _recompute_invoice(db, new_inv)
    db.flush()
    return new_inv


def _mark_paid(db, inv, amount=None, method="cash"):
    pay_amount = float(inv.total_amount or 0) if amount is None else float(amount)
    db.add(Payment(
        invoice_id=inv.id,
        customer_id=inv.customer_id,
        method=method,
        amount=pay_amount,
        status="success",
        store=inv.store or "横岗店",
        operator="test",
    ))
    db.flush()
    _invoice_recompute_status(db, inv)
    db.flush()


def _zero_settle(db, inv):
    inv.discount_amount = float(inv.subtotal or 0)
    inv.total_amount = 0.0
    inv.payment_status = "paid"
    inv.payment_method = "free"
    db.flush()
    _invoice_recompute_status(db, inv)
    db.flush()
    db.refresh(inv)
    assert inv.payment_status == "paid", f"0 元结算后应变 paid，实际 {inv.payment_status}"
    assert float(inv.total_amount or 0) == 0.0


def test_split_unpaid_then_new_exam_does_not_duplicate():
    db = _session()
    try:
        _, _, visit = _seed_visit(db, "1001")
        exam_a = _add_exam(db, visit, [("血常规", 1, 80)])
        presc = _add_prescription(db, visit, [("阿莫西林", 1, 40)])
        inv_a = _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        assert inv_a is not None
        exam_desc = f"[检查#{exam_a.id}] 血常规"
        presc_desc = f"[处方#{presc.id}] 阿莫西林"
        inv_b = _split_invoice(db, inv_a, {exam_desc})
        db.commit()

        exam_c = _add_exam(db, visit, [("生化", 1, 120)])
        _sync_visit_invoice(db, visit.id, "test")
        db.commit()

        db.refresh(inv_a)
        db.refresh(inv_b)
        keys_a = {it.description for it in _invoice_items(db, inv_a.id)}
        keys_b = {it.description for it in _invoice_items(db, inv_b.id)}
        assert exam_desc in keys_b
        assert exam_desc not in keys_a
        assert presc_desc in keys_a
        assert f"[检查#{exam_c.id}] 生化" in keys_a
        assert abs(float(inv_a.total_amount) - 160) < 0.01
        assert abs(float(inv_b.total_amount) - 80) < 0.01
        _assert_no_duplicate_visit_lines(db, visit.id)
    finally:
        db.close()


def test_split_zero_settle_then_new_item_does_not_restore():
    db = _session()
    try:
        _, _, visit = _seed_visit(db, "1002")
        exam_a = _add_exam(db, visit, [("皮肤刮片", 1, 60)])
        presc = _add_prescription(db, visit, [("外用药", 1, 35)])
        inv_a = _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        exam_desc = f"[检查#{exam_a.id}] 皮肤刮片"
        inv_b = _split_invoice(db, inv_a, {exam_desc})
        _zero_settle(db, inv_b)
        db.commit()

        exam_c = _add_exam(db, visit, [("耳镜", 1, 50)])
        _add_prescription(db, visit, [("滴耳液", 1, 28)])
        _sync_visit_invoice(db, visit.id, "test")
        db.commit()

        db.refresh(inv_a)
        db.refresh(inv_b)
        keys_a = {it.description for it in _invoice_items(db, inv_a.id)}
        assert exam_desc not in keys_a
        assert f"[处方#{presc.id}] 外用药" in keys_a
        assert f"[检查#{exam_c.id}] 耳镜" in keys_a
        assert inv_b.payment_status == "paid"
        unpaid = _visit_invoices(db, visit.id, "unpaid")
        unpaid_descs = {it.description for inv in unpaid for it in _invoice_items(db, inv.id)}
        assert exam_desc not in unpaid_descs
        _assert_no_duplicate_visit_lines(db, visit.id)
    finally:
        db.close()


def test_split_full_and_partial_payment_then_new_item():
    db = _session()
    try:
        _, _, visit = _seed_visit(db, "1003")
        exam_a = _add_exam(db, visit, [("X光", 1, 150)])
        _add_prescription(db, visit, [("止痛药", 1, 45)])
        inv_a = _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        exam_desc = f"[检查#{exam_a.id}] X光"
        inv_b = _split_invoice(db, inv_a, {exam_desc})
        _mark_paid(db, inv_b)
        db.commit()
        assert inv_b.payment_status == "paid"

        exam_c = _add_exam(db, visit, [("B超", 1, 180)])
        _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        keys_a = {it.description for it in _invoice_items(db, inv_a.id)}
        assert exam_desc not in keys_a
        assert f"[检查#{exam_c.id}] B超" in keys_a
        _assert_no_duplicate_visit_lines(db, visit.id)

        _, _, visit2 = _seed_visit(db, "1004")
        exam_p = _add_exam(db, visit2, [("抗体检测", 1, 90)])
        _add_prescription(db, visit2, [("营养膏", 1, 30)])
        inv_p = _sync_visit_invoice(db, visit2.id, "test")
        db.commit()
        exam_p_desc = f"[检查#{exam_p.id}] 抗体检测"
        inv_q = _split_invoice(db, inv_p, {exam_p_desc})
        _mark_paid(db, inv_q, amount=40)
        db.commit()
        exam_r = _add_exam(db, visit2, [("粪检", 1, 55)])
        _sync_visit_invoice(db, visit2.id, "test")
        db.commit()
        keys_p = {it.description for it in _invoice_items(db, inv_p.id)}
        keys_q = {it.description for it in _invoice_items(db, inv_q.id)}
        assert exam_p_desc in keys_q
        assert exam_p_desc not in keys_p
        assert f"[检查#{exam_r.id}] 粪检" in keys_p
        _assert_no_duplicate_visit_lines(db, visit2.id)
    finally:
        db.close()


def test_partial_doc_split_keeps_remaining_lines():
    db = _session()
    try:
        _, _, visit = _seed_visit(db, "1005")
        exam = _add_exam(db, visit, [("血常规", 1, 80), ("生化", 1, 120), ("电解质", 1, 70)])
        _add_prescription(db, visit, [("消炎药", 1, 25)])
        inv_a = _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        split_desc = f"[检查#{exam.id}] 生化"
        keep_a = f"[检查#{exam.id}] 血常规"
        keep_b = f"[检查#{exam.id}] 电解质"
        inv_b = _split_invoice(db, inv_a, {split_desc})
        db.commit()

        exam_new = _add_exam(db, visit, [("试纸", 1, 20)])
        _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        keys_a = {it.description for it in _invoice_items(db, inv_a.id)}
        keys_b = {it.description for it in _invoice_items(db, inv_b.id)}
        assert split_desc in keys_b and split_desc not in keys_a
        assert keep_a in keys_a and keep_b in keys_a
        assert f"[检查#{exam_new.id}] 试纸" in keys_a
        _assert_no_duplicate_visit_lines(db, visit.id)

        _mark_paid(db, inv_b)
        db.commit()
        exam_after = _add_exam(db, visit, [("血压", 1, 30)])
        _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        keys_a = {it.description for it in _invoice_items(db, inv_a.id)}
        assert split_desc not in keys_a
        assert keep_a in keys_a and keep_b in keys_a
        assert f"[检查#{exam_after.id}] 血压" in keys_a
        _assert_no_duplicate_visit_lines(db, visit.id)
    finally:
        db.close()


def test_unsplit_visit_still_syncs_create_edit_void():
    db = _session()
    try:
        _, _, visit = _seed_visit(db, "1006")
        presc = _add_prescription(db, visit, [("头孢", 1, 36)])
        exam = _add_exam(db, visit, [("血常规", 1, 80)])
        inv = _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        assert abs(float(inv.total_amount) - 116) < 0.01

        exam.items_json = json.dumps(
            [{"name": "血常规", "qty": 1, "unit_price": 80}, {"name": "CRP", "qty": 1, "unit_price": 50}],
            ensure_ascii=False,
        )
        db.flush()
        inv = _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        descs = {it.description for it in _invoice_items(db, inv.id)}
        assert f"[检查#{exam.id}] CRP" in descs
        assert abs(float(inv.total_amount) - 166) < 0.01

        exam.status = "voided"
        db.flush()
        inv = _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        descs = {it.description for it in _invoice_items(db, inv.id)}
        assert f"[检查#{exam.id}] 血常规" not in descs
        assert f"[处方#{presc.id}] 头孢" in descs
        assert abs(float(inv.total_amount) - 36) < 0.01

        presc.status = "voided"
        db.flush()
        inv = _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        unpaid = _visit_invoices(db, visit.id, "unpaid")
        assert unpaid == []
        assert inv is None
    finally:
        db.close()


def test_manual_item_and_discount_target_selection():
    db = _session()
    try:
        _, _, visit = _seed_visit(db, "1007")
        exam = _add_exam(db, visit, [("心超", 1, 200)])
        _add_prescription(db, visit, [("心脏药", 1, 60)])
        inv_a = _sync_visit_invoice(db, visit.id, "test")
        db.add(InvoiceItem(
            invoice_id=inv_a.id,
            ref_type="manual",
            ref_id=None,
            description="手工加收耗材",
            quantity=1,
            unit_price=15,
            subtotal=15,
        ))
        db.flush()
        _recompute_invoice(db, inv_a)
        db.commit()

        inv_b = _split_invoice(db, inv_a, {f"[检查#{exam.id}] 心超"})
        inv_a.discount_amount = 10
        _recompute_invoice(db, inv_a)
        db.commit()

        exam_c = _add_exam(db, visit, [("心电图", 1, 70)])
        target = _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        db.refresh(inv_a)
        db.refresh(inv_b)
        keys_a = {it.description for it in _invoice_items(db, inv_a.id)}
        keys_b = {it.description for it in _invoice_items(db, inv_b.id)}
        assert "手工加收耗材" in keys_a
        assert f"[检查#{exam.id}] 心超" in keys_b
        assert f"[检查#{exam.id}] 心超" not in keys_a
        # 原单已有折扣，新项目应落到无折扣的拆出单，且不改原单已有明细集合之外的占用关系。
        assert target.id == inv_b.id
        assert f"[检查#{exam_c.id}] 心电图" in keys_b
        assert f"[检查#{exam_c.id}] 心电图" not in keys_a
        _assert_no_duplicate_visit_lines(db, visit.id)
    finally:
        db.close()


def test_void_split_exam_clears_unpaid_copies():
    db = _session()
    try:
        _, _, visit = _seed_visit(db, "1008")
        exam = _add_exam(db, visit, [("PCR", 1, 160)])
        presc = _add_prescription(db, visit, [("喷剂", 1, 22)])
        inv_a = _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        exam_desc = f"[检查#{exam.id}] PCR"
        inv_b = _split_invoice(db, inv_a, {exam_desc})
        db.commit()
        exam.status = "voided"
        db.flush()
        _sync_visit_invoice(db, visit.id, "test")
        db.commit()
        remaining = []
        for inv in _visit_invoices(db, visit.id):
            remaining.extend(_invoice_items(db, inv.id))
        descs = {it.description for it in remaining}
        assert exam_desc not in descs
        assert f"[处方#{presc.id}] 喷剂" in descs
        _assert_no_duplicate_visit_lines(db, visit.id)
        leftover_b = db.get(Invoice, inv_b.id)
        if leftover_b is not None:
            assert exam_desc not in {it.description for it in _invoice_items(db, leftover_b.id)}
    finally:
        db.close()


def test_standalone_sales_order_split_sync():
    db = _session()
    try:
        customer, pet, _visit = _seed_visit(db, "1009")
        order = SalesOrder(
            customer_id=customer.id,
            pet_id=pet.id,
            order_date="2026-12-26",
            status="pending",
            total_amount=90,
            created_by="test",
        )
        db.add(order)
        db.flush()
        db.add(SalesOrderItem(order_id=order.id, item_name="罐头", quantity=1, unit_price=40, subtotal=40))
        db.add(SalesOrderItem(order_id=order.id, item_name="猫砂", quantity=1, unit_price=50, subtotal=50))
        db.flush()
        inv = _sync_sales_order_invoice(db, order.id, "test")
        db.commit()
        inv_b = _split_invoice(db, inv, {f"[销售#{order.id}] 罐头"})
        db.commit()
        db.add(SalesOrderItem(order_id=order.id, item_name="零食", quantity=1, unit_price=18, subtotal=18))
        db.flush()
        _sync_sales_order_invoice(db, order.id, "test")
        db.commit()
        keys_a = {it.description for it in _invoice_items(db, inv.id)}
        keys_b = {it.description for it in _invoice_items(db, inv_b.id)}
        assert f"[销售#{order.id}] 罐头" in keys_b
        assert f"[销售#{order.id}] 罐头" not in keys_a
        assert f"[销售#{order.id}] 猫砂" in keys_a
        assert f"[销售#{order.id}] 零食" in keys_a
        all_keys = []
        for row in (inv, inv_b):
            all_keys.extend(_line_keys(_invoice_items(db, row.id)))
        descs = [key[2] for key in all_keys]
        assert descs.count(f"[销售#{order.id}] 罐头") == 1
    finally:
        db.close()


def test_hospitalization_split_does_not_rewrite_other_items():
    db = _session()
    try:
        customer, pet, visit = _seed_visit(db, "1010")
        hosp = Hospitalization(
            customer_id=customer.id,
            pet_id=pet.id,
            visit_id=visit.id,
            store="横岗店",
            status="discharged",
            billing_mode="simple",
            billing_days=2,
            daily_rate_override=80,
            rate_label="普通笼位",
        )
        db.add(hosp)
        db.flush()
        inv = _sync_hospitalization_invoice(db, hosp, "test")
        db.add(InvoiceItem(
            invoice_id=inv.id,
            ref_type="manual",
            description="住院耗材",
            quantity=1,
            unit_price=20,
            subtotal=20,
        ))
        db.flush()
        _recompute_invoice(db, inv)
        db.commit()
        hosp_desc = f"[住院#{hosp.id}] 普通笼位 × 2 天"
        inv_b = _split_invoice(db, inv, {hosp_desc})
        db.commit()
        hosp.billing_days = 3
        db.flush()
        _sync_hospitalization_invoice(db, hosp, "test")
        db.commit()
        db.refresh(inv)
        db.refresh(inv_b)
        keys_a = {it.description for it in _invoice_items(db, inv.id)}
        keys_b = {it.description: it for it in _invoice_items(db, inv_b.id)}
        assert "住院耗材" in keys_a
        assert hosp_desc not in keys_a
        kept_b = db.get(Invoice, inv_b.id)
        assert kept_b is not None
        updated = [it for it in _invoice_items(db, kept_b.id) if it.ref_type == "hospitalization"]
        assert len(updated) == 1
        assert abs(float(updated[0].quantity) - 3) < 0.01
        assert abs(float(updated[0].subtotal) - 240) < 0.01
        assert "住院耗材" not in {it.description for it in _invoice_items(db, kept_b.id)}
    finally:
        db.close()


def main():
    tests = [
        test_split_unpaid_then_new_exam_does_not_duplicate,
        test_split_zero_settle_then_new_item_does_not_restore,
        test_split_full_and_partial_payment_then_new_item,
        test_partial_doc_split_keeps_remaining_lines,
        test_unsplit_visit_still_syncs_create_edit_void,
        test_manual_item_and_discount_target_selection,
        test_void_split_exam_clears_unpaid_copies,
        test_standalone_sales_order_split_sync,
        test_hospitalization_split_does_not_rewrite_other_items,
    ]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"PASS: {fn.__name__}")
        except Exception as exc:
            failed += 1
            print(f"FAIL: {fn.__name__}: {type(exc).__name__}: {exc}")
            import traceback
            traceback.print_exc()
    if failed:
        raise SystemExit(1)
    print("PASS: invoice split sync")


if __name__ == "__main__":
    try:
        main()
    finally:
        engine.dispose()
        TEMP_DIR.cleanup()
