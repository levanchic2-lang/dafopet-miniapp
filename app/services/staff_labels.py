"""员工看得见的枚举中文。

库里的代码保持英文。对话办理确认卡把这些代码换成中文再给员工看，
确认写回时再解析回原来的代码。

病历类型跟电脑端病历表单实际生效的那份中文一致（门诊 / 复诊 / 术后 /
疫苗 / 术前面诊 / 其他）。surgery、beauty 出现在回访规则和历史病历里，
沿用回访调度里的「手术」「美容」。
疫苗类型跟员工端预防开单的选项一致。驱虫类型跟预防开单芯片一致。
"""
from __future__ import annotations

MISSING = "未填写"
UNKNOWN = "未标明"

VISIT_TYPES = {
    "outpatient": "门诊",
    "followup": "复诊",
    "postop": "术后",
    "vaccine": "疫苗",
    "surgery_consult": "术前面诊",
    "surgery": "手术",
    "beauty": "美容",
    "other": "其他",
}
VISIT_TYPE_ALIASES = {
    "门诊": "outpatient",
    "复诊": "followup",
    "回访": "followup",
    "术后": "postop",
    "术后复查": "postop",
    "疫苗": "vaccine",
    "疫苗接种": "vaccine",
    "术前面诊": "surgery_consult",
    "手术咨询": "surgery_consult",
    "术前": "surgery_consult",
    "手术": "surgery",
    "美容": "beauty",
    "其他": "other",
}

VACCINE_TYPES = {
    "rabies": "狂犬疫苗",
    "combo_3": "猫三联",
    "combo_6": "犬六联",
    "canine_8": "犬八联",
    "other": "其他疫苗",
}
VACCINE_TYPE_ALIASES = {
    "狂犬": "rabies",
    "狂犬疫苗": "rabies",
    "三联": "combo_3",
    "猫三联": "combo_3",
    "六联": "combo_6",
    "犬六联": "combo_6",
    "八联": "canine_8",
    "犬八联": "canine_8",
    "其他": "other",
    "其他疫苗": "other",
}
_VACCINE_NAME_HINTS = (
    ("狂犬", "rabies"),
    ("八联", "canine_8"),
    ("六联", "combo_6"),
    ("三联", "combo_3"),
)

DEWORM_TYPES = {
    "external": "体外",
    "internal": "体内",
    "combo": "体内外同驱",
}
DEWORM_TYPE_ALIASES = {
    "体外": "external",
    "体内": "internal",
    "体内外": "combo",
    "体内外同驱": "combo",
    "内外同驱": "combo",
    "体外驱虫": "external",
    "体内驱虫": "internal",
    "both": "combo",
}
_DEWORM_DISPLAY_EXTRA = {"both": "体内外同驱"}

APPOINTMENT_CATEGORIES = {
    "outpatient": "门诊",
    "surgery": "手术",
    "tnr": "TNR",
    "washcare": "洗护",
    "grooming": "造型",
    "beauty": "美容",
}

SPECIES = {"cat": "猫", "dog": "犬", "other": "其他"}
GENDERS = {"male": "公", "female": "母", "unknown": "未知"}
VISIT_STATUSES = {"open": "进行中", "closed": "已结束"}

_GROUPS = {
    "visit_type": VISIT_TYPES,
    "vaccine_type": VACCINE_TYPES,
    "deworm_type": DEWORM_TYPES,
    "appointment_category": APPOINTMENT_CATEGORIES,
    "species": SPECIES,
    "gender": GENDERS,
    "visit_status": VISIT_STATUSES,
}
_ALIASES = {
    "visit_type": VISIT_TYPE_ALIASES,
    "vaccine_type": VACCINE_TYPE_ALIASES,
    "deworm_type": DEWORM_TYPE_ALIASES,
    "appointment_category": {},
    "species": {},
    "gender": {},
    "visit_status": {},
}
_DISPLAY_EXTRA = {
    "deworm_type": _DEWORM_DISPLAY_EXTRA,
}
_CARD_FIELDS = {
    "visit_chart": ("visit_type",),
    "vaccine": ("vaccine_type",),
    "deworming": ("deworm_type",),
}
_FIELD_GROUP = {
    "visit_type": "visit_type",
    "vaccine_type": "vaccine_type",
    "deworm_type": "deworm_type",
}


