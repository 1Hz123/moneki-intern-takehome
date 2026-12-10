"""第二轮进阶问题的复现用例（先红后绿）。

三类问题各用一份自己构造的数据/知识库复现，不依赖公开题库里的数字与文档：

1. 金额为 0 的明细既不是销售行也不是退款行；
2. `doc_id` 取文件名开头的编号，而不是 YAML 头；
3. 问“某段时间”的规定时，要按当时的生效日期选版本。

运行：`.venv\\Scripts\\python.exe -m pytest tests/test_round2.py -q`
"""

from __future__ import annotations

import sqlite3
from datetime import date
from types import SimpleNamespace

from kbqa.cleaning import build_clean_db
from kbqa.index import build_index
from kbqa.loader import load_knowledge_base
from kbqa.retriever import Retriever
from kbqa.service import Service
from kbqa.tools import DataTools

TODAY = date(2026, 9, 1)

_SOURCE_SCHEMA = """
CREATE TABLE stores (store_id TEXT, store_name TEXT, category TEXT, district TEXT);
CREATE TABLE products (product_id TEXT, product_name TEXT, product_category TEXT, unit_price REAL);
CREATE TABLE sales (
    order_id TEXT, date TEXT, store_id TEXT, product_id TEXT,
    qty TEXT, amount TEXT, payment TEXT
);
"""


def _write_source_db(path, sales_rows) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(_SOURCE_SCHEMA)
        conn.executemany(
            "INSERT INTO stores VALUES (?,?,?,?)",
            [("S01", "Test Store", "poke", "north")],
        )
        conn.executemany(
            "INSERT INTO products VALUES (?,?,?,?)",
            [("P01", "Test Bowl", "poke", 10.0), ("P02", "Test Tea", "drink", 5.0)],
        )
        conn.executemany("INSERT INTO sales VALUES (?,?,?,?,?,?,?)", sales_rows)
        conn.commit()
    finally:
        conn.close()


# -- 1. 金额为 0 的明细 -------------------------------------------------------


def test_zero_amount_rows_are_neither_sales_nor_refunds(tmp_path):
    source = tmp_path / "pos.db"
    _write_source_db(
        source,
        [
            # 三种 0 元写法：0.00、¥0.00、0；它们都不是销售行（amount > 0）
            # 也不是退款行（amount < 0）。
            ("ORD1", "2026-06-20", "S01", "P01", "1", "0.00", "现金"),
            ("ORD2", "2026-06-20", "S01", "P01", "2", "¥0.00", "现金"),
            ("ORD3", "2026-06-20", "S01", "P01", "1", "0", "现金"),
            # 同一区间里再放一笔正常销售和一笔退款，确认不影响正常口径。
            ("ORD4", "2026-06-21", "S01", "P01", "1", "10.00", "现金"),
            ("ORD5", "2026-06-21", "S01", "P01", "1", "-5.00", "现金"),
        ],
    )
    clean = tmp_path / "clean.db"
    report = build_clean_db(source, clean)

    assert report.kept_rows == 2
    assert report.kept_sales_rows == 1
    assert report.kept_refund_rows == 1
    assert report.removed["7_zero_amount"] == 3

    tools = DataTools(clean)
    assert tools.valid_sales_rows() == 2

    summary = tools.query_metrics("2026-06-01", "2026-06-30")
    assert summary["net_revenue"] == 5.0
    assert summary["refund_amount"] == 5.0
    assert summary["orders"] == 1
    assert summary["qty"] == 0
    assert summary["aov"] == 5.0

    days = tools.daily_metrics("2026-06-20", "2026-06-21")["days"]
    assert days[0] == {
        "date": "2026-06-20",
        "net_revenue": 0.0,
        "orders": 0,
        "aov": None,
    }
    assert days[1] == {
        "date": "2026-06-21",
        "net_revenue": 5.0,
        "orders": 1,
        "aov": 5.0,
    }


def test_metrics_ignore_zero_rows_even_in_a_stale_clean_db(tmp_path):
    """旧 clean.db 里可能残留 0 元行；查询侧也要挡掉，不能只靠重建。"""
    source = tmp_path / "pos.db"
    _write_source_db(
        source, [("ORD1", "2026-06-20", "S01", "P01", "1", "10.00", "现金")]
    )
    clean = tmp_path / "clean.db"
    build_clean_db(source, clean)

    conn = sqlite3.connect(clean)
    try:
        conn.execute(
            "INSERT INTO sales_clean VALUES (?,?,?,?,?,?,?,?)",
            ("ORDBAD", "2026-06-21", "S01", "P01", 3, 0, "现金", 0),
        )
        conn.commit()
    finally:
        conn.close()

    tools = DataTools(clean)
    assert tools.valid_sales_rows() == 1
    assert tools.query_metrics("2026-06-01", "2026-06-30")["orders"] == 1
    assert tools.daily_metrics("2026-06-21", "2026-06-21")["days"][0]["aov"] is None


# -- 2. doc_id 取文件名 -------------------------------------------------------


def _write_doc(
    root,
    filename: str,
    body: str,
    *,
    front_id: str,
    title: str = "通知",
    effective: str = "2026-01-01",
    status: str = "现行",
    superseded: str = "",
) -> None:
    lines = [
        "---",
        "doc_id: %s" % front_id,
        "title: %s" % title,
        "type: 政策",
        "status: %s" % status,
        "effective_from: %s" % effective,
    ]
    if superseded:
        lines.append("superseded_by: %s" % superseded)
    lines.extend(["---", "", "# %s" % title, "", body, ""])
    (root / filename).write_text("\n".join(lines), encoding="utf-8")


