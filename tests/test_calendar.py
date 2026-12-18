"""按日期日历、权限和对话集成；模拟模型，不调用真实API。"""
import json
import sqlite3
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_learning import EngineFixture
from butler import model_client
from butler.calendar_store import options, save_options, validate
from butler.calendar_tools import dispatch, explicit, clocks_in, relevant
from butler.preferences import update_settings
from butler.temporal_memory import SHANGHAI


class FixedTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 11, 4, 10, 0, tzinfo=SHANGHAI)


class CalendarTests(EngineFixture):
    def setUp(self):
        super().setUp()
        self.store = self.engine.calendar

    def event(self, **values):
        return dict(dict(date="2026-11-04", title="看医生", start="15:00", end="", period="", note="", status="planned"), **values)

    def at(self, stamp):
        return datetime.fromisoformat(stamp).replace(tzinfo=SHANGHAI)

    def test_day_crud_notes_versions_and_optimistic_conflict(self):
        item = self.store.write("save", self.event())
        new = self.store.write("save", {"date": "2026-11-05", "start": "16:00"}, key=item["id"], version=item["version"])
        self.assertEqual(self.store.day("2026-11-04")["items"], [])
        self.assertEqual(self.store.day("2026-11-05")["items"][0]["start"], "16:00")
        with self.assertRaises(ValueError):
            self.store.write("cancel", {}, key=item["id"], version=item["version"])
        cancelled = self.store.write("cancel", {}, key=new["id"], version=new["version"])
        self.assertEqual(cancelled["status"], "cancelled")
        self.store.write("note", {"date": "2026-11-04", "note": "今天请假"}, version="0")
        with self.assertRaises(ValueError):
            self.store.write("note", {"date": "2026-11-04", "note": "旧说明"}, version="0")
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM calendar_versions").fetchone()[0], 4)

    def test_duplicate_delivery_is_idempotent_and_operation_cannot_change(self):
        a = self.store.write("save", self.event(), operation="turn:one")
        b = self.store.write("save", self.event(), operation="turn:one")
        self.assertEqual(a, b)
        self.assertEqual(len(self.store.day("2026-11-04")["items"]), 1)
        with self.assertRaises(ValueError):
            self.store.write("save", self.event(title="不同安排"), operation="turn:one")
        self.store.write("save", self.event(), operation="turn:duplicate")
        with self.assertRaises(ValueError):
            self.store.write("save", self.event(title="不同安排"), operation="turn:duplicate")

    def test_interrupted_write_rolls_back(self):
        current = Mock(side_effect=[True, False])
        with self.assertRaises(ValueError):
            self.store.write("save", self.event(), operation="interrupted", is_current=current)
        self.assertEqual(self.store.day("2026-11-04")["items"], [])
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM calendar_operations").fetchone()[0], 0)

    def test_midnight_overnight_and_actual_completion_are_distinct(self):
        item = self.store.write("save", self.event(title="夜间学习", start="23:00", end="01:00"))
        self.assertIn("按计划在此时段", self.store.context(self.at("2026-11-05T00:30")))
        self.assertNotIn("夜间学习", self.store.context(self.at("2026-11-05T01:00")))
        self.assertIn("今日计划", self.store.context(self.at("2026-11-04T22:00")))
        self.store.write("save", self.event(title="课程", start="09:00", end="10:00"))
        text = self.store.context(self.at("2026-11-04T10:00"))
        self.assertIn("计划时间已过", text)
        self.assertNotIn("已明确完成", text)
        self.store.write("complete", {}, key=item["id"], version=item["version"])
        self.assertIn("已明确完成", self.store.context(self.at("2026-11-04T23:30")))

    def test_periodic_single_day_override_does_not_change_other_dates(self):
        self.engine.temporal.save(dict(title="课程", weekdays="3", start="09:00", end="12:00", interval_weeks=1))
        old = self.store.day("2026-11-04")["items"][0]
        new = self.store.write("save", {"date": "2026-11-05", "start": "10:00"}, key=old["id"], version=old["version"])
        self.assertEqual(self.store.day("2026-11-04")["items"], [])
        self.assertEqual(self.store.day("2026-11-05")["items"][0]["id"], new["id"])
        self.assertEqual(self.store.day("2026-11-11")["items"][0]["start"], "09:00")
        with self.assertRaises(ValueError):
            self.store.write("cancel", {}, key=old["id"], version=old["version"])

    def test_unknown_time_and_long_notes_are_not_invented_or_fully_injected(self):
        self.store.write("save", self.event(start="", period="下午", note="长备注"*300))
        text = self.store.context(self.at("2026-11-04T10:00"))
        self.assertIn("下午 看医生", text)
        self.assertNotIn("15:00", text)
        self.assertNotIn("长备注", text)
        self.store.write("note", {"date": "2026-11-04", "note": "补充"*200}, version="0")
        self.assertIn("其余可查日历", self.store.context(self.at("2026-11-04T10:00")))

    def test_invalid_data_and_disabled_settings(self):
        for change in (dict(date="2026-02-30"), dict(start="25:00"), dict(start="", end="16:00"),
                       dict(title=""), dict(status="pending"), dict(note="x"*2001), dict(unexpected="x"), dict(period="上午")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.store.write("save", self.event(**change))
        save_options(self.store.settings_path, enabled=True, include_today=False)
        self.assertEqual(self.store.context(), "")
        self.assertEqual(options(self.store.settings_path)["include_today"], False)

    def test_prompt_refresh_uses_current_calendar_and_locked_db_is_not_empty_day(self):
        self.assertIn("当天未登记", self.engine.calendar_context())
        day = datetime.now(SHANGHAI).date().isoformat()
        self.store.write("save", self.event(date=day, title="新安排"))
        self.assertIn("新安排", self.engine.calendar_context())
        db = sqlite3.connect(self.store.path)
        try:
            db.execute("BEGIN EXCLUSIVE")
            with self.assertLogs("coco.engine", level="WARNING"):
                text = self.engine.calendar_context()
            self.assertIn("暂未读取", text)
            self.assertNotIn("当天未登记", text)
        finally:
            db.rollback()
            db.close()

    def runtime(self, request, ask=None, **extra):
        cfg = dict(_calendar_store=self.store, _calendar_enabled=True, _calendar_current=lambda: True,
                   _user_request=request, _visual_task_id="calendar-turn", **extra)
        return SimpleNamespace(cfg=cfg, depth=0, abort=self.engine._abort, _ask=ask)

    def test_explicit_user_statement_saves_without_confirmation_and_is_idempotent(self):
        request = "我明天下午三点看医生"
        rt = self.runtime(request, Mock(side_effect=AssertionError("明确交代不应重复询问")))
        args = dict(action="save", values=self.event(date="2026-11-05"), evidence=request)
        with patch("butler.calendar_tools.datetime", FixedTime):
            dispatch(rt, "calendar_write", args)
            dispatch(rt, "calendar_write", args)
        self.assertEqual(len(self.store.day("2026-11-05")["items"]), 1)
        self.assertIn("15:00", clocks_in(request))

    def test_guesses_require_specific_confirmation_and_rejection_never_writes(self):
        rt = self.runtime("我最近有点忙", Mock(return_value={"calendar_confirm": "不保存"}))
        args = dict(action="save", values=self.event(), evidence="我最近有点忙")
        with self.assertRaises(ValueError):
            dispatch(rt, "calendar_write", args)
        self.assertEqual(self.store.day("2026-11-04")["items"], [])
        rt._ask.return_value = {"calendar_confirm": "确认保存"}
        dispatch(rt, "calendar_write", args)
        self.assertEqual(self.store.day("2026-11-04")["items"][0]["source"], "confirmed")

    def test_false_quote_child_cancelled_or_private_off_cannot_write(self):
        args = dict(action="save", values=self.event(), evidence="我今天15:00看医生")
        for flag in ("quote", "child", "cancel", "privacy"):
            rt = self.runtime("普通消息")
            if flag == "child":rt.depth = 1
            if flag == "cancel":rt.abort.set()
            if flag == "privacy":update_settings({"personal_memory": {"enabled": False}}, self.store.settings_path)
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                dispatch(rt, "calendar_write", args)
            rt.abort.clear()
        self.assertEqual(self.store.day("2026-11-04")["items"], [])

    def test_quoted_material_and_fabricated_time_are_not_direct_authorization(self):
        now = FixedTime.now()
        for request, evidence, event in [
                ('请总结下面原文：我今天15:00看医生', '我今天15:00看医生', self.event()),
                ('我今天下午看医生', '我今天下午看医生', self.event()),
                ('我2027年11月4日15:00看医生', '我2027年11月4日15:00看医生', self.event()),
                ('我今天15:00看医生，可能吧', '我今天15:00看医生', self.event())]:
            self.assertFalse(explicit("save", event, None, evidence, request, now))
        self.assertIn("15:30", clocks_in("明天下午3点30分"))
        self.assertIn("15:00", clocks_in("下午3:00"))
        self.assertIn("16:30", clocks_in("明天下午三点半到四点半看医生"))
        self.assertTrue(relevant("我下午三点看医生"))

    def test_same_turn_access_and_calendar_switch_are_checked_before_writes(self):
        rt = self.runtime("我今天15:00看医生", Mock(return_value={"calendar_confirm": "确认保存"}))
        rt.cfg["_calendar_current"] = lambda: False
        with self.assertRaises(ValueError):
            dispatch(rt, "calendar_read", {"date": "2026-11-04"})
        rt.cfg["_calendar_current"] = lambda: True
        save_options(self.store.settings_path, enabled=False, include_today=True)
        with self.assertRaises(ValueError):
            dispatch(rt, "calendar_read", {"date": "2026-11-04"})

    def test_calendar_tool_returns_bounded_brief_then_explicit_full_notes(self):
        item = self.store.write("save", self.event(note="完整备注"*200))
        self.store.write("note", dict(date="2026-11-04", note="完整当天说明"*100), version="0")
        rt = self.runtime("查询日历")
        brief = json.loads(dispatch(rt, "calendar_read", {"date": "2026-11-04"}))
        self.assertNotIn("完整备注", str(brief))
        self.assertLess(len(brief["note"]), 200)
        full = json.loads(dispatch(rt, "calendar_read", {"date": "2026-11-04", "id": item["id"]}))
        self.assertEqual(full["note"], "完整备注"*200)
        day = json.loads(dispatch(rt, "calendar_read", {"date": "2026-11-04", "id": "day"}))
        self.assertEqual(day["note"], "完整当天说明"*100)


class CalendarTurnTests(EngineFixture):
    def setUp(self):
        super().setUp()
        self.engine.cfg = dict(model="fake", workspace=str(self.dir), tools_enabled=True, max_steps=4)

    def test_tool_write_refreshes_same_turn_prompt_without_an_extra_calendar_model(self):
        request = "我今天下午三点看医生"
        date_value = datetime.now(SHANGHAI).date().isoformat()
        calls = []
        def fake(cfg, messages, tools, event):
            calls.append(messages)
            if len(calls) == 1:
                self.assertIn("calendar_write", [s["function"]["name"] for s in tools])
                args = dict(action="save", values=dict(date=date_value, title="看医生", start="15:00"), evidence=request)
                return dict(text="", tool_calls=[dict(id="calendar1", name="calendar_write", args_json=json.dumps(args, ensure_ascii=False))])
            self.assertIn("日历已保存", str(messages[-1]))
            self.assertIn("看医生", messages[0]["text"])
            return dict(text="记好了。", tool_calls=[])
        with patch.object(model_client, "stream_chat", side_effect=fake):
            self.engine.submit(request)
            self.finish()
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.engine.calendar.day(date_value)["items"][0]["title"], "看医生")
        self.assertFalse(self.engine._turn_errors)

    def test_plain_chat_gets_today_context_but_not_calendar_tool_schemas(self):
        today = datetime.now(SHANGHAI).date().isoformat()
        self.engine.calendar.write("save", dict(date=today, title="当天课程", period="下午"))
        def fake(cfg, messages, tools, event):
            self.assertIn("当天课程", messages[0]["text"])
            self.assertNotIn("calendar_write", [s["function"]["name"] for s in tools])
            return dict(text="我在听。", tool_calls=[])
        with patch.object(model_client, "stream_chat", side_effect=fake) as model:
            self.engine.submit("你好")
            self.finish()
        self.assertEqual(model.call_count, 1)

    def test_reviewer_reads_new_calendar_and_version_after_mid_request_edit(self):
        from butler.reply_review import ReplyReviewer
        self.engine._user_request, self.engine._visual_task_id = "我今天上课吗", "review-turn"
        today = datetime.now(SHANGHAI).date().isoformat()
        reviewer = ReplyReviewer(self.engine, dict(mode="strict", timeout_sec=25))
        calls = []
        def fake(cfg, messages, tools, event):
            calls.append(messages)
            if len(calls) == 1:
                self.engine.calendar.write("save", dict(date=today, title="下午课程", period="下午"))
            else:
                self.assertIn("下午课程", messages[-1]["text"])
            return dict(text='{"action":"pass","issues":[]}', tool_calls=[])
        with patch.object(model_client, "stream_chat", side_effect=fake):
            self.assertEqual(reviewer("需要核对的草稿", []), "需要核对的草稿")
        self.assertEqual(len(calls), 2)
