"""FastAPI Headless Agent & Personal Memory 服务网关。

将核心推理引擎与个人记忆库从单线程 Tkinter GUI 解耦为标准无头异步服务：
- 自动生成 OpenAPI / Swagger 文档（/docs, /redoc）
- FastAPI Depends 依赖注入令牌鉴权（复用 MobileAuth 或独立 Bearer Token）
- Pydantic v2 强类型请求/响应校验
- 标准 SSE 流式对话（POST /api/v1/chat/stream）与双向 WebSocket（/ws/chat）
- 内置 OpenTelemetry Span 追踪并透传 X-Trace-Id 响应头
"""
from __future__ import annotations

import asyncio
import os
import queue
import secrets
import threading
import time
from typing import Any, AsyncIterator, Callable

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse

from .observability import configure_tracing, current_trace_id, get_exporter, start_span
from .schemas import (
    ChatRequest,
    ChatTurnResponse,
    HealthResponse,
    MemoryProposeRequest,
    MemorySearchItem,
    MemorySearchRequest,
    MemorySearchResponse,
    SSEEventEnvelope,
    SessionListResponse,
    SessionSummary,
    ToolInfo,
    UsageStats,
)


class HeadlessAgentBackend:
    """面向 FastAPI 的可注入后端适配器（支持注入真实 Engine 或测试用 Fake 后端）。"""

    def __init__(
        self,
        *,
        engine: Any = None,
        memory_service: Any = None,
        mcp_manager: Any = None,
        run_turn_fn: Callable[[ChatRequest, Callable[[dict[str, Any]], None]], dict[str, Any]] | None = None,
    ) -> None:
        self.engine = engine
        self.memory_service = memory_service
        self.mcp_manager = mcp_manager
        self._run_turn_fn = run_turn_fn
        self._lock = threading.Lock()
        self._local_sessions: dict[str, dict[str, Any]] = {}

    def _ensure_engine(self) -> Any:
        if self.engine is None and self._run_turn_fn is None:
            from .engine import Engine
            self.engine = Engine(queue.Queue())
        return self.engine

    def get_memory_rag(self, *, auto_init: bool = True) -> Any:
        if self.memory_service is not None:
            return self.memory_service
        eng = self.engine if not auto_init else self._ensure_engine()
        if eng is not None and getattr(eng, "knowledge", None) is not None:
            return getattr(eng.knowledge, "rag", None)
        return None

    def list_sessions(self) -> list[SessionSummary]:
        eng = self.engine
        if eng is not None and hasattr(eng, "list_sessions"):
            rows = eng.list_sessions()
            return [
                SessionSummary(
                    id=str(r.get("id", "")),
                    title=str(r.get("title") or "新对话"),
                    message_count=int(r.get("message_count") or 0),
                    created_at=str(r.get("created_at") or ""),
                    updated_at=str(r.get("updated_at") or ""),
                )
                for r in rows
            ]
        with self._lock:
            return [
                SessionSummary(
                    id=sid,
                    title=data.get("title", "新对话"),
                    message_count=len(data.get("messages", [])),
                    created_at=data.get("created_at", ""),
                    updated_at=data.get("updated_at", ""),
                )
                for sid, data in self._local_sessions.items()
            ]

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        eng = self.engine
        if eng is not None and hasattr(eng, "load_session"):
            return eng.load_session(session_id)
        with self._lock:
            return self._local_sessions.get(session_id)

    def delete_session(self, session_id: str) -> bool:
        eng = self.engine
        if eng is not None and hasattr(eng, "delete_session"):
            return bool(eng.delete_session(session_id))
        with self._lock:
            return self._local_sessions.pop(session_id, None) is not None

    def list_tools(self) -> list[ToolInfo]:
        from .paths import install_agent_core
        install_agent_core()
        import tools as core_tools
        from . import desktop_tools

        seen: set[str] = set()
        items: list[ToolInfo] = []
        for schema in core_tools.SCHEMAS:
            fn = schema.get("function", {})
            name = fn.get("name", "")
            if name and name not in seen:
                seen.add(name)
                items.append(ToolInfo(name=name, source="core", description=fn.get("description", "")[:160]))
        for schema in desktop_tools.SCHEMAS:
            fn = schema.get("function", {})
            name = fn.get("name", "")
            if name and name not in seen:
                seen.add(name)
                items.append(ToolInfo(name=name, source="desktop", description=fn.get("description", "")[:160]))
        if self.mcp_manager is not None:
            for schema in self.mcp_manager.openai_schemas():
                fn = schema.get("function", {})
                name = fn.get("name", "")
                if name and name not in seen:
                    seen.add(name)
                    items.append(ToolInfo(name=name, source="mcp", description=fn.get("description", "")[:160]))
        return items

    def run_chat_sync(self, req: ChatRequest, emit: Callable[[dict[str, Any]], None]) -> ChatTurnResponse:
        started = time.monotonic()
        trace_id = current_trace_id()
        if self._run_turn_fn is not None:
            raw = self._run_turn_fn(req, emit)
            sid = str(raw.get("session_id") or req.session_id or "s-headless")
            with self._lock:
                sess = self._local_sessions.setdefault(
                    sid,
                    {"id": sid, "title": req.text[:30], "messages": [], "created_at": "", "updated_at": ""},
                )
                sess["messages"].append({"role": "user", "text": req.text})
                sess["messages"].append({"role": "assistant", "text": str(raw.get("text") or "")})
            usage_raw = raw.get("usage") or {}
            return ChatTurnResponse(
                ok=bool(raw.get("ok", True)),
                session_id=sid,
                trace_id=trace_id,
                text=str(raw.get("text") or ""),
                reasoning=str(raw.get("reasoning") or ""),
                tool_calls=list(raw.get("tool_calls") or []),
                usage=UsageStats(
                    prompt_tokens=int(usage_raw.get("prompt_tokens", 0) or 0),
                    completion_tokens=int(usage_raw.get("completion_tokens", 0) or 0),
                    total_tokens=int(usage_raw.get("total_tokens", 0) or 0),
                ),
                elapsed_ms=round((time.monotonic() - started) * 1000),
                first_content_ms=raw.get("first_content_ms"),
            )

        eng = self._ensure_engine()
        if req.session_id and hasattr(eng, "switch_session"):
            eng.switch_session(req.session_id)
        eng.cfg["_scheduler_backend"] = req.scheduler
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        first_content_ms: int | None = None
        done_event = threading.Event()
        err_holder: list[str] = []

        # 使用独立事件队列采集本轮输出
        prev_events = eng.events
        local_q: queue.Queue[dict[str, Any]] = queue.Queue()
        eng.events = local_q

        def drain() -> None:
            nonlocal first_content_ms
            while True:
                ev = local_q.get()
                kind = ev.get("type", "")
                if kind == "assistant" and ev.get("text"):
                    if first_content_ms is None:
                        first_content_ms = round((time.monotonic() - started) * 1000)
                    text_parts.append(str(ev["text"]))
                elif kind == "reasoning" and ev.get("text"):
                    reasoning_parts.append(str(ev["text"]))
                elif kind == "tool_call":
                    tool_calls.append({"name": ev.get("name", ""), "args": ev.get("args", {})})
                elif kind == "error":
                    err_holder.append(str(ev.get("message") or "执行失败"))
                emit(ev)
                if kind == "done":
                    done_event.set()
                    break

        drainer = threading.Thread(target=drain, daemon=True)
        drainer.start()
        try:
            eng.send(req.text)
            done_event.wait(timeout=300)
        finally:
            eng.events = prev_events

        return ChatTurnResponse(
            ok=not err_holder,
            session_id=str((eng.session or {}).get("id") or req.session_id or ""),
            trace_id=trace_id,
            text="".join(text_parts) if not err_holder else err_holder[0],
            reasoning="".join(reasoning_parts),
            tool_calls=tool_calls,
            elapsed_ms=round((time.monotonic() - started) * 1000),
            first_content_ms=first_content_ms,
        )


