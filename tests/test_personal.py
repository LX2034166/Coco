"""提醒的时间解析、并发去重、重启补发和任务状态，全部使用临时数据库。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from butler.personal import PersonalStore, parse_reminder, parse_when


class PersonalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "personal.sqlite3"
        self.store = PersonalStore(self.path)
        self.now = datetime(2026, 10, 24, 10, 0, tzinfo=timezone(timedelta(hours=8)))

    def tearDown(self):
        self.tmp.cleanup()

    def test_chinese_and_absolute_times(self):
        for value, expected in (("十分钟后", self.now + timedelta(minutes=10)),
                                ("半小时后", self.now + timedelta(minutes=30)),
                                ("明天下午三点", self.now.replace(day=25, hour=15)),
                                ("后天9:05", self.now.replace(day=26, hour=9, minute=5)),
                                ("明天三点半", self.now.replace(day=25, hour=3, minute=30)),
                                ("下周五15:00", self.now.replace(day=30, hour=15)),
                                ("2026-10-25 15:00", self.now.replace(day=25, hour=15))):
            with self.subTest(value=value):
                self.assertEqual(parse_when(value, self.now)[0], expected.timestamp())

    def test_recurrence_and_invalid_dates(self):
        self.assertEqual(parse_when("每天09:00", self.now), (self.now.replace(day=25, hour=9).timestamp(), "daily"))
        self.assertEqual(parse_when("每周五15:00", self.now)[1], "weekly")
        for value in ("今天09:00", "明天25:00", "明天下午15点", "2月30日15:00", "下午", "0分钟后", "明天15:99", "周八15:00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_when(value, self.now)

    def test_natural_reminder_intent(self):
        for text in ("十分钟后提醒我喝水", "提醒我十分钟后喝水", "请帮我十分钟后提醒我喝水"):
            item = parse_reminder(text, self.now)
            self.assertEqual(item["title"], "喝水")
            self.assertEqual(item["due_at"], self.now.timestamp() + 600)
        self.assertEqual(parse_reminder("添加待办：整理材料")["due_at"], None)
        self.assertIsNone(parse_reminder("总结这份文件"))
        with self.assertRaises(ValueError):
            parse_reminder("提醒我喝水", self.now)

    def test_restart_and_concurrent_due_delivery(self):
        base = self.now.timestamp()
        item = self.store.add_reminder("喝水", base + 100)
        self.store.add_reminder("没有时间的待办")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: PersonalStore(self.path).due_notices(base + 200), range(4)))
        self.assertEqual(sum(len(items) for items in results), 1)
        restarted = PersonalStore(self.path)
        self.assertEqual(restarted.due_notices(base + 300), [])
        self.assertEqual(len(restarted.notices(unread_only=True)), 1)
        restarted.update_reminder(item["id"], "snooze", now=base + 300)
        self.assertEqual(restarted.due_notices(base + 899), [])
        self.assertEqual(len(restarted.due_notices(base + 900)), 1)
        restarted.update_reminder(item["id"], "done")
        self.assertEqual(len(restarted.reminders()), 1)

    def test_recurring_missed_reminder_keeps_next_today(self):
        original = self.now.replace(day=20, hour=15)
        self.store.add_reminder("日报", original.timestamp(), "daily")
        self.assertEqual(len(self.store.due_notices(self.now.timestamp())), 1)
        self.assertEqual(self.store.reminders()[0]["due_at"], self.now.replace(hour=15).timestamp())
        self.assertEqual(self.store.due_notices(self.now.timestamp()), [])

    def test_cancel_and_todo(self):
        item = self.store.add_reminder("检查材料")
        self.assertFalse(self.store.due_notices(10**10))
        self.store.update_reminder(item["id"], "cancelled")
        self.assertEqual(self.store.reminders(), [])
        with self.assertRaises(ValueError):
            self.store.update_reminder(item["id"], "snooze")

    def test_snoozing_repeat_does_not_shift_regular_schedule(self):
        stamp = self.now.timestamp()
        item = self.store.add_reminder("日报", stamp + 1800, "daily")
        self.store.update_reminder(item["id"], "snooze", now=stamp)
        items = self.store.reminders()
        self.assertEqual(len(items), 2)
        self.assertEqual(next(r for r in items if r["id"] == item["id"])["due_at"], stamp + 1800)
        self.assertEqual(next(r for r in items if r["id"] != item["id"])["due_at"], stamp + 600)

    def test_invalid_timestamp_cannot_break_reminder_service(self):
        for stamp in (float("nan"), float("inf"), 1e30):
            with self.assertRaises(ValueError):
                self.store.add_reminder("无效时间", stamp)

    def test_task_finish_once_and_recovery_cutoff(self):
        finished = self.store.start_task("整理", "s1")
        notice = self.store.finish_task(finished, "completed", "文件在工作目录")
        self.assertEqual(notice["kind"], "task")
        self.assertIsNone(self.store.finish_task(finished, "failed", "重复事件"))
        old = self.store.start_task("上次未结束", "s2")
        with self.store.connect() as db:
            db.execute("UPDATE tasks SET created_at=100 WHERE id=?", (old,))
        current = self.store.start_task("本次正在运行", "s3")
        self.assertEqual(self.store.recover_tasks(before=200), 1)
        states = {row["id"]: row["state"] for row in self.store.tasks()}
        self.assertEqual(states[old], "interrupted")
        self.assertEqual(states[current], "running")
        self.assertEqual(self.store.recover_tasks(before=200), 0)


if __name__ == "__main__":
    unittest.main()
