"""与独立记忆关联的周期日程；日程仅证明计划，不证明实际位置。"""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import re
import time
import uuid

from .knowledge import safe_text
from .preferences import UsageLedger

SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")


def fingerprint(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def validate(values):
    fields = {"title", "weekdays", "start", "end", "valid_from", "valid_until", "skip_dates", "interval_weeks"}
    if not isinstance(values, dict) or set(values) - fields:
        raise ValueError("日程字段无效")
    clean = {key: str(values.get(key, "")).strip() for key in fields - {"interval_weeks"}}
    safe_text(json.dumps(clean, ensure_ascii=False))
    if not 1 <= len(clean["title"]) <= 80:
        raise ValueError("日程名称须为1～80字")
    days = clean["weekdays"].replace("，", ",").split(",")
    if not days or any(day.strip() not in "1234567" or len(day.strip()) != 1 for day in days):
        raise ValueError("星期请填1～7，以逗号分隔；1表示周一")
    clean["weekdays"] = ",".join(sorted(set(day.strip() for day in days)))
    for key in ("start", "end"):
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clean[key]):
            raise ValueError("时间须为24小时制HH:MM")
    if clean["start"] == clean["end"]:
        raise ValueError("起止时间不能相同；结束早于开始表示跨夜")
    for key in ("valid_from", "valid_until"):
        if clean[key]:
            clean[key] = date.fromisoformat(clean[key]).isoformat()
    if clean["valid_from"] and clean["valid_until"] and clean["valid_from"] > clean["valid_until"]:
        raise ValueError("截止日期不能早于生效日期")
    skip = [s.strip() for s in clean["skip_dates"].replace("，", ",").split(",") if s.strip()]
    if len(skip) > 366:
        raise ValueError("例外日期最多366个")
    clean["skip_dates"] = ",".join(sorted({date.fromisoformat(s).isoformat() for s in skip}))
    interval = values.get("interval_weeks", 1)
    if type(interval) is not int or interval not in (1, 2):
        raise ValueError("周期只支持每周或隔周")
    if interval == 2 and not clean["valid_from"]:
        raise ValueError("隔周日程须填写生效日期，作为起始周")
    clean["interval_weeks"] = interval
    return clean


class TemporalMemory(UsageLedger):
    def __init__(self, knowledge):
        self.knowledge = knowledge
        super().__init__(knowledge.path)
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS personal_schedules (id TEXT PRIMARY KEY, "
                       "note_id TEXT NOT NULL, rule TEXT NOT NULL, digest TEXT NOT NULL, updated REAL NOT NULL)")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS schedule_note ON personal_schedules(note_id)")

    def items(self):
        with self.connect() as db:
            rows = db.execute("SELECT s.*,n.body,n.archived FROM personal_schedules s "
                              "LEFT JOIN memory_notes n ON n.id=s.note_id ORDER BY s.updated DESC LIMIT 200").fetchall()
        return [dict(id=r["id"], note_id=r["note_id"], rule=json.loads(r["rule"]),
                     valid=r["archived"] == 0 and r["body"] is not None and fingerprint(r["body"]) == r["digest"])
                for r in rows]

    def save(self, values, schedule_id=""):
        rule = validate(values)
        body = "周期日程（仅为计划，不证明已经执行或身处该地；时区Asia/Shanghai）：" + json.dumps(rule, ensure_ascii=False)
        schedule_id = schedule_id or uuid.uuid4().hex
        now = datetime.now(SHANGHAI).isoformat()
        with self.connect() as db:
            old = db.execute("SELECT note_id FROM personal_schedules WHERE id=?", (schedule_id,)).fetchone()
            count = db.execute("SELECT count(*) FROM personal_schedules").fetchone()[0]
            if not old and count >= 200:
                raise ValueError("周期日程最多保留200项，请编辑已有日程")
            note_id = old[0] if old else uuid.uuid4().hex
            db.execute("INSERT INTO memory_notes VALUES(?,?,?,?,?,0) ON CONFLICT(id) DO UPDATE SET "
                       "category=excluded.category,title=excluded.title,body=excluded.body,updated_at=excluded.updated_at,archived=0",
                       (note_id, "当前事项", "日程 · " + rule["title"], body, now))
            db.execute("INSERT INTO note_versions VALUES(NULL,?,?,?,?,?,0)", (note_id, "日程 · " + rule["title"], "当前事项", body, now))
            db.execute("INSERT OR REPLACE INTO personal_schedules VALUES(?,?,?,?,?)",
                       (schedule_id, note_id, json.dumps(rule, ensure_ascii=False), fingerprint(body), time.time()))
        self._sync(note_id)
        return schedule_id

    def archive(self, schedule_id):
        item = next((r for r in self.items() if r["id"] == schedule_id), None)
        if item is None:
            raise ValueError("日程不存在")
        with self.connect() as db:
            row = db.execute("SELECT * FROM memory_notes WHERE id=?", (item["note_id"],)).fetchone()
            note = dict(row) if row is not None else None
        if note is None:
            raise ValueError("日程关联的记忆不存在")
        self.knowledge.save_note(note["category"], note["title"], note["body"], note["id"], archived=True)

    def _sync(self, note_id):
        if self.knowledge.rag is not None:
            try:
                self.knowledge.rag.sync_legacy(note_id)
            except Exception:
                from .logsetup import get_logger
                get_logger("temporal_memory").exception("日程已保存，个人库索引等待后台同步")

    def context(self, now=None):
        now = datetime.now(SHANGHAI) if now is None else now.astimezone(SHANGHAI)
        found = []
        for item in self.items():
            if not item["valid"]:
                continue
            r = item["rule"]
            for offset in (0, -1):
                day = now.date() + timedelta(days=offset)
                value = day.isoformat()
                if (str(day.isoweekday()) not in r["weekdays"].split(",") or value in r["skip_dates"].split(",")
                        or r["valid_from"] and value < r["valid_from"] or r["valid_until"] and value > r["valid_until"]):
                    continue
                if r["interval_weeks"] == 2:
                    anchor = date.fromisoformat(r["valid_from"])
                    monday = day - timedelta(days=day.weekday())
                    first = anchor - timedelta(days=anchor.weekday())
                    if ((monday - first).days // 7) % 2:
                        continue
                start = datetime.fromisoformat(value + "T" + r["start"]).replace(tzinfo=SHANGHAI)
                end = datetime.fromisoformat(value + "T" + r["end"]).replace(tzinfo=SHANGHAI)
                if end <= start:
                    end += timedelta(days=1)
                current = start <= now < end
                if current or offset == 0:
                    found.append(dict(id="legacy:" + item["note_id"], title=r["title"], start=start.isoformat(),
                                      end=end.isoformat(), state="按计划处于时段内" if current else "当天原定安排"))
        header = ("# 当前时间与日程依据\n" + now.isoformat(timespec="minutes") + " · 星期" + "一二三四五六日"[now.weekday()] + "\n"
                  "以下仅是已保存的计划，不证明实际到场、醒睡或位置。用户本轮明说、请假/停课/临时变化优先。"
                  "没有作息证据不要猜刚醒；问句中的预设也需要依据。\n")
        return header + json.dumps(found[:20], ensure_ascii=False)
