"""生成第二套数据集（data_alt/），用来验证系统换数据后还站得住。

设计原则：

1. **完全确定性**：固定随机种子，任何人重跑都得到同一批行、同一批数字。
2. **期望值由构造过程直接算出**，不经过 `kbqa` 的任何代码：清洗行是先生成干净行、
   再手工追加脏行拼出来的，所以"哪些行会留下、留下后的合计"在生成时就知道。
3. **和旧数据集不共享任何东西**：自己的 `data_alt/pos.db`、自己的
   `knowledge_base_alt/`、自己的 `var_alt/clean.db`，靠 `DATA_DIR` / `KB_DIR` /
   `VAR_DIR` 切过去。

用法（仓库根目录）：

    & "D:\\pyhon\\python.exe" tools\\make_alt_dataset.py          # 生成
    & "D:\\pyhon\\python.exe" tools\\make_alt_dataset.py --check   # 生成后核账

`--check` 会调用 `kbqa.cleaning.build_clean_db` 重建一遍，再用纯 SQL 汇总，
和构造时算出的期望值逐项比对——两边对不上就说明期望值错了，不是服务错了。
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data_alt"
EXPECTED = ROOT / "docs" / "verification" / "alt_expected.json"

SEED = 20260301
START = date(2025, 11, 1)
END = date(2026, 2, 28)
#: 系统的"今天"跟着数据集走：比最后一天晚一天，和主数据集（09-01 对 08-31）同一套关系。
TODAY = "2026-03-01"

STORES = [
    # (store_id, store_name, category, district)
    ("S01", "和风拉面馆", "拉面", "城中"),
    ("S02", "轻食盒子", "轻食", "城西"),
    ("S03", "江户寿司", "日料", "城东"),
    ("S04", "麦香烘焙", "烘焙", "城南"),
]

PRODUCTS = [
    # (product_id, product_name, product_category, unit_price)
    ("P01", "豚骨拉面", "主食", 32.0),
    ("P02", "味噌拉面", "主食", 30.0),
    ("P03", "鸡胸沙拉", "轻食", 26.0),
    ("P04", "牛油果卷", "寿司", 28.0),
    ("P05", "三文鱼刺身", "刺身", 68.0),
    ("P06", "可颂", "烘焙", 12.0),
    ("P07", "冰美式", "饮品", 15.0),
    ("P08", "芝士蛋糕", "甜品", 22.0),
]

PAYMENTS = ["微信", "支付宝", "现金", "会员储值"]

#: 每家店卖哪几样：故意让品类边界清楚，方便核对业态汇总。
STORE_MENU = {
    "S01": ["P01", "P02", "P07"],
    "S02": ["P03", "P04", "P07"],
    "S03": ["P04", "P05", "P07"],
    "S04": ["P06", "P08", "P07"],
}

PRICE = {pid: round(price * 100) for pid, _, _, price in PRODUCTS}
CATEGORY = {sid: cat for sid, _, cat, _ in STORES}
NAME = {sid: name for sid, name, _, _ in STORES}


@dataclass(frozen=True)
class SaleRow:
    order_id: str
    day: date
    store_id: str
    product_id: str
    qty: int
    cents: int
    payment: str

    @property
    def is_refund(self) -> bool:
        return self.cents < 0


def build_rows() -> tuple[list[SaleRow], list[tuple[str, str, str, str, str, str, str]]]:
    """返回（干净行，原始脏行）。脏行是 `(order_id, date, store, product, qty, amount, payment)`。"""
    rng = random.Random(SEED)
    clean: list[SaleRow] = []
    dirty: list[tuple[str, str, str, str, str, str, str]] = []

    cursor = START
    serial = 0
    while cursor <= END:
        for store_id, *_ in STORES:
            for _ in range(rng.randint(2, 5)):
                serial += 1
                order_id = f"ALT{cursor:%Y%m%d}{store_id}{serial:04d}"
                menu = rng.sample(STORE_MENU[store_id], rng.randint(1, 3))
                payment = rng.choice(PAYMENTS)
                for product_id in menu:
                    qty = rng.randint(1, 3)
                    clean.append(
                        SaleRow(
                            order_id=order_id,
                            day=cursor,
                            store_id=store_id,
                            product_id=product_id,
                            qty=qty,
                            cents=PRICE[product_id] * qty,
                            payment=payment,
                        )
                    )
                # 约 3% 的订单有一行退款（同日、同单、金额为负）
                if rng.random() < 0.03:
                    product_id = menu[0]
                    qty = 1
                    clean.append(
                        SaleRow(
                            order_id=order_id,
                            day=cursor,
                            store_id=store_id,
                            product_id=product_id,
                            qty=qty,
                            cents=-PRICE[product_id] * qty,
                            payment=payment,
                        )
                    )
        cursor += timedelta(days=1)

    # -- 脏行：每种剔除原因至少一条，顺序和 cleaning 里的判定顺序一致 -------
    sample = clean[0]
    dirty.extend(
        [
            # 1_unparseable_date ×2
            ("ALTDRT001", "2026-13-40", "S01", "P01", "1", "32.00", "微信"),
            ("ALTDRT002", "", "S01", "P01", "1", "32.00", "微信"),
            # 2_empty_amount ×2（一条空、一条解析不了）
            ("ALTDRT003", "2026-01-15", "S01", "P01", "1", "", "微信"),
            ("ALTDRT004", "2026-01-15", "S01", "P01", "1", "abc", "微信"),
            # 3_qty_le_zero ×2
            ("ALTDRT005", "2026-01-15", "S01", "P01", "0", "32.00", "微信"),
            ("ALTDRT006", "2026-01-15", "S01", "P01", "-2", "32.00", "微信"),
            # 4_store_not_in_stores ×1
            ("ALTDRT007", "2026-01-15", "S09", "P01", "1", "32.00", "微信"),
            # 5_product_not_in_products ×1
            ("ALTDRT008", "2026-01-15", "S01", "P99", "1", "32.00", "微信"),
            # 6_duplicate_row ×1（和第一条干净行完全一致）
            (
                sample.order_id,
                sample.day.isoformat(),
                sample.store_id,
                sample.product_id,
                str(sample.qty),
                f"{sample.cents / 100:.2f}",
                sample.payment,
            ),
            # 7_zero_amount ×3：三种 0 的写法
            ("ALTDRT009", "2026-01-20", "S02", "P03", "1", "0.00", "支付宝"),
            ("ALTDRT010", "2026-01-20", "S02", "P03", "1", "¥0.00", "支付宝"),
            ("ALTDRT011", "2026-01-20", "S02", "P03", "1", "0", "支付宝"),
        ]
    )
    return clean, dirty


def format_date(day: date) -> str:
    """三种格式轮流用：ISO、斜杠、日在前（旧 POS 导出）。"""
    if day.day % 7 == 0:
        return f"{day.day:02d}-{day.month:02d}-{day.year}"
    if day.day % 5 == 0:
        return f"{day.year}/{day.month}/{day.day}"
    return day.isoformat()


def format_amount(cents: int) -> str:
    text = f"{cents / 100:.2f}"
    if cents < 0:
        # 负数是退款行，统一写数字，不额外加符号以外的装饰
        return text
    if abs(cents) % 400 == 0:
        return f"¥{text}"
    if abs(cents) % 900 == 0:
        return f" {text} "
    return text


def write_csvs(clean: list[SaleRow], dirty: list[tuple]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with (DATA_DIR / "stores.csv").open("w", encoding="utf-8", newline="") as handle:
        handle.write("store_id,store_name,category,district\n")
        for row in STORES:
            handle.write(",".join(row) + "\n")
    with (DATA_DIR / "products.csv").open("w", encoding="utf-8", newline="") as handle:
        handle.write("product_id,product_name,product_category,unit_price\n")
        for pid, name, cat, price in PRODUCTS:
            handle.write(f"{pid},{name},{cat},{price:.1f}\n")
    with (DATA_DIR / "sales.csv").open("w", encoding="utf-8", newline="") as handle:
        handle.write("order_id,date,store_id,product_id,qty,amount,payment\n")
        for row in clean:
            handle.write(
                f"{row.order_id},{format_date(row.day)},{row.store_id},{row.product_id},"
                f"{row.qty},{format_amount(row.cents)},{row.payment}\n"
            )
        for row in dirty:
            escaped = [field.replace(",", " ") for field in row]
            handle.write(",".join(escaped) + "\n")


def write_sqlite(clean: list[SaleRow], dirty: list[tuple]) -> None:
    path = DATA_DIR / "pos.db"
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE stores (store_id TEXT PRIMARY KEY, store_name TEXT,
                                 category TEXT, district TEXT);
            CREATE TABLE products (product_id TEXT PRIMARY KEY, product_name TEXT,
                                   product_category TEXT, unit_price REAL);
            CREATE TABLE sales (order_id TEXT, date TEXT, store_id TEXT, product_id TEXT,
                                qty TEXT, amount TEXT, payment TEXT);
            """
        )
        conn.executemany("INSERT INTO stores VALUES (?,?,?,?)", STORES)
        conn.executemany("INSERT INTO products VALUES (?,?,?,?)", PRODUCTS)
        rows = [
            (
                row.order_id,
                format_date(row.day),
                row.store_id,
                row.product_id,
                str(row.qty),
                format_amount(row.cents),
                row.payment,
            )
            for row in clean
        ]
        conn.executemany("INSERT INTO sales VALUES (?,?,?,?,?,?,?)", rows + dirty)
        conn.commit()
    finally:
        conn.close()


