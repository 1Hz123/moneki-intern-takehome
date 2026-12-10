"""把工具结果写成中文句子。回答里的数字都在这里成形。"""

from __future__ import annotations

from datetime import date

METRIC_LABELS = {
    "net_revenue": "净营业额",
    "refund_amount": "退款金额",
    "orders": "有效订单数",
    "aov": "客单价",
    "qty": "销量",
}
MONEY_METRICS = {"net_revenue", "refund_amount", "aov"}


def money(value: float | None) -> str:
    return "—" if value is None else f"{float(value):.2f}"


def count(value: float | None) -> str:
    return "—" if value is None else f"{round(float(value))}"


def percent(value: float | None) -> str:
    return "—" if value is None else "%.2f%%" % (float(value) * 100)


def metric_value(metric: str, result: dict) -> str:
    value = result.get(metric)
    if metric in MONEY_METRICS:
        return money(value) + " 元"
    return count(value) + (" 件" if metric == "qty" else " 单" if metric == "orders" else "")


def window_label(start: str, end: str) -> str:
    if start == end:
        return start
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first.day == 1 and (last + __import__("datetime").timedelta(days=1)).day == 1 and first.month == last.month:
        return f"{first.year} 年 {first.month} 月"
    return f"{start} 至 {end}"


def scope_label(window: tuple[str, str], store: str = "", product: str = "") -> str:
    parts = [window_label(*window)]
    parts.append(store or "全部门店")
    if product:
        parts.append(product)
    return "".join(f"（{part}）" if index else part for index, part in enumerate(parts))


def describe_metrics(result: dict, scope: str, metric: str = "net_revenue") -> str:
    """一句话说清一个区间的全部关键指标，被问到的那个指标放在最前面。"""
    order = [metric] + [key for key in ("net_revenue", "orders", "aov", "qty", "refund_amount") if key != metric]
    pieces = []
    for key in order:
        if result.get(key) is None and key == "aov":
            pieces.append("客单价无（区间内没有有效订单）")
            continue
        pieces.append(f"{METRIC_LABELS[key]} {metric_value(key, result)}")
    return "{}：{}。".format(scope, "，".join(pieces))


def describe_compare(compare: dict, metric: str, scope_a: str, scope_b: str) -> str:
    first, second = compare["period_a"], compare["period_b"]
    delta = compare["delta"][metric]
    label = METRIC_LABELS[metric]
    if delta["delta"] is None:
        return f"{scope_a} 与 {scope_b} 的{label}无法比较，其中一个区间没有有效订单。"
    unit = " 元" if metric in MONEY_METRICS else ""
    return (
        "{}的{}为 {}，{}为 {}，{}了 {}{}（{}）。".format(
            scope_b,
            label,
            metric_value(metric, second),
            scope_a,
            metric_value(metric, first),
            delta["direction"],
            abs(delta["delta"]) if metric not in MONEY_METRICS else money(abs(delta["delta"])),
            unit,
            ("{:+.2f}%".format(delta["pct"])) if delta["pct"] is not None else "无法计算百分比",
        )
    )


def describe_payment(result: dict, scope: str, focus: str = "") -> str:
    payments = result.get("payments") or {}
    if not payments:
        return f"{scope}：区间内没有任何订单。"
    ordered = sorted(payments.items(), key=lambda item: item[1]["orders"], reverse=True)
    if focus and focus in payments:
        ordered = [(focus, payments[focus])] + [item for item in ordered if item[0] != focus]
    pieces = [
        "{} {} 单、占订单数的 {}、金额 {} 元".format(name, count(data["orders"]), percent(data["share_orders"]), money(data["net_revenue"]))
        for name, data in ordered
    ]
    return "{} 共 {} 单，其中{}。".format(scope, count(result.get("total_orders")), "；".join(pieces))


_RANK_LABELS = {"net_revenue": "净营业额", "qty": "销量", "refund_amount": "退款金额"}


def _top_piece(item: dict, rank_by: str) -> str:
    name = "{}（{}）".format(item["product_name"], item["product_id"])
    if rank_by == "qty":
        return "{}销量 {} 件".format(name, count(item["qty"]))
    if rank_by == "refund_amount":
        return "{}退款 {} 元（退款 {} 件）".format(
            name, money(item["refund_amount"]), count(item["refund_qty"])
        )
    return "{}净营业额 {} 元、销量 {} 件".format(
        name, money(item["net_revenue"]), count(item["qty"])
    )


def describe_top(result: dict, scope: str, limit: int = 3, rank_by: str = "net_revenue") -> str:
    items = result.get("products") or []
    label = _RANK_LABELS.get(rank_by, "净营业额")
    if not items:
        return f"{scope}：区间内没有销售记录。"
    pieces = [_top_piece(item, rank_by) for item in items[:limit]]
    return "{} {}最高的是{}。".format(scope, label, "；".join(pieces))


def describe_category_one(result: dict, category: str, scope: str) -> str:
    """问的是某一个业态（“轻食类门店多少”）：只给那一类，别把五类都倒出来。"""
    items = result.get("categories") or []
    total = sum(float(item.get("net_revenue") or 0) for item in items)
    for item in items:
        if item.get("category") == category:
            share = float(item["net_revenue"]) / total if total else None
            return "{} {}门店（{}）净营业额 {} 元，占全部门店的 {}；退款 {} 元、{} 单、销量 {} 件。".format(
                scope,
                category,
                "、".join(item.get("stores") or []),
                money(item["net_revenue"]),
                percent(share),
                money(item["refund_amount"]),
                count(item["orders"]),
                count(item["qty"]),
            )
    return f"{scope}：没有「{category}」这一类门店。"


def describe_by_store(result: dict, scope: str, limit: int = 5) -> str:
    stores = result.get("stores") or []
    if not stores:
        return f"{scope}：区间内没有销售记录。"
    pieces = [
        "{} {} 净营业额 {} 元".format(store["store_id"], store.get("store_name", ""), money(store["net_revenue"]))
        for store in stores[:limit]
    ]
    top = stores[0]
    return "{} 净营业额最高的是 {} {}，为 {} 元；各店依次为：{}。".format(
        scope,
        top["store_id"],
        top.get("store_name", ""),
        money(top["net_revenue"]),
        "，".join(pieces),
    )


def describe_category(result: dict, scope: str) -> str:
    items = result.get("categories") or []
    if not items:
        return f"{scope}：区间内没有销售记录。"
    top = items[0]
    pieces = [
        "{}（{}）{} 元".format(item["category"], "、".join(item["stores"]), money(item["net_revenue"]))
        for item in items
    ]
    return "{} 净营业额最高的门店品类是{}，{} 元；各品类依次为：{}。".format(
        scope,
        top["category"],
        money(top["net_revenue"]),
        "，".join(pieces),
    )


def describe_daily(result: dict, scope: str, limit: int = 7) -> str:
    days = result.get("days") or []
    shown = days[:limit]
    pieces = [f"{day['date']} {money(day['net_revenue'])} 元" for day in shown]
    tail = f"（共 {len(days)} 天，只列前 {len(shown)} 天）" if len(days) > len(shown) else ""
    return f"{scope} 每日净营业额：{'，'.join(pieces)}。{tail}"
