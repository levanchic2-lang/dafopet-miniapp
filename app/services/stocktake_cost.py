"""盘点差异成本汇总。

成本口径与库存列表、入库回写一致：使用 InventoryItem.cost_price
（目录进价 / 最新进价）。盘点明细不另存成本快照，汇总按当前目录进价即时计算。
数量一律取盘点明细上保存的账面数 system_qty 与实盘数 actual_qty，
与页面差异列 actual_qty - system_qty 对齐，不用今天的实时库存重算。

未录入实盘（actual_qty 为 NULL）的品目不计入汇总，避免把未盘当成实盘 0 而虚增盘亏。

账面总成本、实盘总成本按数量乘成本的代数和如实显示，负账面数量不改成 0。
差异率分母改为已录入品目上 |账面数量| × 成本价 之和，避免负库存把分母抵小或变号。
账面数量均不为负时，该分母等于账面总成本。
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping


def _as_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def item_cost_price(item_id: Any, cost_by_item_id: Mapping[Any, Any] | None) -> float:
    """取品目目录进价；缺失、空值按 0。"""
    if not cost_by_item_id or item_id is None:
        return 0.0
    return _as_float(cost_by_item_id.get(item_id), 0.0)


def summarize_stocktake_cost(
    items: Iterable[Any],
    cost_by_item_id: Mapping[Any, Any] | None = None,
) -> dict[str, Any]:
    """按已录入实盘的品目汇总账面/实盘/盘盈/盘亏成本。

    差异数量与页面展示一致：actual_qty - system_qty。
    """
    book_cost = 0.0
    actual_cost = 0.0
    surplus_cost = 0.0
    shortage_cost = 0.0
    rate_base = 0.0
    counted_count = 0
    uncounted_count = 0
    total_count = 0
    has_negative_book_qty = False

    for si in items:
        total_count += 1
        actual_qty = getattr(si, "actual_qty", None)
        if actual_qty is None:
            uncounted_count += 1
            continue
        counted_count += 1
        system_qty = _as_float(getattr(si, "system_qty", 0.0), 0.0)
        actual_qty = _as_float(actual_qty, 0.0)
        cost = item_cost_price(getattr(si, "item_id", None), cost_by_item_id)
        book_cost += system_qty * cost
        actual_cost += actual_qty * cost
        rate_base += abs(system_qty) * cost
        if system_qty < 0:
            has_negative_book_qty = True
        diff_qty = actual_qty - system_qty
        if diff_qty > 0:
            surplus_cost += diff_qty * cost
        elif diff_qty < 0:
            shortage_cost += (-diff_qty) * cost

    net_cost = surplus_cost - shortage_cost
    abs_cost = surplus_cost + shortage_cost
    rates_computable = abs(rate_base) > 1e-12
    net_rate = (net_cost / rate_base) if rates_computable else None
    abs_rate = (abs_cost / rate_base) if rates_computable else None

    if net_cost > 1e-12:
        net_label = "盈"
    elif net_cost < -1e-12:
        net_label = "亏"
    else:
        net_label = "持平"

    return {
        "book_cost": book_cost,
        "actual_cost": actual_cost,
        "surplus_cost": surplus_cost,
        "shortage_cost": shortage_cost,
        "net_cost": net_cost,
        "abs_cost": abs_cost,
        "net_rate": net_rate,
        "abs_rate": abs_rate,
        "rate_base": rate_base,
        "rates_computable": rates_computable,
        "has_negative_book_qty": has_negative_book_qty,
        "net_label": net_label,
        "counted_count": counted_count,
        "uncounted_count": uncounted_count,
        "total_count": total_count,
        "scope_note": (
            f"仅统计已录入实盘的 {counted_count} 个品目"
            + (f"；未录入 {uncounted_count} 个不计入，避免把未盘当成盘亏" if uncounted_count else "")
        ),
        "negative_book_note": (
            "差异率按账面数量的绝对值对应成本计算，避免负库存把账面总成本抵小。"
            if has_negative_book_qty else ""
        ),
    }


def format_money(value: Any) -> str:
    return f"{_as_float(value, 0.0):.2f}"


def format_rate(rate: Any) -> str:
    if rate is None:
        return "—"
    try:
        return f"{float(rate) * 100:.2f}%"
    except (TypeError, ValueError):
        return "—"


def format_net_cost(summary: Mapping[str, Any]) -> str:
    net = _as_float(summary.get("net_cost"), 0.0)
    label = summary.get("net_label") or "持平"
    if label == "盈":
        return f"+{net:.2f} 盈"
    if label == "亏":
        return f"-{abs(net):.2f} 亏"
    return "0.00 持平"
