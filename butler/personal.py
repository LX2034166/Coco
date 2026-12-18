"""本机提醒、待办、任务和通知。SQLite 事务保证到期提醒不会重复入箱。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import math
import re
import sqlite3
import time
from pathlib import Path
from uuid import uuid4

from .logsetup import redact
from .paths import DATA_DIR


def _number(value: str) -> int:
    if value.isdigit():
        return int(value)
    digits = dict(zip("零一二三四五六七八九两", (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 2)))
    if value == "半":
        return 30
    if "十" in value:
        left, right = value.split("十", 1)
        return digits.get(left, 1) * 10 + digits.get(right, 0)
    if value in digits:
        return digits[value]
    raise ValueError("时间数字看不懂，请用数字，例如 15:30")


def parse_when(value: str, now: datetime | None = None) -> tuple[float, str]:
    """支持 ISO 日期、明天下午三点、周五15:00、十分钟后、每天09:00。"""
    now = now or datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    text = value.strip().replace("：", ":")
    recurrence = "daily" if "每天" in text else "weekly" if "每周" in text else ""
    relative = re.fullmatch(r"([\d零一二三四五六七八九十两]+|半)(分钟|小时|天)后", text)
    if relative:
        number, unit = relative.groups()
        delay = (0.5 if number == "半" else _number(number)) * {"分钟": 60, "小时": 3600, "天": 86400}[unit]
        if not 60 <= delay <= 366 * 86400:
            raise ValueError("提醒间隔需要在 1 分钟到 366 天之间")
        return now.timestamp() + delay, ""
    try:
        due = datetime.fromisoformat(text)
    except ValueError:
        due = None
    if due is not None:
        if due.tzinfo is None:
            due = due.replace(tzinfo=now.tzinfo)
        if due <= now:
            raise ValueError("提醒时间已过去，请选未来的时间")
        return due.timestamp(), ""

    clock = re.search(r"(?:(上午|下午|晚上|中午|早上)\s*)?(\d{1,2}):([0-5]\d)", text)
    if clock:
        period, hour, minute = clock.groups()
        hour, minute = int(hour), int(minute)
    else:
        clock = re.search(r"(?:(上午|下午|晚上|中午|早上)\s*)?([\d零一二三四五六七八九十两]+)[点时](?:([\d零一二三四五六七八九十两]+)分?|半)?", text)
        if not clock:
            raise ValueError("请写明时分，例如 明天下午三点、10分钟后、2026-11-01 15:30")
        period, hour, minute = clock.groups()
        hour = _number(hour)
        minute = 30 if clock.group(0).endswith("半") else _number(minute) if minute else 0
    if period:
        if not 1 <= hour <= 12:
            raise ValueError("上午／下午请使用 1 到 12 点")
        if period in ("下午", "晚上", "中午") and hour < 12:
            hour += 12
        elif period in ("上午", "早上") and hour == 12:
            hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("时分超出范围")
    rest = (text[:clock.start()] + text[clock.end():]).strip()
    rest = rest.removesuffix("的").strip()
    due = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    explicit_day = False
    if rest in ("明天", "后天", "今天", "每天", ""):
        days = {"明天": 1, "后天": 2}.get(rest, 0)
        due += timedelta(days=days)
        explicit_day = rest in ("今天", "明天", "后天")
    elif match := re.fullmatch(r"(下周|每周|周|星期)([一二三四五六日天])", rest):
        prefix, weekday = match.groups()
        target = "一二三四五六日".index("日" if weekday == "天" else weekday)
        delta = target - now.weekday()
        if prefix == "下周":
            delta += 7
        elif delta < 0 or (delta == 0 and due <= now):
            delta += 7
        due += timedelta(days=delta)
        explicit_day = True
    elif match := re.fullmatch(r"(\d{1,2})月(\d{1,2})[日号]?", rest):
        month, day = map(int, match.groups())
        try:
            due = due.replace(month=month, day=day)
        except ValueError as exc:
            raise ValueError("日期不存在") from exc
        explicit_day = True
    else:
        raise ValueError("时间格式看不懂，请使用 明天15:00 或完整日期时间")
    if due <= now:
        if explicit_day:
            raise ValueError("提醒时间已过去，请选未来的时间")
        due += timedelta(days=1)
    return due.timestamp(), recurrence


def parse_reminder(text: str, now: datetime | None = None) -> dict | None:
    """只截获完整的提醒／待办创建指令，其他对话仍交给模型。"""
    text = text.strip().rstrip("。！!")
    if match := re.fullmatch(r"(?:添加|新增|创建)?待办[：:\s]+(.+)", text):
        return {"title": match[1].strip(), "due_at": None, "recurrence": ""}
    if "提醒我" not in text:
        return None
    if not re.match(r"^(?:请帮我|帮我|请)?(?:提醒我|今天|明天|后天|每天|每周|下周|周|星期|上午|下午|晚上|早上|中午|[\d一二三四五六七八九十两半])", text):
        return None
    when, title = text.split("提醒我", 1)
    when = re.sub(r"^(?:请帮我|帮我|请)", "", when).strip(" ，,")
    if not when:
        match = re.match(r"(.+?(?:分钟后|小时后|天后|\d{1,2}:\d{2}|[点时](?:半|[\d一二三四五六七八九十]+分)?))[，,\s]*(.+)", title)
        if not match:
            raise ValueError("请写明提醒时间，例如 十分钟后提醒我喝水")
        when, title = match.groups()
    title = title.strip(" ，,：:")
    if not title:
        raise ValueError("请写明要提醒的事情")
    due_at, recurrence = parse_when(when, now)
    return {"title": title, "due_at": due_at, "recurrence": recurrence}


class PersonalStore:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path) if path is not None else DATA_DIR / "personal.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS reminders (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, due_at REAL,
                    recurrence TEXT NOT NULL DEFAULT '', state TEXT NOT NULL DEFAULT 'pending',
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, session_id TEXT NOT NULL,
                    state TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS notices (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
                    title TEXT NOT NULL, body TEXT NOT NULL, ref_id TEXT NOT NULL,
                    created_at REAL NOT NULL, is_read INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS task_files (
                    task_id TEXT NOT NULL, path TEXT NOT NULL,
                    PRIMARY KEY(task_id, path)
                );
                CREATE INDEX IF NOT EXISTS reminders_due ON reminders(state, due_at);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def add_reminder(self, title: str, due_at: float | None = None, recurrence: str = "") -> dict:
        title = redact(title.strip())[:500]
        if not title or recurrence not in ("", "daily", "weekly"):
            raise ValueError("待办内容为空或重复规则不正确")
        if recurrence and due_at is None:
            raise ValueError("重复提醒必须有时间")
        if due_at is not None:
            try:
                due_at = float(due_at)
                if not math.isfinite(due_at):
                    raise ValueError("提醒时间无效")
                datetime.fromtimestamp(due_at).astimezone()
            except (ValueError, OverflowError, OSError, TypeError) as exc:
                raise ValueError("提醒时间无效或超出系统支持范围") from exc
        reminder_id = uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO reminders VALUES (?,?,?,?,?,?)",
                       (reminder_id, title, due_at, recurrence, "pending", time.time()))
        return {"id": reminder_id, "title": title, "due_at": due_at, "recurrence": recurrence}

    def reminders(self, include_done: bool = False) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM reminders " +
                              ("" if include_done else "WHERE state IN ('pending','notified') ") +
                              "ORDER BY due_at IS NULL, due_at, created_at LIMIT 200").fetchall()
            return [dict(row) for row in rows]

    def update_reminder(self, reminder_id: str, action: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self.connect() as db:
            if action == "snooze":
                original = db.execute("SELECT * FROM reminders WHERE id=? AND state IN ('pending','notified')", (reminder_id,)).fetchone()
                if original is not None and original["recurrence"]:
                    # 延后当前一次，保留每天／每周原本的触发时间。
                    result = db.execute("INSERT INTO reminders VALUES (?,?,?,?,?,?)",
                                        (uuid4().hex, original["title"], now + 600, "", "pending", now))
                else:
                    result = db.execute("UPDATE reminders SET state='pending',due_at=? WHERE id=? AND state IN ('pending','notified')",
                                        (now + 600, reminder_id))
            elif action in ("done", "cancelled"):
                result = db.execute("UPDATE reminders SET state=? WHERE id=? AND state IN ('pending','notified')", (action, reminder_id))
            else:
                raise ValueError("不支持的待办操作")
            if not result.rowcount:
                raise ValueError("待办不存在或已结束")
            db.execute("UPDATE notices SET is_read=1 WHERE kind='reminder' AND ref_id=?", (reminder_id,))

    def due_notices(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        notices = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for row in db.execute("SELECT * FROM reminders WHERE state='pending' AND due_at<=? ORDER BY due_at LIMIT 100", (now,)).fetchall():
                due = datetime.fromtimestamp(row["due_at"]).astimezone()
                body = "%s\n原定时间：%s" % (row["title"], due.strftime("%m-%d %H:%M"))
                notice = self._notice(db, "reminder", "提醒时间到了", body, row["id"], now)
                notices.append(notice)
                if row["recurrence"]:
                    days = 1 if row["recurrence"] == "daily" else 7
                    elapsed_days = max(0, (datetime.fromtimestamp(now).astimezone().date() - due.date()).days)
                    next_due = due + timedelta(days=(elapsed_days // days) * days)
                    if next_due.timestamp() <= now:
                        next_due += timedelta(days=days)
                    db.execute("UPDATE reminders SET due_at=? WHERE id=?", (next_due.timestamp(), row["id"]))
                else:
                    db.execute("UPDATE reminders SET state='notified' WHERE id=?", (row["id"],))
        return notices

    @staticmethod
    def _notice(db, kind, title, body, ref_id, stamp):
        title, body = redact(title), redact(body)[:8000]
        cur = db.execute("INSERT INTO notices(kind,title,body,ref_id,created_at) VALUES (?,?,?,?,?)",
                         (kind, title, body, ref_id, stamp))
        return {"id": cur.lastrowid, "kind": kind, "title": title, "body": body, "ref_id": ref_id}

    def start_task(self, title: str, session_id: str) -> str:
        task_id, stamp = uuid4().hex, time.time()
        with self.connect() as db:
            db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?)",
                       (task_id, redact(title)[:200], session_id, "running", "", stamp, stamp))
        return task_id

    def finish_task(self, task_id: str, state: str, detail: str,
                    summary: str | None = None, notify: bool = True) -> dict | None:
        """记录任务结束。summary 只用于通知正文（别把整段回复再抄一遍），notify=False 时只留任务记录。"""
        if state not in ("completed", "partial", "failed", "cancelled"):
            raise ValueError("任务结束状态不正确")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tasks WHERE id=? AND state='running'", (task_id,)).fetchone()
            if row is None:
                return None
            detail = redact(detail)[:8000]
            db.execute("UPDATE tasks SET state=?,detail=?,updated_at=? WHERE id=?", (state, detail, time.time(), task_id))
            if not notify:
                return None
            title = {"completed": "任务已结束", "partial": "任务部分完成", "failed": "任务失败", "cancelled": "任务已中断"}[state]
            body = row["title"] + "\n" + (detail if summary is None else redact(summary))
            return self._notice(db, "task", title, body, task_id, time.time())

    def recover_tasks(self, before: float | None = None) -> int:
        """只标记上次未完成的任务，绝不自动重放可能产生副作用的操作。"""
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT * FROM tasks WHERE state='running' AND created_at<?", (time.time() if before is None else before,)).fetchall()
            for row in rows:
                detail = "程序退出时任务尚未结束。请查看会话和实际文件后决定是否继续。"
                db.execute("UPDATE tasks SET state='interrupted',detail=?,updated_at=? WHERE id=?", (detail, time.time(), row["id"]))
                self._notice(db, "task", "有任务意外中断", row["title"] + "\n" + detail, row["id"], time.time())
            return len(rows)

    def tasks(self) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT 100")]

    def add_task_file(self, task_id: str, path: str) -> None:
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO task_files VALUES (?,?)", (task_id, path))

    def task_files(self, task_id: str) -> list[str]:
        with self.connect() as db:
            return [row["path"] for row in db.execute("SELECT path FROM task_files WHERE task_id=?", (task_id,))]

    def notices(self, unread_only: bool = False) -> list[dict]:
        with self.connect() as db:
            return [dict(row) for row in db.execute("SELECT * FROM notices " +
                    ("WHERE is_read=0 " if unread_only else "") + "ORDER BY id DESC LIMIT 100")]

    def mark_read(self, notice_id: int | None = None) -> None:
        with self.connect() as db:
            if notice_id is None:
                db.execute("UPDATE notices SET is_read=1")
            else:
                db.execute("UPDATE notices SET is_read=1 WHERE id=?", (notice_id,))
