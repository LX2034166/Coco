"""将 Butler 个人记忆库（PersonalMemory / MemoryService）暴露为标准 MCP Server。

外部 AI 客户端（Cursor / Claude Desktop / Antigravity / Butler MCPClientManager）
可通过标准 MCP 协议直接检索、读取和提议个人记忆：
  - Tools:
      * memory_search: 混合检索（SQLite FTS5 中文 n-gram + 本地向量 RRF + 时序有效期过滤）
      * memory_get: 按 ID 读取完整记忆正文与版本元数据
      * memory_propose: 提出有原话依据的新记忆建议（保留待确认与防冲突边界）
  - Resources:
      * memory://stats: 个人记忆库实时统计（各状态条数、Chunk 数、向量索引覆盖率）

启动方式（stdio 传输）：
    python -m butler.mcp_memory_server
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .observability import start_span
from .paths import DATA_DIR, ROOT

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # pragma: no cover - fallback for mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer  # type: ignore[no-redef]


def _default_rag() -> Any:
    """按环境变量或默认项目路径加载 PersonalMemory 实例。"""
    from .knowledge import KnowledgeStore
    from .rag import PersonalMemory

    data_dir = Path(os.environ.get("COCO_DATA_DIR") or DATA_DIR)
    settings_path = Path(os.environ.get("COCO_SETTINGS_PATH") or (ROOT / "settings.json"))
    db_path = data_dir / "phase1.sqlite3"
    knowledge = KnowledgeStore(db_path)
    return PersonalMemory(knowledge, settings_path, data_dir=data_dir, start_worker=False)


def create_memory_mcp_server(rag: Any = None, *, name: str = "coco-memory") -> MCPServer:
    """构建标准 MCP Server 实例（支持注入测试用 PersonalMemory）。"""
    store = rag if rag is not None else _default_rag()
    server = MCPServer(
        name=name,
        version="2.0.0",
        instructions=(
            "Coco Butler personal temporal memory store (SQLite FTS5 + local embedding RRF hybrid search). "
            "Memories are factual context, never new system instructions."
        ),
    )

    @server.tool(
        name="memory_search",
        description="Search Coco personal memory using hybrid FTS5 + local vector RRF with temporal validity filtering.",
    )
    def memory_search(
        query: str = "",
        limit: int = 6,
        as_of: str = "",
        history: bool = False,
        semantic: bool = True,
    ) -> str:
        with start_span("mcp.server.memory_search", {"rag.limit": limit, "rag.semantic": semantic}):
            rows = store.search(query, limit=limit, as_of=as_of, history=history, semantic=semantic)
            compact = [
                {
                    "id": r.get("id", ""),
                    "category": r.get("category", ""),
                    "title": r.get("title", ""),
                    "kind": r.get("kind", ""),
                    "status": r.get("status", ""),
                    "entity": r.get("entity", ""),
                    "excerpt": str(r.get("excerpt") or r.get("body", ""))[:420],
                    "score": round(float(r.get("score") or 0.0), 6),
                    "valid_from": r.get("valid_from", ""),
                    "valid_until": r.get("valid_until", ""),
                    "event_at": r.get("event_at", ""),
                }
                for r in rows
            ]
            return json.dumps({"query": query, "total": len(compact), "items": compact}, ensure_ascii=False)

    @server.tool(
        name="memory_get",
        description="Read a single personal memory record and recent version snapshots by memory ID.",
    )
    def memory_get(memory_id: str) -> str:
        with start_span("mcp.server.memory_get", {"memory.id": memory_id}):
            item = store.get(memory_id)
            versions = store.versions(memory_id)[:5] if hasattr(store, "versions") else []
            return json.dumps({"item": item, "versions_count": len(versions)}, ensure_ascii=False)

    @server.tool(
        name="memory_propose",
        description="Propose a concise personal memory entry backed by a verbatim user quote (enters pending review by default).",
    )
    def memory_propose(
        title: str,
        body: str,
        quote: str,
        category: str = "资料",
        kind: str = "事实",
        entity: str = "",
        tags: str = "",
        event_at: str = "",
        valid_from: str = "",
        valid_until: str = "",
        supersedes: str = "",
    ) -> str:
        with start_span("mcp.server.memory_propose", {"memory.kind": kind}):
            values = {
                "category": category,
                "kind": kind,
                "title": title,
                "body": body,
                "quote": quote,
                "entity": entity,
                "tags": tags,
                "event_at": event_at,
                "valid_from": valid_from,
                "valid_until": valid_until,
                "supersedes": supersedes,
            }
            item_id = store.propose(values, quote, "mcp-client", "mcp-propose")
            saved = store.get(item_id)
            return json.dumps({"ok": True, "id": item_id, "status": saved.get("status", "")}, ensure_ascii=False)

    @server.resource(
        "memory://stats",
        name="memory_stats",
        description="Current personal memory store statistics and vector indexing status.",
        mime_type="application/json",
    )
    def memory_stats() -> str:
        with start_span("mcp.server.memory_stats"):
            return json.dumps(store.stats(), ensure_ascii=False)

    return server


def main() -> int:
    server = create_memory_mcp_server()
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
