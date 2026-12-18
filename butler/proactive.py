"""主动跟进与适度闲聊：无桌面工具、静默时段、预算与次数上限。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import threading
import time
import uuid

from .knowledge import safe_text
from .logsetup import redact
from .personal import parse_when
from .preferences import UsageLedger, read_settings

DEFAULTS = {"enabled": False, "chat": False, "quiet_start": "23:00", "quiet_end": "08:00",
            "daily_limit": 3, "cooldown_minutes": 120, "unanswered_hours": 24,
            "project_days": 7}
SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")


def validate_preferences(values):
    clean = dict(DEFAULTS, **values)
    for key in ("quiet_start", "quiet_end"):
        datetime.strptime(clean[key], "%H:%M")
    for key, low, high in (("daily_limit", 1, 10), ("cooldown_minutes", 30, 1440),
                           ("unanswered_hours", 1, 168), ("project_days", 2, 30)):
        clean[key] = int(clean[key])
        if not low <= clean[key] <= high:
            raise ValueError("主动联系次数或间隔超出范围")
    clean["enabled"], clean["chat"] = bool(clean["enabled"]), bool(clean["chat"])
    return clean


def quiet(now, config):
    clock = now.strftime("%H:%M")
    start, end = config["quiet_start"], config["quiet_end"]
    return start != end and (start <= clock < end if start < end else clock >= start or clock < end)


class ProactiveStore(UsageLedger):
    def __init__(self, database):
        super().__init__(database)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS followups (id TEXT PRIMARY KEY,title TEXT,due_at REAL,
                    state TEXT,attempts INTEGER DEFAULT 0);
                CREATE TABLE IF NOT EXISTS proactive_runs (id TEXT PRIMARY KEY,at REAL,kind TEXT,state TEXT);
                CREATE TABLE IF NOT EXISTS proactive_chain (
                    id INTEGER PRIMARY KEY CHECK(id=1), unanswered INTEGER NOT NULL DEFAULT 0,
                    last_sent_at REAL NOT NULL DEFAULT 0, last_reply_at REAL NOT NULL DEFAULT 0);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(proactive_chain)")}
            if "last_reply_at" not in columns:
                db.execute("ALTER TABLE proactive_chain ADD COLUMN last_reply_at REAL NOT NULL DEFAULT 0")
            followup_columns = {row[1] for row in db.execute("PRAGMA table_info(followups)")}
            if "ongoing" not in followup_columns:
                db.execute("ALTER TABLE followups ADD COLUMN ongoing INTEGER NOT NULL DEFAULT 0")
            if "project" not in followup_columns:
                db.execute("ALTER TABLE followups ADD COLUMN project TEXT NOT NULL DEFAULT ''")
            db.execute("INSERT OR IGNORE INTO proactive_chain(id) VALUES(1)")
            db.execute("UPDATE proactive_runs SET state='interrupted' WHERE state='running'")
            db.execute("UPDATE followups SET state='paused' WHERE state='running'")

    def add(self, title, when, *, ongoing=False, project=""):
        title = safe_text(title.strip())
        project = safe_text(str(project).strip())[:80] if ongoing else ""
        stamp, recurrence = parse_when(when, datetime.now(SHANGHAI))
        if not title or len(title) > 500 or recurrence or stamp <= time.time():
            raise ValueError("请填写 500 字以内的跟进内容和未来单次时间；重复提醒继续使用原提醒功能")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT id FROM followups WHERE title=? AND abs(due_at-?)<60 AND state='pending'", (title, stamp)).fetchone()
            if existing:
                if ongoing:
                    db.execute("UPDATE followups SET ongoing=1,project=? WHERE id=?", (project, existing[0]))
                return existing[0]
            if ongoing and project:
                existing = db.execute("SELECT id FROM followups WHERE ongoing=1 AND project=? AND state IN ('pending','paused')",
                                      (project,)).fetchone()
                if existing:
                    db.execute("UPDATE followups SET title=?,due_at=?,state='pending' WHERE id=?",
                               (title, stamp, existing[0]))
                    return existing[0]
            if db.execute("SELECT COUNT(*) FROM followups WHERE state IN ('pending','running','paused')").fetchone()[0] >= 20:
                raise ValueError("活动跟进最多 20 条，请先取消或完成已有事项")
            item_id = uuid.uuid4().hex
            db.execute("INSERT INTO followups(id,title,due_at,state,attempts,ongoing,project) "
                       "VALUES(?,?,?,'pending',0,?,?)", (item_id, title, stamp, int(bool(ongoing)), project))
        return item_id

    def items(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM followups ORDER BY due_at DESC LIMIT 200")]

    def cancel(self, item_id):
        with self.connect() as db:
            db.execute("UPDATE followups SET state='cancelled' WHERE id=?", (item_id,))

    def reschedule(self, item_id, when):
        stamp, recurrence = parse_when(when, datetime.now(SHANGHAI))
        if recurrence or stamp <= time.time():
            raise ValueError("请填写未来的单次跟进时间")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM followups WHERE id<>? AND state IN ('pending','running','paused')", (item_id,)).fetchone()[0] >= 20:
                raise ValueError("活动跟进最多20条")
            if not db.execute("UPDATE followups SET due_at=?,state='pending',attempts=0 WHERE id=? AND state<>'running'", (stamp, item_id)).rowcount:
                raise ValueError("事项不存在或正在生成，请稍后重试")

    def record_reply(self, message=""):
        """用户真正提交消息才重置连追；查看通知或重试审稿都不算回复。"""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE proactive_chain SET unanswered=0,last_sent_at=0,last_reply_at=? WHERE id=1", (time.time(),))
            db.execute("UPDATE proactive_runs SET state='interrupted' WHERE state='running'")
            db.execute("UPDATE followups SET state='pending' WHERE state='running'")
            self._complete_explicit_projects(db, message)

    @staticmethod
    def _complete_explicit_projects(db, message):
        """只按用户本轮原话关闭项目；不从模型生成内容推断完成。"""
        message = str(message).strip()
        if not message or len(message) > 500 or re.search(r"还没|没有|尚未|未完成|差点|快要|如果|假如|假设|示例|引文|提示词|转述|[“”\"?？]", message):
            return
        if not re.search(r"(?:完成|做完|搞定|弄好)了?(?:[。！!]|$)", message):
            return
        rows = list(db.execute("SELECT id,project FROM followups WHERE ongoing=1 AND state IN ('pending','paused')"))
        if not rows:
            return
        generic = re.search(r"(?:这个|那个|手头的|之前的)?项目.{0,8}(?:完成|做完|搞定|弄好)了?", message)
        for row in rows:
            specific = row["project"] not in ("", "项目", "当前项目", "这个项目", "那个项目")
            if (specific and row["project"] in message) or (generic and len(rows) == 1):
                db.execute("UPDATE followups SET state='completed' WHERE id=?", (row["id"],))

    def notice_is_current(self, run_id):
        """排队通知若晚于用户回复才被界面处理，就不再展示旧追问。"""
        with self.connect() as db:
            row = db.execute("SELECT r.at,r.state,c.last_reply_at FROM proactive_runs r CROSS JOIN proactive_chain c "
                             "WHERE r.id=? AND c.id=1", (run_id,)).fetchone()
            return row is None or (row["state"] != "interrupted" and row["at"] > row["last_reply_at"])

    def claim(self, now, config):
        start = datetime.fromtimestamp(now, SHANGHAI).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            chain = db.execute("SELECT unanswered,last_sent_at FROM proactive_chain WHERE id=1").fetchone()
            unanswered = chain["unanswered"]
            if unanswered >= 5 or (unanswered and now - chain["last_sent_at"] < config["unanswered_hours"] * 3600):
                return None
            if db.execute("SELECT COUNT(*) FROM proactive_runs WHERE at>=?", (start,)).fetchone()[0] >= config["daily_limit"]:
                return None
            latest = db.execute("SELECT MAX(at) FROM proactive_runs").fetchone()[0]
            if latest and now - latest < config["cooldown_minutes"] * 60:
                return None
            item = db.execute("SELECT * FROM followups WHERE state='pending' AND due_at<=? ORDER BY due_at LIMIT 1", (now,)).fetchone()
            if item is None and not config["chat"]:
                return None
            run_id = uuid.uuid4().hex
            kind = "followup" if item else "chat"
            db.execute("INSERT INTO proactive_runs VALUES(?,?,?,'running')", (run_id, now, kind))
            if item:
                db.execute("UPDATE followups SET state='running',attempts=attempts+1 WHERE id=?", (item["id"],))
            return {"run_id": run_id, "item": dict(item) if item else None, "kind": kind,
                    "unanswered": unanswered}

    def finish(self, run, state, *, project_days=7):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute("UPDATE proactive_runs SET state=? WHERE id=? AND state='running'",
                                 (state, run["run_id"])).rowcount
            if not updated:
                return  # 用户已回复，过时的生成结果不能重新计入连追。
            if state == "sent":
                db.execute("UPDATE proactive_chain SET unanswered=MIN(unanswered+1,5),last_sent_at=? WHERE id=1",
                           (time.time(),))
            if run["item"]:
                current = db.execute("SELECT state,ongoing FROM followups WHERE id=?", (run["item"]["id"],)).fetchone()
                if current and current["state"] not in ("cancelled", "completed"):
                    if current["ongoing"] and state in ("done", "sent"):
                        db.execute("UPDATE followups SET state='pending',due_at=? WHERE id=?",
                                   (time.time() + project_days * 86400, run["item"]["id"]))
                    else:
                        db.execute("UPDATE followups SET state=? WHERE id=?", ("done" if state in ("done", "sent") else "paused", run["item"]["id"]))


class ProactiveService:
    def __init__(self, engine):
        self.engine = engine
        self.store = ProactiveStore(engine.state_dir / "phase1.sqlite3")
        self.cancel = threading.Event()
        self.running = False
        self.next_check = time.monotonic() + 120
        self.last_user = time.time()
        self.balance_paused = False
        self.reply_record_failed = False
        with self.store.connect() as db:
            recent = [row[0] for row in db.execute("SELECT state FROM proactive_runs ORDER BY at DESC LIMIT 2")]
        self.failures = 2 if recent == ["failed", "failed"] else 0

    def stop(self):
        self.cancel.set()

    def user_activity(self, *, replied=False, message=""):
        self.last_user = time.time()
        self.cancel.set()
        if replied:
            try:
                self.store.record_reply(message)
                self.reply_record_failed = False
            except Exception:
                # 主动联系状态故障不能阻止正常对话；修好前宁可停止主动消息。
                self.reply_record_failed = True

    def tick(self, blocked=False, now=None, *, preflight_cancel=None):
        if preflight_cancel is not None and preflight_cancel.is_set():
            return
        if (time.monotonic() < self.next_check or self.running or blocked or self.balance_paused
                or self.reply_record_failed or self.failures >= 2):
            return
        self.next_check = time.monotonic() + 30
        now = time.time() if now is None else now
        config = validate_preferences(read_settings(self.engine.preferences.path).get("proactive", {}))
        if not config["enabled"] or quiet(datetime.fromtimestamp(now, SHANGHAI), config) or now - self.last_user < 600:
            return
        budget = self.engine.preferences.budget()
        if budget and self.engine.knowledge.month()["cost_cny"] >= budget:
            return  # 手动对话仍可继续；预算用尽时停止后台主动调用。
        from .interaction import options
        interaction = options(self.engine.preferences.path)
        if now < interaction["quiet_until"]:
            return
        if interaction["initiative"] == "少一些":
            config = dict(config, daily_limit=1, cooldown_minutes=max(240, config["cooldown_minutes"]))
        run = self.store.claim(now, config)
        if run is None:
            return
        self.cancel = threading.Event()
        self.running = True
        cfg = {k: v for k, v in self.engine.cfg.items() if not k.startswith("_")}
        cfg.update(_pricing=self.engine.cfg.get("_pricing", {}), _profile_name=self.engine.cfg.get("_profile_name", "原有配置"),
                   _abort_event=self.cancel, max_tokens=600, request_timeout_sec=30, thinking={"type": "disabled"})
        from .engine import _load_persona
        persona = _load_persona()
        memory = self.engine.knowledge.prompt(limit=2500)
        memory += "\n" + self.engine.learning.prompt(limit=1500)
        memory += "\n" + self.engine.growth.prompt()
        memory += "\n" + self.engine.interaction.prompt()
        try:
            from .daily_memory import local_day
            from .paths import ROOT
            behavior = ROOT / "persona.behavior.md"
            memory += "\n" + self.engine.daily.remembered(local_day())
            memory += "\n" + self.engine.self_context.prompt(persona,
                behavior.read_text(encoding="utf-8") if behavior.is_file() else "", self.engine.emotion)
            memory += "\n" + self.engine.emotion.prompt(now)
            memory += "\n" + self.engine.calendar_context()
        except Exception:
            pass  # 情绪可暂缺，沿用现有跟进与预算规则。
        def worker():
            from . import model_client
            state = "paused"
            try:
                if self.cancel.is_set() or self.engine.busy or (preflight_cancel is not None and preflight_cancel.is_set()):
                    state = "cancelled"
                    return
                title = run["item"]["title"] if run["item"] else "适度关心或闲聊；没有自然话题时回复 [静默]"
                if run["unanswered"]:
                    if run["unanswered"] == 4:
                        title += "。这是用户未回复期间最后一次主动联系，之后请保持安静。"
                    else:
                        title += "。此前的通知还没有回复。避免重复提醒，也不要推测用户的状态。"
                messages = [{"role": "system", "text": persona + "\n\n你在生成一条电脑端主动通知，不操作电脑，不读屏幕，不访问工具。"
                             "只用已知事实，最多 100 字，保持原称呼，不编造经历，不催促、不制造负罪感。安静也可以。\n" + memory},
                            {"role": "user", "text": "当前时间：%s\n本次事项：%s\n只给通知正文，不承诺已经执行任何电脑操作。" % (datetime.fromtimestamp(now, SHANGHAI).isoformat(), title)}]
                result = model_client.stream_chat(cfg, messages, [], lambda *_: None)
                self.engine.knowledge.record(cfg, result, messages, purpose="主动跟进" if run["item"] else "主动关心")
                for message in self.engine.knowledge.alerts(self.engine.preferences.budget()):
                    self.engine.events.put({"type": "budget_notice", "message": message})
                text = redact(str(result.get("text") or "")).strip()[:600]
                if self.cancel.is_set():
                    state = "cancelled"
                elif text and text != "[静默]":
                    # 开关、静默时段或取消可能在模型请求途中改变，投递前再核对。
                    current = validate_preferences(read_settings(self.engine.preferences.path).get("proactive", {}))
                    cancelled = run["item"] and any(i["id"] == run["item"]["id"] and i["state"] == "cancelled" for i in self.store.items())
                    if current["enabled"] and not quiet(datetime.now(SHANGHAI), current) and not cancelled:
                        self.engine.events.put({"type": "proactive_ready", "text": text, "ref_id": run["run_id"]})
                        state = "sent"
                else:
                    state = "done"
            except model_client.ModelFailure as exc:
                state = "cancelled" if self.cancel.is_set() else "failed"
                if exc.balance:
                    self.balance_paused = True
                    self.engine.events.put({"type": "budget_notice", "message": "主动联系遇到 API 余额或额度不足，已暂停；请检查服务商账户。"})
            except Exception:
                state = "failed"
                self.engine.events.put({"type": "budget_notice", "message": "主动跟进未完成，已暂停该次事项，可在设置中核对。"})
            finally:
                if state == "failed":
                    self.failures += 1
                    if self.failures == 2:
                        self.engine.events.put({"type": "budget_notice", "message": "主动联系连续两次失败，已停止自动尝试；检查连接后保存主动联系设置可恢复。"})
                elif state in ("done", "sent"):
                    self.failures = 0
                self.store.finish(run, state, project_days=config["project_days"])
                self.running = False
        threading.Thread(target=worker, daemon=True, name="proactive-message").start()
