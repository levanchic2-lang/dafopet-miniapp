/**
 * 申请页不再预填门店，预约页换店要带明确确认标记。
 */
const assert = require("assert");
const fs = require("fs");
const path = require("path");

const root = path.resolve(__dirname, "..");
const stores = require(path.join(root, "miniapp/utils/clinic_stores"));

assert.strictEqual(stores.OVERRIDE_ACK, "applicant-confirmed-store-change");
assert.strictEqual(stores.canonicalStore("横岗店"), "大风动物医院（横岗店）");
assert.strictEqual(stores.canonicalStore("龙华店"), "大风动物医院（东环店）");
assert.strictEqual(stores.canonicalStore("大风动物医院(东环店)"), "大风动物医院（东环店）");
assert.strictEqual(
  stores.districtWarning("龙华区", "大风动物医院（横岗店）"),
  "地址在龙华区，您选的是横岗店。请再核对门店地址。"
);
assert.strictEqual(
  stores.districtWarning("龙岗区横岗街道", "大风动物医院（东环店）"),
  "地址在龙岗区，您选的是东环店。请再核对门店地址。"
);
assert.strictEqual(stores.districtWarning("龙华街道", "大风动物医院（横岗店）"), "");
assert.strictEqual(stores.districtWarning("罗湖区", "大风动物医院（东环店）"), "");
assert.strictEqual(stores.districtWarning("龙华区龙岗区", "大风动物医院（横岗店）"), "");
assert.strictEqual(stores.districtWarning("龙岗区", "大风动物医院（横岗店）"), "");
assert.ok(stores.CARDS[0].address.indexOf("建设路150号聚豪国际108") >= 0);
assert.ok(stores.CARDS[1].address.indexOf("隆盛花园S2栋商铺A1013") >= 0);

function read(rel) {
  return fs.readFileSync(path.join(root, rel), "utf8");
}

const applyJs = read("miniapp/pages/apply/index.js");
const applyWxml = read("miniapp/pages/apply/index.wxml");
assert.ok(!applyJs.includes('clinic_store: "大风动物医院（东环店）"'));
assert.ok(applyJs.includes('clinic_store: ""'));
assert.ok(applyJs.includes("确认提交"));
assert.ok(applyJs.includes("返回修改"));
assert.ok(applyJs.includes("onPickStore"));
assert.ok(applyJs.indexOf("请确认门店") < applyJs.indexOf("_askReviewSubscribeThenSubmit"));
assert.ok(applyWxml.includes("onPickStore"));
assert.ok(applyWxml.includes("item.title"));
assert.ok(applyWxml.includes("item.address"));
assert.ok(applyWxml.includes("storeAreaWarning"));
assert.ok(!applyWxml.includes("请选择门店"));

const bookJs = read("miniapp/pages/appointment/index.js");
const bookWxml = read("miniapp/pages/appointment/index.wxml");
assert.ok(bookJs.includes("需要更换门店") || bookWxml.includes("需要更换门店"));
assert.ok(bookJs.includes("确认更换"));
assert.ok(bookJs.includes("store_override_ack"));
assert.ok(bookJs.includes("_bindTnrApplicationStore"));
assert.ok(bookJs.includes("申请时登记的门店"));
assert.ok(bookWxml.includes("tnrStoreKicker"));
assert.ok(bookWxml.includes("需要更换门店"));
assert.ok(bookWxml.includes("美容服务仅限横岗店"));

const body = read("templates/includes/apply_body.html");
assert.ok(body.includes('id="clinic_store" name="clinic_store" value=""'));
assert.ok(body.includes("确认提交"));
assert.ok(body.includes("返回修改"));
assert.ok(!body.includes("<option value=\"大风动物医院（东环店）\" selected"));

const legacy = read("templates/apply.html");
assert.ok(legacy.includes("<option value=\"\" selected>请选择门店</option>"));
assert.ok(!legacy.includes("<option value=\"大风动物医院（东环店）\">大风动物医院（东环店）</option>"));

console.log("ok");
