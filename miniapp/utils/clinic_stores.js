/**
 * 两家门店的展示资料。地址与官网 app/public_info.py 的门店资料一致。
 * 申请页和预约页共用，避免各写一套。
 */

const OVERRIDE_ACK = "applicant-confirmed-store-change";

const CARDS = [
  {
    value: "大风动物医院（东环店）",
    short: "东环店",
    title: "东环店 · 龙华区",
    district: "龙华区",
    address: "深圳市龙华区龙华街道三联社区建设路150号聚豪国际108",
  },
  {
    value: "大风动物医院（横岗店）",
    short: "横岗店",
    title: "横岗店 · 龙岗区横岗街道",
    district: "龙岗区",
    address: "深圳市龙岗区横岗街道华侨新村社区隆盛花园S2栋商铺A1013",
  },
];

function canonicalStore(value) {
  const text = String(value || "").trim().replace(/\(/g, "（").replace(/\)/g, "）").replace(/ /g, "");
  if (!text) return "";
  if (text === "东环店" || text === "龙华店" || text.indexOf("东环") >= 0) return CARDS[0].value;
  if (text === "横岗店" || text.indexOf("横岗") >= 0) return CARDS[1].value;
  return text;
}

function cardFor(value) {
  const full = canonicalStore(value);
  for (let i = 0; i < CARDS.length; i += 1) {
    if (CARDS[i].value === full || CARDS[i].short === String(value || "").trim()) return CARDS[i];
  }
  return null;
}

function otherCard(value) {
  const current = cardFor(value);
  for (let i = 0; i < CARDS.length; i += 1) {
    if (!current || CARDS[i].value !== current.value) return CARDS[i];
  }
  return null;
}

function districtWarning(districtName, storeValue) {
  const district = String(districtName || "");
  const card = cardFor(storeValue);
  if (!card) return "";
  const longhua = district.indexOf("龙华区") >= 0 || district.indexOf("龙华新区") >= 0;
  const longgang = district.indexOf("龙岗区") >= 0;
  if (longhua && longgang) return "";
  if (longhua && card.short === "横岗店") {
    return "地址在龙华区，您选的是横岗店。请再核对门店地址。";
  }
  if (longgang && card.short === "东环店") {
    return "地址在龙岗区，您选的是东环店。请再核对门店地址。";
  }
  return "";
}

module.exports = {
  OVERRIDE_ACK: OVERRIDE_ACK,
  CARDS: CARDS,
  canonicalStore: canonicalStore,
  cardFor: cardFor,
  otherCard: otherCard,
  districtWarning: districtWarning,
};
