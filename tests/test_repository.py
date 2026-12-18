"""测试 SessionRepository 抽象层与 PyMySQL 零强依赖解耦。"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from butler.paths import install_agent_core

install_agent_core()
import agent as core_agent  # noqa: E402
import db as core_db  # noqa: E402
from repository import JsonSessionRepository, SqliteSessionRepository  # noqa: E402


def _now() -> str:
    return "2026-11-28T21:30:00"


def test_json_repository_crud(tmp_path: Path) -> None:
    repo = JsonSessionRepository(tmp_path / "sessions", _now)
    s = repo.create(1, "测试会话")
    assert s["id"].startswith("s-")
    loaded = repo.load(1, s["id"])
    assert loaded is not None and loaded["title"] == "测试会话"
    listed = repo.list(1)
    assert len(listed) == 1 and listed[0]["id"] == s["id"]
    assert repo.delete(1, s["id"]) is True
    assert repo.load(1, s["id"]) is None


def test_sqlite_repository_crud_and_usage(tmp_path: Path) -> None:
    repo = SqliteSessionRepository(tmp_path / "sessions", tmp_path / "sessions.sqlite3", _now)
    s = repo.create(7, "SQLite 索引会话")
    s["messages"].append({"role": "user", "text": "hello"})
    repo.save(s)
    repo.add_usage(s["id"], 7, steps=2, tokens_in=120, tokens_out=45, model="deepseek-flash")

    listed = repo.list(7)
    assert len(listed) == 1
    assert listed[0]["message_count"] == 1
    assert repo.delete(7, s["id"]) is True
    assert repo.list(7) == []


def test_session_store_works_without_pymysql(tmp_path: Path) -> None:
    repo = SqliteSessionRepository(tmp_path / "sessions", tmp_path / "idx.sqlite3", _now)
    with patch.object(core_db, "pymysql", None):
        assert core_db.is_available() is False
        store = core_agent.SessionStore(repository=repo, use_mysql=False)
        sess = store.create(1, "无 MySQL 会话")
        assert store.rename(1, sess["id"], "已重命名") is True
        loaded = store.load(1, sess["id"])
        assert loaded is not None and loaded["title"] == "已重命名"
