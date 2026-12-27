"""Display-only valuation assumptions; never rewrite observed gifts or prices."""

from decimal import Decimal, InvalidOperation
import re

DEFAULT_VALUATION = {
    "diamonds_per_yuan": "10",
    "platform_fee_percent": "50",
    "effective_tax_percent": None,
}


def normalize_valuation(values):
    result = {}
    labels = {
        "diamonds_per_yuan": "每元对应钻石数",
        "platform_fee_percent": "平台扣除比例",
        "effective_tax_percent": "有效税率",
    }
    for key, label in labels.items():
        raw = values.get(key)
        if key == "effective_tax_percent" and raw is None:
            result[key] = None
            continue
        if not isinstance(raw, str) or not re.fullmatch(
            r"\d{1,7}(?:\.\d{1,4})?", raw.strip()
        ):
            raise ValueError(f"{label}需要填写最多4位小数的非负数字")
        try:
            value = Decimal(raw.strip())
        except InvalidOperation:
            raise ValueError(f"{label}无效") from None
        maximum = Decimal("1000000") if key == "diamonds_per_yuan" else Decimal("100")
        if value > maximum or (key == "diamonds_per_yuan" and value <= 0):
            raise ValueError(f"{label}超出允许范围")
        result[key] = format(value.normalize(), "f")
    return result


def valuation_settings(db):
    saved = db.setting("valuation", {})
    if not isinstance(saved, dict):
        return dict(DEFAULT_VALUATION)
    try:
        return normalize_valuation({**DEFAULT_VALUATION, **saved})
    except ValueError:
        return dict(DEFAULT_VALUATION)
