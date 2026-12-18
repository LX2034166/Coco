"""会话持久化仓储抽象层（Repository Pattern）。

彻底解耦 core/agent.py 对 MySQL（PyMySQL）的隐式强依赖：
- SessionRepository: 协议接口，面向接口编程，便于未来无缝替换为 PostgreSQL / Redis。
- JsonSessionRepository: 零数据库依赖的本地原子 JSON 存储（os.replace）。
- SqliteSessionRepository: 零运维本地 SQLite 索引 + JSON 正文存储（默认桌面/Headless 推荐）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


class SessionRepository(ABC):
    """会话存储抽象接口。"""

    @abstractmethod
    def create(self, user_id: int, title: str = "") -> dict[str, Any]:
        raise NotImplementedError

    @abstractmethod
    def load(self, user_id: int, session_id: str) -> dict[str, Any] | None:
        raise NotImplementedError

    @abstractmethod
    def save(self, session: dict[str, Any]) -> None:
        raise NotImplementedError

    @abstractmethod
    def delete(self, user_id: int, session_id: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    def list(self, user_id: int) -> list[dict[str, Any]]:
        raise NotImplementedError

    @abstractmethod
    def add_usage(
        self,
        session_id: str,
        user_id: int,
        steps: int,
        tokens_in: int,
        tokens_out: int,
        model: str,
    ) -> None:
        raise NotImplementedError


class JsonSessionRepository(SessionRepository):
    """纯本地原子 JSON 会话仓储（零第三方数据库依赖）。"""

    def __init__(self, sessions_dir: Path, now_iso_fn) -> None:
        self._sessions_dir = Path(sessions_dir)
        self._now_iso = now_iso_fn
        self._lock = threading.Lock()

    def user_dir(self, user_id: int) -> Path:
        d = self._sessions_dir / ("u%d" % int(user_id or 0))
        d.mkdir(parents=True, exist_ok=True)
        return d

    def path(self, user_id: int, session_id: str) -> Path:
        safe = "".join(c for c in str(session_id) if c.isalnum() or c in "-_")
        return self.user_dir(user_id) / ("%s.json" % safe)

    def create(self, user_id: int, title: str = "") -> dict[str, Any]:
        now = self._now_iso()
        session = {
            "id": "s-%s" % uuid.uuid4().hex[:10],
            "user_id": int(user_id),
            "title": title or "新对话",
            "created_at": now,
            "updated_at": now,
            "messages": [],
            "todos": [],
        }
        self.save(session)
        return session

    def load(self, user_id: int, session_id: str) -> dict[str, Any] | None:
        p = self.path(user_id, session_id)
        if not p.exists():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        data.setdefault("messages", [])
        data.setdefault("todos", [])
        data["user_id"] = int(user_id)
        return data

    def save(self, session: dict[str, Any]) -> None:
        session["updated_at"] = self._now_iso()
        user_id = int(session.get("user_id") or 0)
        p = self.path(user_id, session["id"])
        with self._lock:
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(session, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, p)

    def delete(self, user_id: int, session_id: str) -> bool:
        p = self.path(user_id, session_id)
        existed = p.exists()
        if existed:
            p.unlink()
        return existed

    def list(self, user_id: int) -> list[dict[str, Any]]:
        out = []
        for p in self.user_dir(user_id).glob("s-*.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            out.append(
                {
                    "id": data.get("id", p.stem),
                    "title": data.get("title") or "新对话",
                    "message_count": len(data.get("messages", [])),
                    "updated_at": data.get("updated_at", ""),
                    "created_at": data.get("created_at", ""),
                }
            )
        out.sort(key=lambda s: s.get("updated_at") or "", reverse=True)
        return out

    def add_usage(
        self,
        session_id: str,
        user_id: int,
        steps: int,
        tokens_in: int,
        tokens_out: int,
        model: str,
    ) -> None:
        return None


class SqliteSessionRepository(JsonSessionRepository):
    """本地 JSON 正文 + SQLite 元数据索引与用量台账（替代遗留 MySQL 索引）。"""

    def __init__(self, sessions_dir: Path, db_path: Path, now_iso_fn) -> None:
        super().__init__(sessions_dir, now_iso_fn)
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS chat_sessions (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    message_count INTEGER NOT NULL DEFAULT 0,
                    tokens_in INTEGER NOT NULL DEFAULT 0,
                    tokens_out INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_chat_sessions_user_updated
                    ON chat_sessions(user_id, archived, updated_at DESC);
                CREATE TABLE IF NOT EXISTS usage_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    session_id TEXT NOT NULL,
                    model TEXT NOT NULL,
                    steps INTEGER NOT NULL DEFAULT 0,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    at TEXT NOT NULL
                );
                """
            )

    def save(self, session: dict[str, Any]) -> None:
        super().save(session)
        user_id = int(session.get("user_id") or 0)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO chat_sessions (id, user_id, title, message_count, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    message_count = excluded.message_count,
                    updated_at = excluded.updated_at
                """,
                (
                    session["id"],
                    user_id,
                    (session.get("title") or "")[:120],
                    len(session.get("messages") or []),
                    str(session.get("created_at") or self._now_iso()),
                    str(session.get("updated_at") or self._now_iso()),
                ),
            )

    def delete(self, user_id: int, session_id: str) -> bool:
        existed = super().delete(user_id, session_id)
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM chat_sessions WHERE id = ? AND user_id = ?",
                (session_id, int(user_id)),
            )
        return existed

    def list(self, user_id: int) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, title, message_count, created_at, updated_at
                FROM chat_sessions
                WHERE user_id = ? AND archived = 0
                ORDER BY updated_at DESC
                """,
                (int(user_id),),
            ).fetchall()
        if rows:
            return [
                {
                    "id": r["id"],
                    "title": r["title"] or "新对话",
                    "message_count": int(r["message_count"] or 0),
                    "updated_at": r["updated_at"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
        return super().list(user_id)

    def add_usage(
        self,
        session_id: str,
        user_id: int,
        steps: int,
        tokens_in: int,
        tokens_out: int,
        model: str,
    ) -> None:
        now = self._now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO usage_log (user_id, session_id, model, steps, input_tokens, output_tokens, at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (int(user_id), session_id, (model or "")[:64], int(steps), int(tokens_in), int(tokens_out), now),
            )
            conn.execute(
                """
                UPDATE chat_sessions
                SET tokens_in = tokens_in + ?, tokens_out = tokens_out + ?
                WHERE id = ? AND user_id = ?
                """,
                (int(tokens_in), int(tokens_out), session_id, int(user_id)),
            )
