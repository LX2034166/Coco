"""MCP Client 管理器：将外部标准 MCP Server 工具动态挂载到 Butler Agent 工具分发层。

设计要点：
- 支持两种挂载模式：
  1. 标准 stdio 子进程 MCP Server（通过官方 mcp.stdio_client + mcp.ClientSession）
  2. 进程内 MCPServer 直接挂载（零 IPC 开销，适合自托管记忆服务与离线单元测试）
- 自动将 MCP Tool JSON Schema 转换为 OpenAI Function Calling 工具定义（命名空间 mcp__<server>__<tool>）
- 统一接入 Butler 现有安全护栏（guard.confirm）、输出截断（truncate）与脱敏（redact）
- 附带 OpenTelemetry mcp.call_tool Span 追踪
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
from dataclasses import dataclass
from typing import Any

from . import guard
from .logsetup import get_logger, redact
from .observability import start_span
from .schemas import MCPServerConfig

log = get_logger("mcp")

_MUTATING_HINT = re.compile(r"(write|edit|delete|remove|drop|exec|run|shell|propose|create|update|set|post|send|kill)", re.I)


def _run_coro_sync(coro: Any, timeout: float = 30.0) -> Any:
    """在同步工具线程中安全执行异步 MCP 调用（兼容已有或无运行中事件循环）。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(asyncio.wait_for(coro, timeout=timeout))

    result: list[Any] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            result.append(asyncio.run(asyncio.wait_for(coro, timeout=timeout)))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    t.join(timeout=timeout + 2.0)
    if t.is_alive():
        raise TimeoutError("MCP 工具调用超时")
    if errors:
        raise errors[0]
    return result[0] if result else None


def _extract_mcp_text(result: Any) -> str:
    """将 MCP CallToolResult / 内容块统一转为纯文本。"""
    if isinstance(result, str):
        return result
    if isinstance(result, tuple) and result:
        # mcp 2.x MCPServer.call_tool 可能返回 (content_blocks, structured_dict)
        result = result[0]
    if hasattr(result, "content"):
        result = result.content
    if isinstance(result, list):
        parts: list[str] = []
        for item in result:
            if hasattr(item, "text") and item.text is not None:
                parts.append(str(item.text))
            elif isinstance(item, dict) and "text" in item:
                parts.append(str(item["text"]))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    if isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False)
    return str(result)


@dataclass
class _MountedTool:
    server_name: str
    remote_name: str
    exposed_name: str
    description: str
    input_schema: dict[str, Any]
    require_confirm: bool


