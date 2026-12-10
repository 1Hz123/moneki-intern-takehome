"""回归测试：每一条对应 DEBUG_LOG.md 里的一个缺陷，修复前必须是红的。"""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from kbqa.answerer import Answerer
from kbqa.cleaning import build_clean_db, clean_rows
from kbqa.entities import Catalog
from kbqa.index import build_index, content_key, load_index
from kbqa.loader import load_knowledge_base
from kbqa.planner import Planner
from kbqa.retriever import Retriever
from kbqa.service import Service
from kbqa.tokenizer import tokenize
from kbqa.tools import DataTools

#: 仓库根目录：`starter/tests/` 往上两层。
ROOT = Path(__file__).resolve().parents[2]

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


def _row(order_id, day, store, product, qty, amount, payment="现金"):
    return {
        "order_id": order_id,
        "date": day,
        "store_id": store,
        "product_id": product,
        "qty": qty,
        "amount": amount,
        "payment": payment,
    }


# -- 1. 清洗：多行订单不能被当成重复行 ---------------------------------------


def test_cleaning_keeps_multiline_order_and_drops_exact_duplicates():
    rows = [
        _row("ORD1", "2026-06-01", " s01 ", "p01", "2", "¥10.00"),
        _row("ORD1", "2026-06-01", "S01", "P02", "1", "5.00"),
        # 七个字段完全一致，只留一条。
        _row("ORD1", "2026-06-01", "S01", "P02", "1", "5.00"),
    ]
    kept, report = clean_rows(rows, {"S01"}, {"P01", "P02"})
    assert len(kept) == 2
    assert report.removed["6_duplicate_row"] == 1


# -- 2. 指标口径：退款计入净营业额、订单按 order_id 去重、销量可减 -----------


def test_metrics_summary_matches_kb001(tmp_path):
    source = tmp_path / "pos.db"
    _write_source_db(
        source,
        [
            ("ORD1", "2026-06-01", "S01", "P01", "2", "10.00", "现金"),
            ("ORD1", "2026-06-01", "S01", "P02", "1", "5.00", "现金"),
            # 小写、带空格的编号是可恢复写法，必须留下。
            ("ORD2", "2026-06-02", "s01", "p01", "1", "10.00", "现金"),
            # 退款行：金额为负、数量为正，按退款行自己的日期归属。
            ("ORD3", "2026-06-02", "S01", "P01", "1", "-4.00", "现金"),
        ],
    )
    clean = tmp_path / "clean.db"
    build_clean_db(source, clean)

    metrics = DataTools(clean).query_metrics("2026-06-01", "2026-06-30")

    assert metrics["net_revenue"] == 21.0      # 10 + 5 + 10 - 4
    assert metrics["refund_amount"] == 4.0
    assert metrics["orders"] == 2              # ORD1 两行算 1 单，退款不算单
    assert metrics["qty"] == 3                 # 2 + 1 + 1 - 1
    assert metrics["aov"] == 10.5              # 21 / 2


def test_metrics_empty_range_returns_zero_and_null_aov(tmp_path):
    source = tmp_path / "pos.db"
    _write_source_db(source, [("ORD1", "2026-06-01", "S01", "P01", "1", "10.00", "现金")])
    clean = tmp_path / "clean.db"
    build_clean_db(source, clean)

    metrics = DataTools(clean).query_metrics("2026-09-01", "2026-09-30")
    assert metrics["net_revenue"] == 0
    assert metrics["orders"] == 0
    assert metrics["qty"] == 0
    assert metrics["aov"] is None


# -- 3. 健康检查：只数真正进入索引的文档 -------------------------------------


def test_health_counts_indexed_documents_not_files(tmp_path):
    (tmp_path / "KB-001.md").write_text("# 手册\n正文", encoding="utf-8")
    (tmp_path / "KB-002.md").write_text("# 制度\n正文", encoding="utf-8")
    (tmp_path / "README.md").write_text("不是文档", encoding="utf-8")

    service = Service.__new__(Service)
    service.settings = SimpleNamespace(
        llm_mode="mock", today=date(2026, 9, 1), kb_dir=tmp_path
    )
    service.tools = SimpleNamespace(cleaning_report=dict, valid_sales_rows=lambda: 3)
    service.index = SimpleNamespace(
        docs_meta={"KB-001": {}, "KB-002": {}},
        chunks=[object(), object(), object()],
        key="0123456789ab",
        warnings=[],
    )
    service.data_period = {"start": "2026-05-01", "end": "2026-08-31"}

    health = Service.health(service)
    assert health["kb_docs"] == 2        # 目录里有 3 个文件，但 README 不算文档
    assert health["kb_chunks"] == 3
    assert health["valid_sales_rows"] == 3


# -- 4. 知识库加载：md / txt / html 三种格式都要进索引 ------------------------


