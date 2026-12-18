"""Pydantic v2 核心领域契约与 API Schema。

消灭手写 dict 校验和手拼 JSON Schema：
- 为 FastAPI Headless 服务提供强类型请求/响应契约与自动 OpenAPI 文档；
- 为 Agent 工具提供从 Pydantic BaseModel 自动生成 OpenAI Function Calling Schema 的能力；
- 为 MCP 配置、记忆条目、子代理任务和 SSE 流式事件提供统一验证模型。
"""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


def pydantic_tool_schema(name: str, description: str, model_cls: type[BaseModel]) -> dict[str, Any]:
    """将 Pydantic v2 模型转换为 OpenAI Function Calling 工具定义。"""
    raw = model_cls.model_json_schema()
    properties = raw.get("properties", {})
    required = raw.get("required", [])
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }
    if "$defs" in raw:
        schema["$defs"] = raw["$defs"]
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": schema,
        },
    }


# ── Chat & SSE 契约 ──────────────────────────────────────────────────────────

class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(..., min_length=1, max_length=24000, description="用户输入文本")
    session_id: str | None = Field(default=None, max_length=64, description="会话 ID，省略则使用当前会话")
    request_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_-]{8,80}$",
        description="客户端幂等请求编号",
    )
    scheduler: Literal["native", "langgraph"] = Field(
        default="native",
        description="子任务编排后端：native（自研有界 DAG）或 langgraph（StateGraph 对照实现）",
    )


class UsageStats(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


class ChatTurnResponse(BaseModel):
    ok: bool = True
    session_id: str
    trace_id: str = ""
    text: str = ""
    reasoning: str = ""
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    usage: UsageStats = Field(default_factory=UsageStats)
    elapsed_ms: int = 0
    first_content_ms: int | None = None


class SSEEventEnvelope(BaseModel):
    type: str
    trace_id: str = ""
    session_id: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)


# ── Session 契约 ─────────────────────────────────────────────────────────────

class SessionSummary(BaseModel):
    id: str
    title: str = "新对话"
    message_count: int = 0
    created_at: str = ""
    updated_at: str = ""


class SessionListResponse(BaseModel):
    sessions: list[SessionSummary] = Field(default_factory=list)
    total: int = 0


# ── Memory & RAG 契约 ────────────────────────────────────────────────────────

MemoryKind = Literal["事实", "偏好", "人物", "经历", "事项", "观察"]
MemoryStatus = Literal["active", "pending", "rejected", "archived", "episode", "superseded"]


class MemorySearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(default="", max_length=1200, description="检索关键词或自然语言问题")
    limit: int = Field(default=6, ge=1, le=20)
    as_of: str = Field(default="", description="按历史日期 YYYY-MM-DD 回查有效状态")
    history: bool = Field(default=False, description="是否包含已过期/被替代的旧记录")
    semantic: bool = Field(default=True, description="是否启用本地向量语义检索（RRF 融合）")

    @field_validator("as_of")
    @classmethod
    def _validate_day(cls, value: str) -> str:
        value = value.strip()
        if not value:
            return ""
        from datetime import date
        if len(value) != 10 or date.fromisoformat(value).isoformat() != value:
            raise ValueError("as_of 日期须为 YYYY-MM-DD")
        return value


class MemorySearchItem(BaseModel):
    id: str
    category: str = ""
    title: str = ""
    kind: str = "事实"
    status: str = "active"
    entity: str = ""
    excerpt: str = ""
    score: float = 0.0
    valid_from: str = ""
    valid_until: str = ""
    event_at: str = ""
    source: str = ""


class MemorySearchResponse(BaseModel):
    query: str
    trace_id: str = ""
    total: int = 0
    items: list[MemorySearchItem] = Field(default_factory=list)


class MemoryProposeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str = Field(default="资料", max_length=40)
    kind: MemoryKind = "事实"
    title: str = Field(..., min_length=1, max_length=80)
    body: str = Field(..., min_length=1, max_length=300)
    quote: str = Field(..., min_length=2, max_length=240)
    entity: str = Field(default="", max_length=64)
    tags: str = Field(default="", max_length=120)
    event_at: str = ""
    valid_from: str = ""
    valid_until: str = ""
    supersedes: str = ""


# ── Subagent DAG & Scheduler 契约 ────────────────────────────────────────────

class SubagentTaskSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,40}$")
    prompt: str = Field(..., min_length=1, max_length=12000)
    description: str = Field(default="", max_length=200)
    tools: list[str] | None = None
    memory_ids: list[str] | None = Field(default=None, max_length=8)
    depends_on: list[str] = Field(default_factory=list, max_length=6)


class DispatchOptionsModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["auto", "direct", "delegate"] = "auto"
    scheduler: Literal["native", "langgraph"] = "native"
    max_workers: int = Field(default=2, ge=1, le=4)
    token_limit: int = Field(default=48000, ge=1000, le=200000)
    timeout_sec: int = Field(default=120, ge=10, le=600)


# ── MCP 配置契约 ─────────────────────────────────────────────────────────────

class MCPServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., pattern=r"^[A-Za-z0-9_-]{1,40}$")
    transport: Literal["stdio", "sse"] = "stdio"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str = ""
    enabled: bool = True
    require_confirm: bool = Field(
        default=False,
        description="是否对所有写类/高风险 MCP 工具强制走 guard.confirm 人工确认",
    )


# ── 健康检查与可观测契约 ─────────────────────────────────────────────────────

class ToolInfo(BaseModel):
    name: str
    source: Literal["core", "desktop", "mcp"]
    description: str = ""


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"] = "ok"
    service: str = "coco-butler-api"
    version: str = "2.0.0"
    scheduler_engines: list[str] = Field(default_factory=lambda: ["native", "langgraph"])
    mcp_servers: list[str] = Field(default_factory=list)
    tracing_enabled: bool = True
    memory_stats: dict[str, Any] = Field(default_factory=dict)
