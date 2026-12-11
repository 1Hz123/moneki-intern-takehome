"""边缘用例：把换数据/换知识库/极端输入下最容易出问题的边界先钉住。

这批用例对应 DEBUG_LOG.md 第 12 节。修复前应有一批红，修完后全绿；
每一条都尽量只依赖临时数据，不依赖公开知识库的具体编号。
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any, cast

from kbqa.cleaning import parse_amount, parse_qty
from kbqa.config import Settings
from kbqa.entities import Catalog
from kbqa.followup import FollowUps
from kbqa.hardening import DEFAULT_MAX_BODY_BYTES, BodyLimitMiddleware
from kbqa.index import build_index
from kbqa.loader import load_knowledge_base
from kbqa.planner import Planner
from kbqa.retriever import Retriever
from kbqa.service import Service
from kbqa.timeparse import TimeSpec, parse_time

TODAY = date(2026, 9, 1)


# -- 1. 日期参数必须是严格的 YYYY-MM-DD，且 start <= end ---------------------


def test_compact_date_is_rejected(client):
    response = client.get(
        "/api/metrics/summary", params={"start": "20260601", "end": "20260630"}
    )
    assert response.status_code == 400
    assert "YYYY-MM-DD" in response.json()["error"]


def test_week_date_is_rejected(client):
    response = client.get(
        "/api/metrics/summary", params={"start": "2026-W23-1", "end": "2026-06-30"}
    )
    assert response.status_code == 400


def test_reversed_range_is_rejected(client):
    summary = client.get(
        "/api/metrics/summary", params={"start": "2026-07-01", "end": "2026-06-01"}
    )
    daily = client.get(
        "/api/metrics/daily", params={"start": "2026-07-01", "end": "2026-06-01"}
    )
    assert summary.status_code == 400
    assert daily.status_code == 400


# -- 2. “618” 只在活动语境里当时点 -------------------------------------------


def test_618_in_amount_is_not_a_date():
    for text in ("充值618元送多少", "满618元送多少", "编号618的通知"):
        spec = parse_time(text, TODAY)
        assert spec.windows == [], text
        assert "618" not in spec.labels, text


def test_618_activity_is_still_a_date():
    spec = parse_time("今年 618 牛肉poke 的活动价", TODAY)
    assert spec.window == ("2026-06-18", "2026-06-18")


# -- 3. 追问补月份不能因为“31 号”抛异常 -------------------------------------


def test_followup_day_31_in_june_is_clamped():
    followups = FollowUps(Catalog(), TODAY)
    plan = cast(Any, SimpleNamespace(slots={}, notes=[]))
    spec = TimeSpec()

    followups.inherit_time(
        plan,
        spec,
        "31 号呢",
        {"recent_windows": [("2026-06-01", "2026-06-30")]},
    )

    assert spec.windows == [("2026-06-30", "2026-06-30")]
    assert spec.explicit is True


# -- 4. 版本链：4 位编号、反向声明、正文兜底的历史加权 -----------------------


def _write_doc(
    root,
    filename: str,
    body: str,
    *,
    front_id: str,
    title: str,
    effective: str,
    status: str = "现行",
    superseded: str = "",
) -> None:
    lines = [
        "---",
        f"doc_id: {front_id}",
        f"title: {title}",
        "type: 政策",
        f"status: {status}",
        f"effective_from: {effective}",
    ]
    if superseded:
        lines.append(f"superseded_by: {superseded}")
    lines.extend(["---", "", f"# {title}", "", body, ""])
    (root / filename).write_text("\n".join(lines), encoding="utf-8")


def _service_with(index) -> Service:
    service = Service.__new__(Service)
    service.settings = cast(Settings, SimpleNamespace(today=TODAY))
    service.index = index
    service.retriever = Retriever(index, TODAY)
    return service


def _retrieved_docs(service: Service, query: str) -> list[str]:
    return [item["doc_id"] for item in Service.retrieve(service, query, 5)["results"]]


def test_body_successor_supports_four_digit_doc_ids(tmp_path):
    _write_doc(
        tmp_path,
        "KB-1000_退款政策_v1.md",
        "外卖订单在购买后 7 天内可以申请退款。",
        front_id="KB-1000",
        title="退款政策 v1",
        effective="2025-01-01",
        status="已废止",
    )
    _write_doc(
        tmp_path,
        "KB-1001_退款政策_v2.md",
        "外卖订单在送达后 24 小时内可以申请退款。",
        front_id="KB-1001",
        title="退款政策 v2",
        effective="2026-08-01",
    )
    # 旧版不在 YAML 里写 superseded_by，只在正文里写“现行版本见”，
    # 而且编号是 4 位——正则不能只认 KB-\d{3}。
    old = tmp_path / "KB-1000_退款政策_v1.md"
    old.write_text(
        old.read_text(encoding="utf-8").replace(
            "外卖订单在购买后 7 天内可以申请退款。",
            "外卖订单在购买后 7 天内可以申请退款。现行版本见 KB-1001。",
        ),
        encoding="utf-8",
    )

    service = _service_with(build_index(tmp_path))

    july = _retrieved_docs(service, "2026年7月的时候外卖订单的退款期限是多久")
    assert "KB-1000" in july
    assert "KB-1001" not in july

    september = _retrieved_docs(service, "2026年9月1日的时候外卖订单的退款期限是多久")
    assert "KB-1001" in september
    assert "KB-1000" not in september


def test_new_version_declares_predecessor(tmp_path):
    _write_doc(
        tmp_path,
        "KB-013_退款政策_v2.md",
        "外卖订单在送达后 24 小时内可以申请退款。",
        front_id="KB-013",
        title="退款政策 v2",
        effective="2026-06-15",
    )
    # 新版只在自己的正文里声明“取代 KB-013”，旧版没有 superseded_by。
    _write_doc(
        tmp_path,
        "KB-900_退款政策_v3.md",
        "本版本取代 KB-013。外卖订单在送达后 48 小时内可以申请退款。",
        front_id="KB-900",
        title="退款政策 v3",
        effective="2026-08-01",
    )

    service = _service_with(build_index(tmp_path))

    july = _retrieved_docs(service, "2026年7月的时候外卖订单的退款期限是多久")
    assert "KB-013" in july
    assert "KB-900" not in july

    september = _retrieved_docs(service, "2026年9月1日的时候外卖订单的退款期限是多久")
    assert "KB-900" in september
    assert "KB-013" not in september


def test_history_factor_uses_body_successor(tmp_path):
    _write_doc(
        tmp_path,
        "KB-1000_退款政策_v1.md",
        "外卖订单在购买后 7 天内可以申请退款。现行版本见 KB-1001。",
        front_id="KB-1000",
        title="退款政策 v1",
        effective="2025-01-01",
        status="已废止",
    )
    _write_doc(
        tmp_path,
        "KB-1001_退款政策_v2.md",
        "外卖订单在送达后 24 小时内可以申请退款。",
        front_id="KB-1001",
        title="退款政策 v2",
        effective="2026-08-01",
    )
    retriever = Retriever(build_index(tmp_path), TODAY)

    assert retriever._history_factor("KB-1000", True) == 1.6
    assert retriever._history_factor("KB-1001", True) == 0.8


# -- 5. 清洗：Infinity / NaN 不能把重建打崩 ---------------------------------


def test_parse_amount_rejects_nan_and_infinity():
    assert parse_amount("NaN") == (None, "bad")
    assert parse_amount("Infinity") == (None, "bad")
    assert parse_amount("-Infinity") == (None, "bad")


def test_parse_qty_rejects_nan_and_infinity():
    assert parse_qty("NaN") is None
    assert parse_qty("Infinity") is None
    assert parse_qty("-Infinity") is None


# -- 6. 知识库加载：文件名编号大小写不敏感 ---------------------------------


def test_lowercase_filename_still_uses_filename_id(tmp_path):
    _write_doc(
        tmp_path,
        "kb-074_营业时间调整通知.md",
        "门店本周五提前一小时闭店。",
        front_id="KB-047",
        title="营业时间调整通知",
        effective="2026-08-20",
    )

    documents, warnings = load_knowledge_base(tmp_path)
    assert [document.doc_id for document in documents] == ["KB-074"]
    assert any("KB-047" in warning and "KB-074" in warning for warning in warnings)


# -- 7. 实体识别边界 ---------------------------------------------------------


def _catalog() -> Catalog:
    return Catalog(
        stores=[{"store_id": "S01", "store_name": "Test Store", "category": "poke"}],
        products=[
            {"product_id": "P10", "product_name": "Test Bowl", "product_category": "poke"}
        ],
    )


def test_time_words_are_not_unknown_product_subjects():
    catalog = _catalog()
    assert catalog.unknown_metric_subject("周末的营业额是多少") is None
    assert catalog.unknown_metric_subject("储值订单数是多少") is None
    assert catalog.unknown_metric_subject("节假日的销量是多少") is None


def test_product_code_requires_word_boundary():
    catalog = _catalog()
    assert catalog.find_product("p10px 的销量") == (None, None)
    assert catalog.find_product("P10 的销量") == ("P10", None)


# -- 8. 空数据集与异常环境变量 ------------------------------------------------


def test_planner_refuses_cleanly_when_dataset_is_empty():
    planner = Planner(
        Catalog(),
        TODAY,
        {"start": None, "end": None},
        scout=lambda text: (1.0, 100.0),
    )

    plan = planner.plan("6 月营业额是多少")

    assert plan.intent == "refusal"
    assert "没有" in (plan.refusal or "")


def test_body_limit_falls_back_when_env_is_not_positive(monkeypatch):
    for value in ("0", "-1"):
        monkeypatch.setenv("MAX_BODY_BYTES", value)
        middleware = BodyLimitMiddleware(app=None)
        assert middleware.max_bytes == DEFAULT_MAX_BODY_BYTES, value
