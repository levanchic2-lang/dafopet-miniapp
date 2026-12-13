"""TNR 门店名称、地址和预约门店核对。

地址以官网门店资料 app.public_info.STORES 为准。比较时把全名、短名、
半角括号和历史写法「龙华店」看成同一家店。
"""

from __future__ import annotations

from app.public_info import STORES as PUBLIC_STORES

# 旧版小程序不会带这个值。只有新版在「需要更换门店」并确认后才提交。
STORE_OVERRIDE_ACK = "applicant-confirmed-store-change"

_DONG = next(item for item in PUBLIC_STORES if item["slug"] == "donghuan")
_HENG = next(item for item in PUBLIC_STORES if item["slug"] == "henggang")


def _card(short: str, public: dict[str, str], district: str, title: str, aliases: tuple[str, ...]) -> dict[str, str]:
    return {
        "short": short,
        "full": public["name"],
        "district": district,
        "title": title,
        "address": public["address"],
        "aliases": aliases,
    }


CARDS: tuple[dict, ...] = (
    _card(
        "东环店",
        _DONG,
        "龙华区",
        "东环店 · 龙华区",
        ("东环店", "龙华店", "大风动物医院（东环店）", "大风动物医院(东环店)"),
    ),
    _card(
        "横岗店",
        _HENG,
        "龙岗区",
        "横岗店 · 龙岗区横岗街道",
        ("横岗店", "大风动物医院（横岗店）", "大风动物医院(横岗店)"),
    ),
)


def _norm(value: str) -> str:
    return (value or "").strip().replace("(", "（").replace(")", "）").replace(" ", "")


def canonical_short(value: str) -> str:
    """把各种写法收成「东环店」或「横岗店」。认不出就返回空字符串。"""
    text = _norm(value)
    if not text:
        return ""
    for card in CARDS:
        if text in {_norm(item) for item in card["aliases"]} or text == _norm(card["full"]):
            return card["short"]
    if "东环" in text or text == "龙华店":
        return "东环店"
    if "横岗" in text:
        return "横岗店"
    return ""


def card_for(value: str) -> dict | None:
    short = canonical_short(value)
    for card in CARDS:
        if card["short"] == short:
            return card
    return None


def same_store(left: str, right: str) -> bool:
    a = canonical_short(left)
    b = canonical_short(right)
    return bool(a and b and a == b)


def address_district(address: str) -> str:
    """只认地址里明确写出的区。两个区同时出现时不判断，避免误伤。"""
    text = address or ""
    longhua = ("龙华区" in text) or ("龙华新区" in text)
    longgang = "龙岗区" in text
    if longhua and longgang:
        return ""
    if longhua:
        return "龙华区"
    if longgang:
        return "龙岗区"
    return ""


def address_store_warning(address: str, clinic_store: str) -> str:
    """地址区域和门店明显对不上时给一句提示。对不上也不拦截。"""
    district = address_district(address)
    short = canonical_short(clinic_store)
    if district == "龙华区" and short == "横岗店":
        return "地址在龙华区，申请门店是横岗店"
    if district == "龙岗区" and short == "东环店":
        return "地址在龙岗区，申请门店是东环店"
    return ""


def customer_booking_store_check(
    app_store: str,
    requested_store: str,
    ack: str,
    current_store: str | None = None,
) -> tuple[str | None, bool | None]:
    """客户提交 TNR 预约时核对门店。

    返回 (错误文案, 是否标记不一致)。
    第二项为 None 表示不要改现有标记（例如改期但门店没变）。
    门店与申请一致时第二项为 False，调用方应清掉旧标记。
    """
    app_short = canonical_short(app_store)
    req_short = canonical_short(requested_store)
    if not app_short or not req_short:
        return None, None
    if app_short == req_short:
        return None, False
    if current_store is not None and canonical_short(current_store) == req_short:
        return None, None
    if (ack or "").strip() == STORE_OVERRIDE_ACK:
        return None, True
    return f"本申请登记的门店是{app_short}。", None


def result_item_name(clinic_store: str = "") -> str:
    """审核通过通知里唯一的文本位。不超过微信 thing 字段的 20 字。"""
    short = canonical_short(clinic_store)
    if not short:
        return "流浪猫TNR申请"
    return f"流浪猫TNR·{short}"[:20]