def test_doc_id_comes_from_filename_not_front_matter(tmp_path):
    _write_doc(
        tmp_path,
        "KB-074_营业时间调整通知.md",
        "门店本周五提前一小时闭店，请提前告知顾客。",
        front_id="KB-047",
        title="营业时间调整通知",
    )

    documents, warnings = load_knowledge_base(tmp_path)
    assert [document.doc_id for document in documents] == ["KB-074"]
    assert any("KB-047" in warning and "KB-074" in warning for warning in warnings)

    index = build_index(tmp_path)
    assert "KB-074" in index.docs_meta
    assert "KB-047" not in index.docs_meta

    retriever = Retriever(index, TODAY)
    result = retriever.search("营业时间调整", top_k=1)
    assert result.hits[0].doc_id == "KB-074"


# -- 3. 按当时生效日期选版本 --------------------------------------------------


def _service_with(index) -> Service:
    service = Service.__new__(Service)
    service.settings = SimpleNamespace(today=TODAY)
    service.index = index
    service.retriever = Retriever(index, TODAY)
    return service


def _retrieved_docs(service: Service, query: str, top_k: int = 5) -> list[str]:
    return [item["doc_id"] for item in Service.retrieve(service, query, top_k)["results"]]


def test_retrieve_versions_by_effective_date(tmp_path):
    _write_doc(
        tmp_path,
        "KB-500_退款政策_v1.md",
        "外卖订单在购买后 7 天内可以申请退款。",
        front_id="KB-500",
        title="退款政策 v1",
        effective="2025-10-01",
        status="已废止",
        superseded="KB-501",
    )
    _write_doc(
        tmp_path,
        "KB-501_退款政策_v2.md",
        "外卖订单在送达后 24 小时内可以申请退款。",
        front_id="KB-501",
        title="退款政策 v2",
        effective="2026-06-15",
    )

    service = _service_with(build_index(tmp_path))

    may = _retrieved_docs(service, "2026年5月的时候外卖订单的退款期限是多久")
    assert "KB-500" in may
    assert "KB-501" not in may

    july = _retrieved_docs(service, "2026年7月的时候外卖订单的退款期限是多久")
    assert "KB-501" in july
    assert "KB-500" not in july

    # 同时出现“以前”和明确日期时，以日期为准，不能把全部版本都放进来。
    may_old_wording = _retrieved_docs(
        service, "以前 2026年5月的时候外卖订单的退款期限是多久"
    )
    assert "KB-500" in may_old_wording
    assert "KB-501" not in may_old_wording

    # 没有时间词时仍然只看现行版本。
    now = _retrieved_docs(service, "外卖订单的退款期限是多久")
    assert "KB-501" in now
    assert "KB-500" not in now


def test_three_versions_all_point_to_latest(tmp_path):
    _write_doc(
        tmp_path,
        "KB-510_退款政策_v1.md",
        "外卖订单在购买后 7 天内可以申请退款。",
        front_id="KB-510",
        title="退款政策 v1",
        effective="2025-10-01",
        status="已废止",
        superseded="KB-512",
    )
    _write_doc(
        tmp_path,
        "KB-511_退款政策_v2.md",
        "外卖订单在送达后 24 小时内可以申请退款。",
        front_id="KB-511",
        title="退款政策 v2",
        effective="2026-06-15",
        status="已废止",
        superseded="KB-512",
    )
    _write_doc(
        tmp_path,
        "KB-512_退款政策_v3.md",
        "外卖订单在送达后 48 小时内可以申请退款。",
        front_id="KB-512",
        title="退款政策 v3",
        effective="2026-08-01",
    )

    service = _service_with(build_index(tmp_path))

    may = _retrieved_docs(service, "2026年5月的时候外卖订单的退款期限是多久")
    assert "KB-510" in may
    assert "KB-511" not in may and "KB-512" not in may

    july = _retrieved_docs(service, "2026年7月的时候外卖订单的退款期限是多久")
    assert "KB-511" in july
    assert "KB-510" not in july and "KB-512" not in july

    september = _retrieved_docs(service, "2026年9月1日的时候外卖订单的退款期限是多久")
    assert "KB-512" in september
    assert "KB-510" not in september and "KB-511" not in september


def test_status_only_deprecation_uses_body_reference(tmp_path):
    _write_doc(
        tmp_path,
        "KB-520_退款政策_v1.md",
        "外卖订单在购买后 7 天内可以申请退款。现行版本见 KB-521。",
        front_id="KB-520",
        title="退款政策 v1",
        effective="2025-10-01",
        status="已废止",
    )
    _write_doc(
        tmp_path,
        "KB-521_退款政策_v2.md",
        "外卖订单在送达后 48 小时内可以申请退款。",
        front_id="KB-521",
        title="退款政策 v2",
        effective="2026-08-01",
    )

    service = _service_with(build_index(tmp_path))

    july = _retrieved_docs(service, "2026年7月的时候外卖订单的退款期限是多久")
    assert "KB-520" in july
    assert "KB-521" not in july

    now = _retrieved_docs(service, "现在外卖订单的退款期限是多久")
    assert "KB-521" in now
    assert "KB-520" not in now
