"""等用户说完再回复：持久暂存，只有明确点击才移交，不自动重放。"""
import json
import uuid

from .knowledge import safe_text
from .preferences import UsageLedger


class HeldMessages(UsageLedger):
    def __init__(self, path):
        super().__init__(path)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS held_messages (
                    id INTEGER PRIMARY KEY, session_id TEXT, text TEXT, payload TEXT,
                    text_only INTEGER, paths TEXT, origin TEXT);
                CREATE TABLE IF NOT EXISTS held_state (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), enabled INTEGER,
                    batch_id TEXT, handed INTEGER DEFAULT 0);
                INSERT OR IGNORE INTO held_state VALUES(1,0,'',0);
            """)

    def snapshot(self):
        with self.connect() as db:
            state = dict(db.execute("SELECT enabled,batch_id,handed FROM held_state").fetchone())
            rows = [dict(r) for r in db.execute("SELECT * FROM held_messages ORDER BY id")]
        state.update(enabled=bool(state["enabled"]), count=len(rows),
                     session_id=rows[0]["session_id"] if rows else "", items=rows)
        return state

    def set_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("等待开关无效")
        with self.connect() as db:
            if not enabled and db.execute("SELECT 1 FROM held_messages LIMIT 1").fetchone():
                raise ValueError("还有暂存消息，请先“发完了，回复”或在电脑取回输入框")
            db.execute("UPDATE held_state SET enabled=?", (int(enabled),))

    def add(self, session_id, text, payload, text_only=False, paths=(), origin="desktop"):
        safe_text(text)
        safe_text(payload)
        if not text.strip() or origin not in ("desktop", "mobile"):
            raise ValueError("消息内容或来源无效")
        with self.connect() as db:
            enabled, batch, handed = db.execute("SELECT enabled,batch_id,handed FROM held_state").fetchone()
            rows = list(db.execute("SELECT * FROM held_messages ORDER BY id"))
            if not enabled or handed:
                raise ValueError("暂存未开启或上一批已移交，请先核对结果")
            if rows and rows[0]["session_id"] != session_id:
                raise ValueError("暂存消息属于另一会话，请先回到原会话处理")
            if len(rows) >= 20 or sum(len(r["payload"]) for r in rows) + len(payload) > 24000:
                raise ValueError("一次最多暂存20条、共24000字，请先“发完了，回复”")
            if rows and any(bool(r["text_only"]) != bool(text_only) for r in rows):
                raise ValueError("同一批消息不能混用仅文字处理与普通对话，请先发送已有消息")
            if ((origin == "mobile" and any(json.loads(r["paths"]) for r in rows))
                    or (paths and any(r["origin"] == "mobile" for r in rows))):
                raise ValueError("含电脑附件的消息请在电脑单独发完，再接手机消息")
            if not rows:
                db.execute("UPDATE held_state SET batch_id=?", (uuid.uuid4().hex,))
            db.execute("INSERT INTO held_messages(session_id,text,payload,text_only,paths,origin) VALUES(?,?,?,?,?,?)",
                       (session_id, text, payload, int(text_only), json.dumps([str(p) for p in paths]), origin))

    def bundle(self):
        state = self.snapshot()
        rows = state["items"]
        if not rows:
            raise ValueError("还没有暂存消息")
        return dict(state, text="\n\n".join(r["text"] for r in rows),
                    payload=("用户已点击“发完了，回复”。请按以下顺序完整阅读这%d条消息，结合前后文统一回复一次；"
                             "中途的问题先看后续是否已补充或纠正，不逐条抢答。\n\n%s" %
                             (len(rows), "\n\n".join("[第%d条]\n%s" % (i + 1, r["payload"]) for i, r in enumerate(rows)))),
                    paths=list(dict.fromkeys(p for r in rows for p in json.loads(r["paths"]))),
                    text_only=bool(rows[0]["text_only"]),
                    origin="mobile" if any(r["origin"] == "mobile" for r in rows) else "desktop")

    def mark(self, batch_id, handed):
        with self.connect() as db:
            changed = db.execute("UPDATE held_state SET handed=? WHERE batch_id=? AND handed=?",
                                 (int(handed), batch_id, int(not handed))).rowcount
        if not changed:
            raise ValueError("这一批消息状态已变化，请刷新后核对")

    def complete(self, batch_id):
        with self.connect() as db:
            if db.execute("SELECT batch_id FROM held_state").fetchone()[0] != batch_id:
                raise ValueError("暂存批次已变化")
            db.execute("DELETE FROM held_messages")
            db.execute("UPDATE held_state SET batch_id='',handed=0")