def round2(cents: int, orders: int) -> float | None:
    if not orders:
        return None
    return float(
        (Decimal(cents) / 100 / orders).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    )


def aggregate(clean: list[SaleRow], dirty: list[tuple]) -> dict:
    months: dict[str, dict] = defaultdict(
        lambda: {"net_cents": 0, "refund_cents": 0, "orders": set(), "qty": 0}
    )
    stores: dict[str, dict[str, dict]] = defaultdict(
        lambda: defaultdict(lambda: {"net_cents": 0, "refund_cents": 0, "orders": set(), "qty": 0})
    )
    products: dict[str, dict[str, dict]] = defaultdict(
        lambda: defaultdict(lambda: {"net_cents": 0, "qty": 0, "refund_cents": 0, "orders": set()})
    )
    categories: dict[str, dict] = defaultdict(lambda: {"net_cents": 0, "orders": set()})
    days: dict[str, dict] = defaultdict(lambda: {"net_cents": 0, "orders": set()})

    for row in clean:
        month = f"{row.day:%Y-%m}"
        for bucket in (months[month], stores[month][row.store_id]):
            bucket["net_cents"] += row.cents
            if row.is_refund:
                bucket["refund_cents"] += -row.cents
                bucket["qty"] -= row.qty
            else:
                bucket["qty"] += row.qty
                bucket["orders"].add(row.order_id)
        days[row.day.isoformat()]["net_cents"] += row.cents
        if not row.is_refund:
            days[row.day.isoformat()]["orders"].add(row.order_id)
        item = products[month][row.product_id]
        item["net_cents"] += row.cents
        item["qty"] += -row.qty if row.is_refund else row.qty
        if row.is_refund:
            item["refund_cents"] += -row.cents
        else:
            item["orders"].add(row.order_id)
        categories[CATEGORY[row.store_id]]["net_cents"] += row.cents
        if not row.is_refund:
            categories[CATEGORY[row.store_id]]["orders"].add(row.order_id)

    total_net = sum(month["net_cents"] for month in months.values())

    def metrics(bucket: dict) -> dict:
        orders = len(bucket["orders"])
        return {
            "net_revenue": bucket["net_cents"] / 100,
            "refund_amount": bucket["refund_cents"] / 100,
            "orders": orders,
            "aov": round2(bucket["net_cents"], orders),
            "qty": bucket["qty"],
        }

    payload = {
        "period": {"start": START.isoformat(), "end": END.isoformat(), "today": TODAY},
        "cleaning": {
            "raw_rows": len(clean) + len(dirty),
            "kept_rows": len(clean),
            "kept_sales_rows": sum(1 for row in clean if not row.is_refund),
            "kept_refund_rows": sum(1 for row in clean if row.is_refund),
            "removed": {
                "1_unparseable_date": 2,
                "2_empty_amount": 2,
                "3_qty_le_zero": 2,
                "4_store_not_in_stores": 1,
                "5_product_not_in_products": 1,
                "6_duplicate_row": 1,
                "7_zero_amount": 3,
                "note_unparseable_amount": 1,
            },
        },
        "months": {month: metrics(bucket) for month, bucket in sorted(months.items())},
        "stores": {
            month: {
                store_id: metrics(bucket)
                for store_id, bucket in sorted(by_store.items())
            }
            for month, by_store in sorted(stores.items())
        },
        "products": {
            month: sorted(
                (
                    {
                        "product_id": pid,
                        "net_revenue": bucket["net_cents"] / 100,
                        "refund_amount": bucket["refund_cents"] / 100,
                        "qty": bucket["qty"],
                        "orders": len(bucket["orders"]),
                    }
                    for pid, bucket in by_product.items()
                ),
                key=lambda item: (-item["net_revenue"], item["product_id"]),
            )
            for month, by_product in sorted(products.items())
        },
        "categories": {
            category: {
                "net_revenue": bucket["net_cents"] / 100,
                "orders": len(bucket["orders"]),
                "share": round(bucket["net_cents"] / total_net * 100, 2) if total_net else 0.0,
            }
            for category, bucket in sorted(categories.items())
        },
        "daily": {
            day: {"net_revenue": bucket["net_cents"] / 100, "orders": len(bucket["orders"])}
            for day, bucket in sorted(days.items())
        },
    }
    return payload


