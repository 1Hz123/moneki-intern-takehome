"""FastAPI 层：只做参数校验和 JSON 序列化，逻辑都在 service.py。"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .hardening import (
    BearerAuthMiddleware,
    BodyLimitMiddleware,
    SecurityHeadersMiddleware,
)
from .service import Service

app = FastAPI(title="经营看板 + 问答服务", version="0.9.3")
_service: Service | None = None


def service() -> Service:
    global _service
    if _service is None:
        _service = Service()
    return _service


def _as_text(value: Any) -> str:
    """把请求里的标量原样变成字符串。

    契约 §5 要求 `/api/chat` 无论如何都返回 200，所以这里对类型宽容：
    数字、布尔的 `session_id` 或 `question` 一律当字符串收下，`null` 当没填。
    """
    if value is None:
        return ""
    if isinstance(value, (str, int, float, bool)):
        return str(value).strip()
    return json.dumps(value, ensure_ascii=False)


class ChatRequest(BaseModel):
    session_id: Any | None = None
    question: Any | None = None


class RetrieveRequest(BaseModel):
    query: Any | None = None
    #: 只要求是正整数；超过索引片段总数时由服务按总数封顶（契约 §4）。
    top_k: int = Field(default=5, ge=1)


_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _bad_date(*values: str) -> JSONResponse | None:
    """只接受契约规定的 YYYY-MM-DD，并要求 start 不晚于 end。

    不能只调 `date.fromisoformat`：Python 3.11+ 还接受 `20260601` 和
    `2026-W23-1`，而库里存的是 `YYYY-MM-DD`，SQL 按字符串比较会静默查空。
    """
    parsed: list[date] = []
    for value in values:
        if not isinstance(value, str) or not _ISO_DATE.fullmatch(value):
            return JSONResponse(
                status_code=400,
                content={"error": f"日期格式必须是 YYYY-MM-DD，收到 {value!r}"},
            )
        try:
            parsed.append(date.fromisoformat(value))
        except ValueError:
            return JSONResponse(
                status_code=400,
                content={"error": f"日期格式必须是 YYYY-MM-DD，收到 {value!r}"},
            )
    if len(parsed) >= 2 and parsed[0] > parsed[1]:
        return JSONResponse(
            status_code=400,
            content={"error": f"start 不能晚于 end：{values[0]} > {values[1]}"},
        )
    return None


@app.get("/api/health")
def health() -> dict:
    return service().health()


@app.get("/api/metrics/summary")
def metrics_summary(
    start: str = Query(...),
    end: str = Query(...),
    store_id: str | None = None,
    product_id: str | None = None,
):
    bad = _bad_date(start, end)
    return bad or service().metrics_summary(start, end, store_id, product_id)


@app.get("/api/metrics/daily")
def metrics_daily(
    start: str = Query(...),
    end: str = Query(...),
    store_id: str | None = None,
    product_id: str | None = None,
):
    bad = _bad_date(start, end)
    if bad:
        return bad
    current = service()
    # 契约要求区间内每天一条；但几百万天的区间只会把内存和响应体撑爆。
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    if days > current.settings.max_daily_days:
        return JSONResponse(
            status_code=400,
            content={
                "error": f"日期区间最长 {current.settings.max_daily_days} 天（收到 {days} 天），请缩小范围"
            },
        )
    return current.metrics_daily(start, end, store_id, product_id)


@app.post("/api/retrieve")
def retrieve(request: RetrieveRequest) -> dict:
    return service().retrieve(_as_text(request.query), request.top_k)


@app.post("/api/chat")
def chat(request: ChatRequest) -> dict:
    session_id = _as_text(request.session_id) or None
    return service().chat(session_id, _as_text(request.question))


@app.get("/api/trace/{trace_id}")
def trace(trace_id: str):
    payload = service().get_trace(trace_id)
    if payload is None:
        return JSONResponse(status_code=404, content={"error": f"没有这个 trace_id：{trace_id}"})
    return payload


@app.get("/api/data_quality")
def data_quality() -> dict:
    """第一关的“数据质量”面板：清洗掉了多少行、各因为什么。"""
    current = service()
    return {
        "cleaning_report": current.tools.cleaning_report(),
        "data_period": current.data_period,
        "kb_warnings": current.index.warnings,
    }


# 中间件顺序：越晚添加越靠外层。安全响应头要能包住 401/413 这些提前返回的响应。
app.add_middleware(BodyLimitMiddleware)
app.add_middleware(BearerAuthMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
