"""认证手机可见的历史与学习资料；仅输出对话文字，不暴露工具、隐藏提示词或路径。"""
from __future__ import annotations

from itertools import islice
import json
from pathlib import Path
import re

from .logsetup import redact


def valid_session(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value))


class MobileSessions:
    def __init__(self, engine):
        self.engine = engine

    def _read(self, path):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("会话文件不可读取或过大")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not valid_session(data.get("id")):
            raise ValueError("无效的会话记录")
        return data

    @staticmethod
    def metadata(data):
        return {"id": data["id"], "title": redact(str(data.get("title") or "未命名对话"))[:100],
                "updated_at": str(data.get("updated_at") or data.get("created_at") or "")[:50]}

    def list(self, offset=0):
        folder = Path(self.engine.state_dir)
        paths = list(islice((folder / "sessions").glob("*.json"), 1000))
        paths += list(islice((folder / "archive" / "sessions").glob("*.json"), 1000))
        paths = sorted((p for p in paths if not p.is_symlink()), key=lambda p: p.stat().st_mtime, reverse=True)
        offset = max(0, min(int(offset), 2000))
        results, seen, size = [], set(), 0
        current = self.engine.session or {}
        if offset == 0 and valid_session(current.get("id")):
            results.append(self.metadata(current))
            seen.add(current["id"])
        for path in paths[offset:offset + 60]:
            try:
                size += path.stat().st_size
                if size > 32 * 1024 * 1024:
                    break
                data = self._read(path)
                if data["id"] in seen:
                    continue
                seen.add(data["id"])
                results.append(self.metadata(data))
            except (OSError, ValueError):
                continue
        return {"sessions": results, "next": offset + 60 if len(paths) > offset + 60 else None,
                "current_session_id": str(current.get("id") or "")}

    def read(self, session_id):
        if not valid_session(session_id):
            raise ValueError("会话编号无效")
        current = self.engine.session or {}
        if current.get("id") == session_id:
            return current
        folder = Path(self.engine.state_dir)
        target = folder / "sessions" / (session_id + ".json")
        if target.is_file() and not target.is_symlink():
            data = self._read(target)
            if data["id"] == session_id:
                return data
        for path in islice((folder / "archive" / "sessions").glob(session_id + "*.json"), 100):
            try:
                data = self._read(path)
                if data["id"] == session_id:
                    return data
            except (OSError, ValueError):
                continue
        raise ValueError("找不到这个历史会话")

    def view(self, session_id, before=None):
        data = self.read(session_id)
        messages = []
        raw = list(data.get("history_archive") or []) + list(data.get("messages") or [])
        for index, message in enumerate(raw[:50000]):
            if not isinstance(message, dict) or message.get("role") not in ("user", "assistant") or message.get("hidden"):
                continue
            text = str(message.get("text") or "")
            if text:
                messages.append({"id": str(index), "role": message["role"], "text": redact(text)[:40000]})
        end = len(messages) if before is None else max(0, min(int(before), len(messages)))
        start = max(0, end - 120)
        return dict(self.metadata(data), messages=messages[start:end], before=start if start else None,
                    current=(self.engine.session or {}).get("id") == session_id)
