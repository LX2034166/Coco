"""桌面消息队列；重启后等待用户恢复，不自动重放操作。"""
from __future__ import annotations

import json
from .knowledge import safe_text
from .preferences import UsageLedger


class PendingMessages(UsageLedger):
    def __init__(self, path):
        super().__init__(path)
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS pending_messages (id INTEGER PRIMARY KEY, "
                       "session_id TEXT, text TEXT, payload TEXT, text_only INTEGER, paths TEXT, priority INTEGER DEFAULT 0, state TEXT DEFAULT 'pending')")
            if "origin" not in {row["name"] for row in db.execute("PRAGMA table_info(pending_messages)")}:
                db.execute("ALTER TABLE pending_messages ADD COLUMN origin TEXT DEFAULT 'desktop'")
            if "state" not in {row["name"] for row in db.execute("PRAGMA table_info(pending_messages)")}:
                db.execute("ALTER TABLE pending_messages ADD COLUMN state TEXT DEFAULT 'pending'")

    def items(self):
        with self.connect() as db:
            return [dict(r, paths=json.loads(r["paths"])) for r in db.execute(
                "SELECT * FROM pending_messages ORDER BY priority DESC,id LIMIT 20")]

    def add(self, session_id, text, payload, text_only=False, paths=(), origin="desktop"):
        if origin not in ("desktop", "mobile"):
            raise ValueError("消息来源无效")
        safe_text(text)
        safe_text(payload)
        with self.connect() as db:
            if db.execute("SELECT COUNT(*) FROM pending_messages").fetchone()[0] >= 20:
                raise ValueError("排队消息最多 20 条，请先发送或撤回")
            return db.execute("INSERT INTO pending_messages(session_id,text,payload,text_only,paths,origin) VALUES(?,?,?,?,?,?)",
                              (session_id, text, payload, int(text_only), json.dumps([str(p) for p in paths]), origin)).lastrowid

    def prioritize(self, item_id):
        with self.connect() as db:
            top = db.execute("SELECT COALESCE(MAX(priority),0)+1 FROM pending_messages").fetchone()[0]
            db.execute("UPDATE pending_messages SET priority=?,state='pending' WHERE id=?", (top, item_id))

    def handoff(self, item_id):
        with self.connect() as db:
            db.execute("UPDATE pending_messages SET state='handed' WHERE id=?", (item_id,))

    def restore(self, item_id):
        with self.connect() as db:
            db.execute("UPDATE pending_messages SET state='pending' WHERE id=?", (item_id,))

    def remove(self, item_id):
        with self.connect() as db:
            db.execute("DELETE FROM pending_messages WHERE id=?", (item_id,))
