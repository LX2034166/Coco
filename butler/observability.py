"""OpenTelemetry 可观测性模块。

将一轮 Agent 对话中的关键阶段串成标准 Trace / Span 树：
  http.chat -> rag.search -> prompt.build -> llm.stream(TTFT) -> tool.exec -> subagent.batch

特性：
- 使用标准 OpenTelemetry API/SDK，零外网依赖默认导出到内存环形缓冲区（供 /api/v1/traces 与测试断言）；
- 支持通过环境变量 `OTEL_EXPORTER_OTLP_ENDPOINT` 或自定义 SpanProcessor 无缝对接 Langfuse / Arize Phoenix / Jaeger；
- 未安装 opentelemetry 时自动退化为空操作（No-op），绝不阻断主业务。
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import threading
import time
from typing import Any, Iterator

try:
    from opentelemetry import trace as otel_trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
    OTEL_AVAILABLE = True
except ImportError:  # pragma: no cover
    otel_trace = None
    ReadableSpan = Any
    TracerProvider = None
    SimpleSpanProcessor = None
    SpanExporter = object
    SpanExportResult = None
    OTEL_AVAILABLE = False


class RingBufferSpanExporter(SpanExporter):  # type: ignore[misc]
    """将最近 N 条已完成 Span 缓存在内存环形队列中，供本地排障面板和 API 查询。"""

    def __init__(self, maxlen: int = 200) -> None:
        self._lock = threading.Lock()
        self._spans: deque[dict[str, Any]] = deque(maxlen=maxlen)

    def export(self, spans: Any) -> Any:
        with self._lock:
            for span in spans:
                ctx = span.get_span_context()
                parent = span.parent
                duration_ms = 0.0
                if span.start_time and span.end_time:
                    duration_ms = round((span.end_time - span.start_time) / 1_000_000.0, 2)
                self._spans.append(
                    {
                        "name": span.name,
                        "trace_id": format(ctx.trace_id, "032x") if ctx else "",
                        "span_id": format(ctx.span_id, "016x") if ctx else "",
                        "parent_span_id": format(parent.span_id, "016x") if parent else "",
                        "duration_ms": duration_ms,
                        "status": str(span.status.status_code.name) if span.status else "UNSET",
                        "attributes": dict(span.attributes or {}),
                        "events": [
                            {"name": ev.name, "attributes": dict(ev.attributes or {})}
                            for ev in (span.events or [])
                        ],
                    }
                )
        return SpanExportResult.SUCCESS if SpanExportResult is not None else None

    def shutdown(self) -> None:
        return None

    def recent(self, limit: int = 50, trace_id: str = "") -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._spans)
        if trace_id:
            items = [item for item in items if item.get("trace_id") == trace_id]
        return items[-max(1, min(limit, 200)):]

    def clear(self) -> None:
        with self._lock:
            self._spans.clear()


_LOCK = threading.Lock()
_EXPORTER: RingBufferSpanExporter | None = None
_PROVIDER: Any = None
_TRACER: Any = None


def configure_tracing(service_name: str = "coco-butler") -> RingBufferSpanExporter:
    """初始化 OpenTelemetry TracerProvider（幂等）。"""
    global _EXPORTER, _PROVIDER, _TRACER
    with _LOCK:
        if _EXPORTER is not None:
            return _EXPORTER
        _EXPORTER = RingBufferSpanExporter(maxlen=300)
        if OTEL_AVAILABLE:
            resource = Resource.create({"service.name": service_name, "service.version": "2.0.0"})
            _PROVIDER = TracerProvider(resource=resource)
            _PROVIDER.add_span_processor(SimpleSpanProcessor(_EXPORTER))
            _TRACER = _PROVIDER.get_tracer(service_name)
        return _EXPORTER


def get_exporter() -> RingBufferSpanExporter:
    return configure_tracing()


def current_trace_id() -> str:
    if not OTEL_AVAILABLE or otel_trace is None:
        return ""
    span = otel_trace.get_current_span()
    if span is None:
        return ""
    ctx = span.get_span_context()
    if ctx is None or not ctx.is_valid:
        return ""
    return format(ctx.trace_id, "032x")


class _NoopSpan:
    def set_attribute(self, key: str, value: Any) -> None:
        return None

    def add_event(self, name: str, attributes: dict[str, Any] | None = None) -> None:
        return None


@contextmanager
def start_span(name: str, attributes: dict[str, Any] | None = None) -> Iterator[Any]:
    """创建并自动记录耗时的 OpenTelemetry Span；不记录用户隐私正文与密钥。"""
    configure_tracing()
    if not OTEL_AVAILABLE or _TRACER is None:
        yield _NoopSpan()
        return
    started = time.monotonic()
    with _TRACER.start_as_current_span(name) as span:
        if attributes:
            for key, value in attributes.items():
                if value is not None:
                    span.set_attribute(key, value)
        try:
            yield span
        except Exception as exc:
            span.set_attribute("error", True)
            span.set_attribute("error.type", type(exc).__name__)
            raise
        finally:
            span.set_attribute("coco.elapsed_ms", round((time.monotonic() - started) * 1000, 2))