def verify(expected: dict) -> int:
    """用 kbqa 的真实清洗 + 纯 SQL 重算，和构造时的期望值对账。"""
    sys.path.insert(0, str(ROOT / "starter"))
    from kbqa.cleaning import build_clean_db

    var_dir = ROOT / "var_alt"
    var_dir.mkdir(parents=True, exist_ok=True)
    clean_db = var_dir / "clean.db"
    report = build_clean_db(DATA_DIR / "pos.db", clean_db)
    problems: list[str] = []

    if report.as_dict() != expected["cleaning"]:
        problems.append(f"清洗台账不一致：{report.as_dict()} != {expected['cleaning']}")

    conn = sqlite3.connect(clean_db)
    try:
        rows = conn.execute(
            """
            SELECT substr(date, 1, 7),
                   COALESCE(SUM(amount_cents), 0),
                   COALESCE(SUM(CASE WHEN is_refund = 1 THEN -amount_cents ELSE 0 END), 0),
                   COUNT(DISTINCT CASE WHEN is_refund = 0 THEN order_id END),
                   COALESCE(SUM(CASE WHEN is_refund = 1 THEN -qty ELSE qty END), 0)
            FROM sales_clean WHERE amount_cents != 0 GROUP BY 1
            """
        ).fetchall()
    finally:
        conn.close()

    for month, net, refund, orders, qty in rows:
        want = expected["months"].get(month)
        if want is None:
            problems.append(f"SQL 里多出月份 {month}")
            continue
        if (net / 100, refund / 100, orders, qty) != (
            want["net_revenue"],
            want["refund_amount"],
            want["orders"],
            want["qty"],
        ):
            problems.append(
                f"{month}: SQL=({net / 100},{refund / 100},{orders},{qty}) "
                f"期望=({want['net_revenue']},{want['refund_amount']},{want['orders']},{want['qty']})"
            )

    for month, want in expected["months"].items():
        got = next((row for row in rows if row[0] == month), None)
        if got is None:
            problems.append(f"SQL 里缺月份 {month}")

    if problems:
        print("核账失败：")
        for item in problems:
            print("  -", item)
        return 1
    print(f"核账通过：{len(rows)} 个月、{expected['cleaning']['kept_rows']} 行与期望值完全一致")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="生成后用清洗代码 + SQL 核账")
    args = parser.parse_args()

    clean, dirty = build_rows()
    write_csvs(clean, dirty)
    write_sqlite(clean, dirty)
    expected = aggregate(clean, dirty)
    EXPECTED.parent.mkdir(parents=True, exist_ok=True)
    EXPECTED.write_text(json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"data_alt/pos.db：干净行 {len(clean)}，脏行 {len(dirty)}，合计 {len(clean) + len(dirty)}")
    for month, metrics in expected["months"].items():
        print(
            f"  {month}  net={metrics['net_revenue']:.2f}  refund={metrics['refund_amount']:.2f}  "
            f"orders={metrics['orders']}  aov={metrics['aov']}  qty={metrics['qty']}"
        )
    print(f"期望值写入 {EXPECTED.relative_to(ROOT)}")

    if args.check:
        return verify(expected)
    return 0


if __name__ == "__main__":
    sys.exit(main())