def test_loader_reads_txt_and_html_documents(tmp_path):
    (tmp_path / "KB-001_manual.md").write_text("# 手册\n正文", encoding="utf-8")
    (tmp_path / "KB-062_notice.txt").write_bytes("营业时间调整通知".encode("gb18030"))
    (tmp_path / "KB-061_faq.html").write_text(
        "<html><head><title>FAQ - 发票</title></head><body>"
        "<script>var x = 1;</script><h1>发票怎么开</h1></body></html>",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text("不是文档", encoding="utf-8")

    documents, warnings = load_knowledge_base(tmp_path)
    by_id = {document.doc_id: document for document in documents}

    assert set(by_id) == {"KB-001", "KB-061", "KB-062"}
    assert {document.fmt for document in documents} == {"md", "txt", "html"}
    assert "营业时间调整通知" in by_id["KB-062"].text
    assert "发票怎么开" in by_id["KB-061"].text
    assert "var x" not in by_id["KB-061"].text      # 脚本内容不算正文
    assert any("README.md" in warning for warning in warnings)


# -- 5. 索引：一篇文档的每个片段都要留下 -------------------------------------


def test_index_keeps_every_chunk_of_a_document(tmp_path):
    sections = [
        f"# 第 {index} 节\n\n{'这是一段用于切块的正文，内容足够长，需要被切成多块。' * 8}"
        for index in range(1, 5)
    ]
    (tmp_path / "KB-900_long.md").write_text("\n\n".join(sections), encoding="utf-8")

    index = build_index(tmp_path)
    chunks = index.chunks_of("KB-900")

    assert len(chunks) > 1
    assert len({chunk.chunk_id for chunk in chunks}) == len(chunks)
    assert index.chunks[0].chunk_id == "KB-900#1"


# -- 6. 分词：中文按二元组切，查询才能命中 -----------------------------------


def test_tokenize_chinese_as_bigrams():
    assert tokenize("净营业额") == ["净营", "营业", "业额"]
    assert tokenize("Salmon Poke") == ["salmon", "poke"]
    assert tokenize("S03 六月停业") == ["s03", "六月", "月停", "停业"]


def test_retrieval_matches_chinese_query(tmp_path):
    (tmp_path / "KB-001_refund.md").write_text(
        "# 退款政策\n\n外卖订单在订单送达后 24 小时内可以申请退款。", encoding="utf-8"
    )
    (tmp_path / "KB-002_holiday.md").write_text(
        "# 门店通知\n\n本周五盘点，提前一小时闭店。", encoding="utf-8"
    )

    retriever = Retriever(build_index(tmp_path), date(2026, 9, 1))
    result = retriever.search("外卖订单多久内可以退款", top_k=2)

    assert result.hits[0].doc_id == "KB-001"
    assert result.hits[0].score > 0


# -- 7. 索引缓存：知识库内容变了，缓存必须失效 -------------------------------


def test_index_cache_key_changes_when_knowledge_base_changes(tmp_path):
    document = tmp_path / "KB-001.md"
    document.write_text("# 退款\n\n旧口径：七天。", encoding="utf-8")
    first = content_key(tmp_path)

    document.write_text("# 退款\n\n新口径：三十天。", encoding="utf-8")

    assert content_key(tmp_path) != first


def test_load_index_rebuilds_when_document_changes(tmp_path):
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    cache = tmp_path / "index.json"
    document = kb_dir / "KB-001.md"
    document.write_text("# 退款\n\n旧口径：七天。", encoding="utf-8")

    old = load_index(kb_dir, cache)
    document.write_text("# 退款\n\n新口径：三十天。", encoding="utf-8")
    new = load_index(kb_dir, cache)

    assert new.key != old.key
    assert "三十天" in new.texts["KB-001"]


# -- 8. 意图：合计不是明细、排行看维度、业态要汇总、越界优先于反问 -----------


def _planner(scout=None) -> Planner:
    catalog = Catalog(
        stores=[
            {"store_id": "S01", "store_name": "Super Souper", "category": "拉面", "district": "north"},
            {"store_id": "S02", "store_name": "Makai Poke", "category": "轻食", "district": "south"},
        ],
        products=[
            {"product_id": "P01", "product_name": "豚骨拉面", "product_category": "拉面", "unit_price": 32.0}
        ],
    )
    data_period = {"start": "2026-05-01", "end": "2026-08-31"}
    return Planner(catalog, date(2026, 9, 1), data_period, scout=scout)


def test_all_stores_is_a_total_while_each_store_is_a_breakdown():
    planner = _planner()
    # “全部门店”命中“门店”，但它是限定语：要一个合计，不是五家排名。
    assert planner.plan("8月全部门店的净营业额是多少").kind == "summary"
    assert planner.plan("7月各门店营业额排名").kind == "by_store"


def test_product_rank_uses_the_metric_that_was_asked_for():
    planner = _planner()
    assert planner.plan("8月销量最高的商品").rank_by == "qty"
    assert planner.plan("退款金额最高的商品").rank_by == "refund_amount"
    assert planner.plan("8月销售额最高的商品").rank_by == "net_revenue"


def test_category_question_targets_that_category_only():
    plan = _planner().plan("轻食类门店总共多少营业额")
    assert plan.kind == "category"
    assert plan.category == "轻食"


def test_out_of_scope_beats_followup_clarify():
    # 检索探底返回“语料里没有这件事”，否则会被结尾的“怎么样”当成追问。
    plan = _planner(scout=lambda text: (0.0, 0.0)).plan("今天天气怎么样")
    assert plan.intent == "refusal"
    assert plan.kind == "out_of_scope"


def test_store_and_product_code_survives_cjk_adjacency():
    """编号常紧贴中文（“8月S02的”“5月到8月S01”）。\\b 在这里不成立，曾整条漏识别。"""
    catalog = _planner().catalog
    assert catalog.find_store("8月S02的净营业额是多少")[0] == "S02"
    assert catalog.find_store("5月到8月S01的退款金额")[0] == "S01"
    assert catalog.find_product("8月P01卖了多少件")[0] == "P01"
    # 词内碎片不算编号
    assert catalog.find_store("pos02 的报表")[0] is None


def test_top_products_sorts_by_qty_and_by_refund(tmp_path):
    source = tmp_path / "pos.db"
    _write_source_db(
        source,
        [
            ("ORD1", "2026-06-01", "S01", "P01", "2", "10.00", "现金"),
            ("ORD1", "2026-06-01", "S01", "P02", "1", "5.00", "现金"),
            ("ORD2", "2026-06-02", "S01", "P01", "3", "30.00", "现金"),
            # 退款行：数量为正、金额为负，净销量要减掉它。
            ("ORD3", "2026-06-03", "S01", "P01", "1", "-4.00", "现金"),
        ],
    )
    clean = tmp_path / "clean.db"
    build_clean_db(source, clean)
    tools = DataTools(clean)

    by_qty = tools.top_products("2026-06-01", "2026-06-30", sort="qty")["products"]
    assert by_qty[0]["product_id"] == "P01"
    assert by_qty[0]["qty"] == 4              # 2 + 3 - 1
    assert by_qty[0]["net_revenue"] == 36.0

    by_refund = tools.top_products("2026-06-01", "2026-06-30", sort="refund_amount")["products"]
    assert by_refund[0]["product_id"] == "P01"
    assert by_refund[0]["refund_amount"] == 4.0
    assert by_refund[0]["refund_qty"] == 1


# -- 9. 商品名认不出来时不能退化成“全店合计” ---------------------------------


def test_unknown_product_name_is_refused_instead_of_totaled():
    """“奶酪蛋糕卖了多少件”曾答成全店销量：数字是真的，问题答错了。"""
    planner = _planner()

    unknown = planner.plan("奶酪蛋糕卖了多少件")
    assert unknown.intent == "refusal"
    assert unknown.kind == "unknown_entity"
    assert "奶酪蛋糕" in unknown.refusal

    # 认得出的商品、泛称、时间说法都不能被这条误伤
    assert planner.plan("豚骨拉面卖了多少件").intent != "refusal"
    assert planner.plan("全部门店卖了多少件").intent != "refusal"
    assert planner.plan("每天卖了多少件").intent != "refusal"
    assert planner.plan("总营业额是多少").intent != "refusal"


# -- 10. 拒答门槛不能写成绝对分数 --------------------------------------------


def test_retrieval_gate_scales_with_corpus_size():
    """186 个片段的知识库和 45 个片段的知识库，同一个问题的分数差一个量级。"""
    from kbqa.answerer import RETRIEVAL_SOFT_RATIO
    from kbqa.docfacts import DocFacts

    big = build_index(ROOT / "knowledge_base")
    small = build_index(ROOT / "knowledge_base_alt")

    def gate_of(index):
        return Answerer(
            tools=None,
            retriever=Retriever(index, date(2026, 9, 1)),
            catalog=Catalog(),
            today=date(2026, 9, 1),
            data_period={"start": "2026-05-01", "end": "2026-08-31"},
            facts=DocFacts(index),
        ).retrieval_gate

    assert gate_of(small) == pytest.approx(RETRIEVAL_SOFT_RATIO * small.max_idf)
    assert gate_of(small) < gate_of(big)
    # 旧实现写死 12.0；小语料里“发票怎么开”只有 7.3 分，正好落在门槛下面被卡死。
    assert gate_of(small) < 7.29
    # 大语料的新门槛也必须低于旧值 12.0，否则等于没改。
    assert gate_of(big) < 12.0


def test_second_dataset_answers_and_refuses_correctly(second_dataset):
    """换一整套数据和知识库后，该答的答、认不出的拒——这是第二套数据集的存在意义。"""
    invoice = second_dataset.chat(None, "发票怎么开")
    assert invoice["answer_type"] == "doc", invoice["answer"]
    assert any(
        (c.get("doc_id") if isinstance(c, dict) else c) == "KB-107"
        for c in invoice["citations"]
    )

    unknown = second_dataset.chat(None, "奶酪蛋糕卖了多少件")
    assert unknown["answer_type"] == "refusal"
    assert "奶酪蛋糕" in unknown["answer"]

    # 同一条问题在第二套数据里必须给第二套的数，不能串到第一套
    january = second_dataset.chat(None, "2026年1月全部门店的净营业额是多少")
    assert "45300.00" in january["answer"]
    assert "156241.00" not in january["answer"]
