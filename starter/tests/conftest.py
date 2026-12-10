"""测试夹具。

检索这块在测试里整个换成固定返回，这样测试就不用跟着知识库一起改，
跑起来也快。要看真实检索效果直接起服务问两句就行。

替换只在用例内部生效（`monkeypatch`），跑完自动还原：
否则后面跑真实检索的回归测试会拿到这里的假数据。
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAKE_TEXT = "退款政策 v2 > 三、时限：外卖订单在订单送达后 24 小时内可以申请退款。"


@pytest.fixture(scope="session")
def var_dir(tmp_path_factory):
    """整场测试共用一份清洗表目录，避免每个用例都重建数据库。"""
    return tmp_path_factory.mktemp("var")


@pytest.fixture()
def client(var_dir, monkeypatch):
    monkeypatch.setenv("VAR_DIR", str(var_dir))
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(key, raising=False)

    from fastapi.testclient import TestClient

    from kbqa import retriever as retriever_module
    from kbqa import server

    def fake_search(self, query, top_k=5, **kwargs):
        hit = retriever_module.Hit(
            doc_id="KB-013",
            chunk_id="KB-013#1",
            score=42.0,
            text=FAKE_TEXT,
            source_text=FAKE_TEXT,
            meta={"title": "退款政策 v2", "status": "现行"},
        )
        return retriever_module.SearchResult(
            hits=[hit][:top_k],
            query=query,
            terms=[],
            expansions=[],
            filtered=[],
            coverage=1.0,
        )

    monkeypatch.setattr(retriever_module.Retriever, "search", fake_search)
    return TestClient(server.app)


@pytest.fixture(scope="session")
def second_dataset(tmp_path_factory):
    """第二套数据集上的真实 Service：数据、知识库、清洗表全部独立。

    用例要验证的正是“换一套数据以后还对不对”，所以这里不能 mock 检索。
    """
    from kbqa.config import Settings
    from kbqa.service import Service

    root = Path(__file__).resolve().parents[2]
    base = tmp_path_factory.mktemp("alt")
    return Service(
        Settings(
            data_dir=root / "data_alt",
            kb_dir=root / "knowledge_base_alt",
            var_dir=base / "var",
            today=date(2026, 3, 1),
            llm_base_url="",
            llm_api_key="",
            llm_model="",
            llm_timeout=120.0,
            chat_budget=150.0,
            max_daily_days=3660,
            # 索引缓存写到临时目录：绝不能碰仓库里那份 starter/.cache/index.json
            index_file=base / "index.json",
        )
    )