def _clean(value) -> str:
    return str(value or "").strip()


def _ascii_token(text: str) -> bool:
    return bool(text) and all(ord(ch) < 128 for ch in text)


def label_from(mapping: dict[str, str], value, *, blank: str = MISSING, unknown: str = UNKNOWN) -> str:
    """已知代码或中文标签原样给出中文。空值给 blank，不认识的英文代码给 unknown。"""
    text = _clean(value)
    if not text:
        return blank
    if text in mapping:
        return mapping[text]
    folded = text.casefold()
    for key, label in mapping.items():
        if key.casefold() == folded:
            return label
    if text in mapping.values():
        return text
    if _ascii_token(text):
        return unknown
    return text


def code_from(mapping: dict[str, str], aliases: dict[str, str], value) -> str:
    """中文标签或英文代码都解析回库存代码。对不上返回空字符串。"""
    text = _clean(value)
    if not text or text in {MISSING, UNKNOWN}:
        return ""
    folded = text.casefold()
    for key in mapping:
        if key.casefold() == folded:
            return aliases.get(key, key)
    if text in aliases:
        return aliases[text]
    reverse: dict[str, str] = {}
    for key, label in mapping.items():
        reverse.setdefault(label, aliases.get(key, key))
    return reverse.get(text, "")


def display_label(group: str, value, *, blank: str = MISSING, unknown: str = UNKNOWN) -> str:
    mapping = dict(_GROUPS[group])
    mapping.update(_DISPLAY_EXTRA.get(group) or {})
    return label_from(mapping, value, blank=blank, unknown=unknown)


def parse_code(group: str, value) -> str:
    return code_from(_GROUPS[group], _ALIASES.get(group) or {}, value)


def vaccine_type_from_name(name: str) -> str:
    """按品名里的「三联 / 六联 / 八联 / 狂犬」推断疫苗代码。对不上返回空。"""
    text = name or ""
    for hint, code in _VACCINE_NAME_HINTS:
        if hint and hint in text:
            return code
    folded = text.casefold()
    for code in VACCINE_TYPES:
        if code and code in folded:
            return code
    return ""


def yes_no_label(value) -> str:
    text = _clean(value).casefold()
    if text in {"是", "true", "1", "yes", "y"}:
        return "是"
    if text in {"否", "false", "0", "no", "n", ""}:
        return "否"
    if _ascii_token(_clean(value)):
        return UNKNOWN
    return _clean(value)


def present_card_fields(kind: str, fields: dict | None, specs: list | None = None) -> dict:
    """确认卡交给页面的字段副本。只改员工能看见的枚举，不改库存代码。"""
    shown = dict(fields or {})
    spec_keys = {row.get("key") for row in (specs or []) if isinstance(row, dict)}
    for key in _CARD_FIELDS.get(kind, ()):
        if spec_keys and key not in spec_keys:
            continue
        if key not in shown and not spec_keys:
            continue
        shown[key] = display_label(_FIELD_GROUP[key], shown.get(key))
    if kind == "vaccine" and "is_free" in shown and (not spec_keys or "is_free" in spec_keys):
        shown["is_free"] = yes_no_label(shown.get("is_free"))
    if kind == "appointment" and (not spec_keys or "category_label" in spec_keys):
        raw = _clean(shown.get("category"))
        if raw:
            shown["category_label"] = display_label("appointment_category", raw)
        elif _ascii_token(_clean(shown.get("category_label"))):
            shown["category_label"] = UNKNOWN
    return shown
