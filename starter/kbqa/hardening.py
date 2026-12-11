"""企业部署用的几道边界：请求体上限、可选 Bearer Token、安全响应头。

三条都是 ASGI 中间件，不依赖 FastAPI 的版本细节：

* `BodyLimitMiddleware`：POST/PUT/PATCH 的请求体超过上限直接 413。
  没有它，一个几 GB 的 JSON 会被整个读进内存（`/api/chat`、`/api/retrieve`
  都只收 JSON，正常的问句远小于上限）。
* `BearerAuthMiddleware`：设置 `KBQA_API_TOKEN` 之后，除 `/api/health`
  以外的 `/api/*` 必须带 `Authorization: Bearer <token>`；不设置时保持
  现在的本机开发行为，评测不需要任何配置。
* `SecurityHeadersMiddleware`：给所有响应补 `X-Content-Type-Options: nosniff`
  与 `Cache-Control: no-store`（经营数字不该被浏览器或共享代理缓存）。
"""

from __future__ import annotations

import hmac
import json
import os

DEFAULT_MAX_BODY_BYTES = 64 * 1024
TOKEN_ENV = "KBQA_API_TOKEN"
#: 健康检查留给探针，其余 /api/* 在配置了 Token 后都要鉴权。
PUBLIC_PATHS = frozenset({"/api/health"})


def _header_map(scope: dict) -> dict[bytes, bytes]:
    return {key.lower(): value for key, value in scope.get("headers") or []}


async def _send_json(send, status: int, payload: dict, extra_headers: tuple = ()) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = [
        (b"content-type", b"application/json; charset=utf-8"),
        (b"content-length", str(len(body)).encode("ascii")),
    ]
    headers.extend(extra_headers)
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class _BodyTooLarge(BaseException):
    """请求体在流式读取过程中超过上限。

    故意继承 BaseException：FastAPI 解析请求体时会把所有 Exception 改写成
    400「error parsing the body」，只有 BaseException 能穿过它，让本中间件
    给出真正的 413。这个异常只在 `limited_receive` 里抛出，并被下面捕获。
    """


#: 拒绝之前最多再读掉多少字节。客户端往往还在写请求体，直接 close 会让它
#: 收到连接重置而不是 413；把常见大小的超限请求读完，响应才能正常返回。
DRAIN_LIMIT = 1024 * 1024


async def _drain(receive, limit: int) -> None:
    drained = 0
    while drained < limit:
        try:
            message = await receive()
        except Exception:  # noqa: BLE001 - 客户端断开就停止，不影响 413
            return
        if message.get("type") != "http.request":
            return
        drained += len(message.get("body") or b"")
        if not message.get("more_body", False):
            return


class BodyLimitMiddleware:
    def __init__(self, app, max_bytes: int = 0) -> None:
        self.app = app
        raw = int(max_bytes or os.environ.get("MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES))
        # 0 或负数会让所有带 body 的请求都 413；配置错了就退回默认值。
        self.max_bytes = raw if raw > 0 else DEFAULT_MAX_BODY_BYTES

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = _header_map(scope).get(b"content-length")
        if declared and declared.isdigit() and int(declared) > self.max_bytes:
            await _drain(receive, min(int(declared), DRAIN_LIMIT))
            await _send_json(
                send, 413, {"error": f"请求体超过 {self.max_bytes} 字节上限"}
            )
            return

        received = 0
        response_started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body") or b"")
                if received > self.max_bytes:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if response_started:
                # 已经进入响应阶段，没法再改状态码，交给服务器断开连接。
                raise
            # 这里不能像 Content-Length 分支那样排空请求体：应用已经被异常打断，
            # 有些 ASGI 客户端（含测试客户端）此时不会再喂 body，继续 receive 会死锁。
            # 直接 413 并关闭连接，客户端至少能拿到状态码。
            await _send_json(
                send, 413, {"error": f"请求体超过 {self.max_bytes} 字节上限"}
            )


class BearerAuthMiddleware:
    def __init__(self, app, token_env: str = TOKEN_ENV, public_paths=PUBLIC_PATHS) -> None:
        self.app = app
        self.token_env = token_env
        self.public_paths = frozenset(public_paths)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        token = os.environ.get(self.token_env, "").strip()
        path = scope.get("path") or ""
        if not token or not path.startswith("/api/") or path in self.public_paths:
            await self.app(scope, receive, send)
            return

        raw = _header_map(scope).get(b"authorization", b"").decode("latin-1")
        scheme, _, supplied = raw.partition(" ")
        # compare_digest 让比较耗时与内容无关，避免按字符逐位试探 Token。
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            supplied.strip().encode("utf-8"), token.encode("utf-8")
        ):
            await _send_json(
                send,
                401,
                {"error": "需要 Authorization: Bearer <token>"},
                extra_headers=((b"www-authenticate", b'Bearer realm="kbqa"'),),
            )
            return
        await self.app(scope, receive, send)


class SecurityHeadersMiddleware:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                names = {key.lower() for key, _ in headers}
                if b"x-content-type-options" not in names:
                    headers.append((b"x-content-type-options", b"nosniff"))
                if b"cache-control" not in names:
                    headers.append((b"cache-control", b"no-store"))
                message = dict(message)
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)