class MCPClientManager:
    """管理多个 MCP Server 的工具发现、Schema 适配与受控执行。"""

    def __init__(self, *, max_output_chars: int = 24000) -> None:
        self._lock = threading.RLock()
        self._configs: dict[str, MCPServerConfig] = {}
        self._inprocess_servers: dict[str, Any] = {}
        self._tools: dict[str, _MountedTool] = {}
        self._max_output_chars = max_output_chars

    def server_names(self) -> list[str]:
        with self._lock:
            return sorted(set(self._configs) | set(self._inprocess_servers))

    def register_stdio_server(self, config: MCPServerConfig, *, discover: bool = True) -> list[str]:
        """注册一个外部 stdio MCP Server，并可选立即发现其工具列表。"""
        if not config.enabled:
            return []
        if config.transport != "stdio" or not config.command:
            raise ValueError("stdio MCP Server 必须提供非空 command")
        with self._lock:
            self._configs[config.name] = config
        if not discover:
            return []
        return self.refresh_server(config.name)

    def attach_inprocess_server(
        self,
        name: str,
        server: Any,
        *,
        require_confirm: bool = False,
    ) -> list[str]:
        """挂载一个同进程 MCPServer 实例（如 coco-memory），零 IPC 开销。"""
        with self._lock:
            self._inprocess_servers[name] = (server, require_confirm)
        return self.refresh_server(name)

    def refresh_server(self, name: str) -> list[str]:
        """拉取指定 MCP Server 的最新工具目录并刷新映射表。"""
        with self._lock:
            inproc = self._inprocess_servers.get(name)
            cfg = self._configs.get(name)

        if inproc is not None:
            server, require_confirm = inproc
            raw_tools = _run_coro_sync(server.list_tools())
        elif cfg is not None:
            raw_tools = _run_coro_sync(self._stdio_list_tools(cfg))
            require_confirm = cfg.require_confirm
        else:
            raise KeyError(f"未注册的 MCP Server: {name}")

        mounted: list[str] = []
        with self._lock:
            for existing in [k for k, v in self._tools.items() if v.server_name == name]:
                self._tools.pop(existing, None)
            for tool in raw_tools:
                remote_name = getattr(tool, "name", "") or (tool.get("name", "") if isinstance(tool, dict) else "")
                if not remote_name:
                    continue
                description = getattr(tool, "description", "") or (tool.get("description", "") if isinstance(tool, dict) else "")
                schema = getattr(tool, "inputSchema", None) or (tool.get("inputSchema") if isinstance(tool, dict) else None)
                if not isinstance(schema, dict):
                    schema = {"type": "object", "properties": {}, "required": []}
                exposed_name = f"mcp__{name}__{remote_name}"
                self._tools[exposed_name] = _MountedTool(
                    server_name=name,
                    remote_name=remote_name,
                    exposed_name=exposed_name,
                    description=f"[MCP:{name}] {description}".strip(),
                    input_schema=schema,
                    require_confirm=require_confirm,
                )
                mounted.append(exposed_name)
        log.info("MCP Server %s 已挂载 %d 个工具", name, len(mounted))
        return mounted

    async def _stdio_list_tools(self, cfg: MCPServerConfig) -> list[Any]:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=cfg.command, args=cfg.args, env=cfg.env or None)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                resp = await session.list_tools()
                return list(getattr(resp, "tools", resp))

    async def _stdio_call_tool(self, cfg: MCPServerConfig, tool_name: str, arguments: dict[str, Any]) -> Any:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=cfg.command, args=cfg.args, env=cfg.env or None)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                return await session.call_tool(tool_name, arguments)

    def has_tool(self, exposed_name: str) -> bool:
        with self._lock:
            return exposed_name in self._tools

    def openai_schemas(self) -> list[dict[str, Any]]:
        """生成可直接喂给 OpenAI / Anthropic 适配层的标准工具 Schema 列表。"""
        with self._lock:
            items = list(self._tools.values())
        return [
            {
                "type": "function",
                "function": {
                    "name": item.exposed_name,
                    "description": item.description,
                    "parameters": item.input_schema,
                },
            }
            for item in items
        ]

    def call_tool(self, exposed_name: str, arguments: dict[str, Any] | None = None) -> tuple[bool, str]:
        """执行指定 MCP 工具，自动走安全护栏、OpenTelemetry 追踪与结果截断脱敏。"""
        with self._lock:
            mounted = self._tools.get(exposed_name)
            if mounted is None:
                return False, f"未找到 MCP 工具：{exposed_name}"
            inproc = self._inprocess_servers.get(mounted.server_name)
            cfg = self._configs.get(mounted.server_name)

        args = dict(arguments or {})
        needs_confirm = mounted.require_confirm and bool(_MUTATING_HINT.search(mounted.remote_name))
        if needs_confirm:
            reason = f"调用外部 MCP 写操作工具 {mounted.server_name}/{mounted.remote_name}"
            if not guard.confirm(reason, f"mcp:{mounted.server_name}:{mounted.remote_name}"):
                return False, f"用户未允许执行 MCP 工具：{reason}"

        with start_span(
            "mcp.call_tool",
            {"mcp.server": mounted.server_name, "mcp.tool": mounted.remote_name},
        ):
            try:
                if inproc is not None:
                    server, _ = inproc
                    raw = _run_coro_sync(server.call_tool(mounted.remote_name, args))
                elif cfg is not None:
                    raw = _run_coro_sync(self._stdio_call_tool(cfg, mounted.remote_name, args))
                else:
                    return False, f"MCP Server {mounted.server_name} 未连接"
                text = redact(_extract_mcp_text(raw))
                if len(text) > self._max_output_chars:
                    text = text[: self._max_output_chars] + f"\n…[MCP 输出过长已截断，共 {len(text)} 字符]"
                is_error = bool(getattr(raw, "isError", False))
                return (not is_error), text
            except Exception as exc:  # noqa: BLE001
                log.warning("MCP 工具 %s 调用失败：%s", exposed_name, exc)
                return False, f"MCP 工具调用失败：{type(exc).__name__}: {redact(str(exc))}"

    def install(self, agent_module: Any) -> None:
        """非侵入式挂接到 core/agent 的 schemas_for / dispatch 分发层（与 desktop_tools 同构）。"""
        if getattr(agent_module, "_coco_mcp_manager", None) is self:
            return
        prev_schemas = agent_module.schemas_for
        prev_dispatch = agent_module.dispatch

        def schemas_for(allowed):
            base = list(prev_schemas(allowed))
            mcp_schemas = self.openai_schemas()
            if allowed is not None:
                mcp_schemas = [s for s in mcp_schemas if s["function"]["name"] in allowed]
            return base + mcp_schemas

        def dispatch(rt, name, args):
            if self.has_tool(name):
                if not rt.permits(name):
                    return False, f"当前账号没有使用 MCP 工具 {name} 的权限"
                rt.check_abort()
                return self.call_tool(name, args or {})
            return prev_dispatch(rt, name, args)

        agent_module.schemas_for = schemas_for
        agent_module.dispatch = dispatch
        agent_module._coco_mcp_manager = self