def create_app(
    *,
    backend: HeadlessAgentBackend | None = None,
    api_token: str | None = None,
    require_auth: bool = True,
) -> FastAPI:
    """构建解耦的 FastAPI Headless 服务实例。"""
    configure_tracing("coco-butler-api")
    svc = backend or HeadlessAgentBackend()
    from .preferences import read_settings
    expected_token = api_token if api_token is not None else read_settings().get("gateway_token", "")
    enforce_auth = require_auth or bool(expected_token)

    app = FastAPI(
        title="Coco Butler Headless Agent API",
        version="2.0.0",
        description=(
            "Local-first multimodal AI Agent runtime exposing OpenAPI REST, SSE streaming, "
            "WebSocket chat, hybrid temporal RAG memory search, MCP tools, and OpenTelemetry traces."
        ),
    )
    app.state.backend = svc

    @app.middleware("http")
    async def trace_middleware(request: Request, call_next):
        with start_span("http.request", {"http.method": request.method, "http.path": request.url.path}):
            tid = current_trace_id()
            response = await call_next(request)
            if tid:
                response.headers["X-Trace-Id"] = tid
            return response

    def verify_auth(authorization: str | None = Header(default=None)) -> str:
        if not enforce_auth:
            return "local-dev"
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing Bearer token")
        provided = authorization[7:].strip()
        if not expected_token or not secrets.compare_digest(provided, expected_token):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API token")
        return "authorized"

    @app.get("/health", response_model=HealthResponse, tags=["system"])
    async def health() -> HealthResponse:
        rag = svc.get_memory_rag(auto_init=False)
        stats = rag.stats() if rag is not None and hasattr(rag, "stats") else {}
        mcp_names = svc.mcp_manager.server_names() if svc.mcp_manager is not None else []
        return HealthResponse(
            status="ok",
            mcp_servers=mcp_names,
            memory_stats=stats,
        )

    @app.post("/api/v1/chat", response_model=ChatTurnResponse, tags=["chat"])
    async def chat(req: ChatRequest, _principal: str = Depends(verify_auth)) -> ChatTurnResponse:
        with start_span("api.chat", {"chat.scheduler": req.scheduler, "chat.stream": False}):
            return await asyncio.to_thread(svc.run_chat_sync, req, lambda _ev: None)

    @app.post("/api/v1/chat/stream", tags=["chat"])
    async def chat_stream(req: ChatRequest, _principal: str = Depends(verify_auth)) -> StreamingResponse:
        loop = asyncio.get_running_loop()
        stream_q: asyncio.Queue[str | None] = asyncio.Queue()
        trace_id = current_trace_id()

        def emit(ev: dict[str, Any]) -> None:
            envelope = SSEEventEnvelope(
                type=str(ev.get("type") or "event"),
                trace_id=trace_id,
                session_id=str(ev.get("session_id") or req.session_id or ""),
                payload=ev,
            )
            loop.call_soon_threadsafe(stream_q.put_nowait, f"data: {envelope.model_dump_json()}\n\n")

        async def runner() -> None:
            try:
                with start_span("api.chat.stream", {"chat.scheduler": req.scheduler}):
                    resp = await asyncio.to_thread(svc.run_chat_sync, req, emit)
                    done_env = SSEEventEnvelope(
                        type="final",
                        trace_id=trace_id,
                        session_id=resp.session_id,
                        payload=resp.model_dump(),
                    )
                    await stream_q.put(f"data: {done_env.model_dump_json()}\n\n")
            except Exception as exc:
                err_env = SSEEventEnvelope(type="error", trace_id=trace_id, payload={"message": str(exc)})
                await stream_q.put(f"data: {err_env.model_dump_json()}\n\n")
            finally:
                await stream_q.put("data: [DONE]\n\n")
                await stream_q.put(None)

        asyncio.create_task(runner())

        async def event_gen() -> AsyncIterator[str]:
            while True:
                item = await stream_q.get()
                if item is None:
                    break
                yield item

        return StreamingResponse(
            event_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Trace-Id": trace_id},
        )

    @app.get("/api/v1/sessions", response_model=SessionListResponse, tags=["sessions"])
    async def list_sessions(_principal: str = Depends(verify_auth)) -> SessionListResponse:
        items = svc.list_sessions()
        return SessionListResponse(sessions=items, total=len(items))

    @app.get("/api/v1/sessions/{session_id}", tags=["sessions"])
    async def get_session(session_id: str, _principal: str = Depends(verify_auth)) -> dict[str, Any]:
        data = svc.get_session(session_id)
        if data is None:
            raise HTTPException(status_code=404, detail="Session not found")
        return data

    @app.delete("/api/v1/sessions/{session_id}", tags=["sessions"])
    async def delete_session(session_id: str, _principal: str = Depends(verify_auth)) -> dict[str, Any]:
        if not svc.delete_session(session_id):
            raise HTTPException(status_code=404, detail="Session not found")
        return {"ok": True, "deleted": session_id}

    @app.post("/api/v1/memory/search", response_model=MemorySearchResponse, tags=["memory"])
    async def memory_search(req: MemorySearchRequest, _principal: str = Depends(verify_auth)) -> MemorySearchResponse:
        rag = svc.get_memory_rag()
        if rag is None:
            raise HTTPException(status_code=503, detail="Personal memory store is not initialized")
        with start_span("rag.search", {"rag.semantic": req.semantic, "rag.limit": req.limit, "rag.history": req.history}):
            rows = await asyncio.to_thread(
                rag.search,
                req.query,
                limit=req.limit,
                as_of=req.as_of,
                history=req.history,
                semantic=req.semantic,
            )
        items = [
            MemorySearchItem(
                id=str(r.get("id", "")),
                category=str(r.get("category", "")),
                title=str(r.get("title", "")),
                kind=str(r.get("kind", "事实")),
                status=str(r.get("status", "active")),
                entity=str(r.get("entity", "")),
                excerpt=str(r.get("excerpt") or r.get("body", ""))[:420],
                score=round(float(r.get("score") or 0.0), 6),
                valid_from=str(r.get("valid_from", "")),
                valid_until=str(r.get("valid_until", "")),
                event_at=str(r.get("event_at", "")),
                source=str(r.get("source", "")),
            )
            for r in rows
        ]
        return MemorySearchResponse(query=req.query, trace_id=current_trace_id(), total=len(items), items=items)

    @app.get("/api/v1/memory/{memory_id}", tags=["memory"])
    async def memory_get(memory_id: str, _principal: str = Depends(verify_auth)) -> dict[str, Any]:
        rag = svc.get_memory_rag()
        if rag is None:
            raise HTTPException(status_code=503, detail="Personal memory store is not initialized")
        try:
            return await asyncio.to_thread(rag.get, memory_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None

    @app.post("/api/v1/memory/propose", tags=["memory"])
    async def memory_propose(req: MemoryProposeRequest, _principal: str = Depends(verify_auth)) -> dict[str, Any]:
        rag = svc.get_memory_rag()
        if rag is None:
            raise HTTPException(status_code=503, detail="Personal memory store is not initialized")
        try:
            item_id = await asyncio.to_thread(
                rag.propose,
                req.model_dump(),
                req.quote,
                "api",
                "api-propose",
            )
            return {"ok": True, "id": item_id, "item": await asyncio.to_thread(rag.get, item_id)}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None

    @app.get("/api/v1/tools", response_model=list[ToolInfo], tags=["tools"])
    async def list_tools(_principal: str = Depends(verify_auth)) -> list[ToolInfo]:
        return svc.list_tools()

    @app.get("/api/v1/traces", tags=["observability"])
    async def list_traces(
        limit: int = Query(default=50, ge=1, le=200),
        trace_id: str = Query(default=""),
        _principal: str = Depends(verify_auth),
    ) -> dict[str, Any]:
        spans = get_exporter().recent(limit=limit, trace_id=trace_id)
        return {"count": len(spans), "spans": spans}

    @app.websocket("/ws/chat")
    async def ws_chat(websocket: WebSocket) -> None:
        if enforce_auth:
            auth = websocket.headers.get("authorization", "")
            token = auth[7:].strip() if auth.startswith("Bearer ") else ""
            if not expected_token or not secrets.compare_digest(token, expected_token):
                await websocket.close(code=4401)
                return
        await websocket.accept()
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    req = ChatRequest.model_validate_json(raw)
                except Exception as exc:
                    await websocket.send_json({"type": "error", "message": str(exc)})
                    continue
                loop = asyncio.get_running_loop()

                def emit(ev: dict[str, Any]) -> None:
                    asyncio.run_coroutine_threadsafe(websocket.send_json(ev), loop)

                resp = await asyncio.to_thread(svc.run_chat_sync, req, emit)
                await websocket.send_json({"type": "final", "payload": resp.model_dump()})
        except WebSocketDisconnect:
            return

    return app


app = create_app()


def main() -> int:
    import uvicorn

    host = "127.0.0.1"
    port = int(os.environ.get("COCO_API_PORT", "17654"))
    uvicorn.run("butler.api_server:app", host=host, port=port, reload=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
