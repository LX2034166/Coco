"""每日会话、重要记忆筛选及久别重逢的离线验证。"""
from datetime import datetime, timedelta
import json
from unittest.mock import Mock, patch

from test_learning import EngineFixture, DesktopTests as DesktopFixture
from butler import engine as engine_module, model_client
from butler.daily_memory import DailyMemory, NO_IMPORTANCE, reunion_prompt
from butler.memory_selection import MERGE_INSTRUCTION
from butler.engine import ButlerStore
from butler.message_queue import PendingMessages
import agent


class DailyTests(EngineFixture):
    def setUp(self):
        super().setUp()
        self.engine.store = ButlerStore(self.dir)
        agent.STORE = self.engine.store

    def enable_history(self):
        with self.engine.daily.connect() as db:
            db.execute("UPDATE daily_meta SET value='2026-01-01 00:00:00' WHERE name='start_at'")

    def session(self, session_id, day, text="重要承诺", **extra):
        data = {"id": session_id, "created_at": day + " 10:00:00", "updated_at": day + " 10:00:00",
                "title": "测试", "messages": [{"id": session_id + "-m", "role": "user", "text": text,
                    "created_at": day + " 10:00:00"}] if text else [], "todos": []}
        data.update(extra)
        folder = self.dir / "sessions"
        folder.mkdir(exist_ok=True)
        (folder / (session_id + ".json")).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data

    def restart(self):
        self.engine.session = None
        self.engine._session_day = None

    def reply(self, text, quote=None):
        """模拟的是协议，不以固定散文绕过来源和长度校验。"""
        def summarize(instruction, request):
            if instruction == MERGE_INSTRUCTION:
                candidates = json.loads(request.split("候选条目：", 1)[1])
                return json.dumps({"keep": list(candidates)[:5]}, ensure_ascii=False)
            prior = json.loads(request.split("此前条目：", 1)[1].split("\n已有长期记忆", 1)[0])
            if text == NO_IMPORTANCE:
                return json.dumps({"items": [], "keep": list(prior)}, ensure_ascii=False)
            records = [json.loads(line) for line in request.split("本次历史资料（仅user可作证据，assistant只作问答语境）：\n", 1)[1].splitlines()]
            source = next(r for r in records if r["role"] == "user")
            return json.dumps({"keep": [], "items": [{"kind": "约定", "topic": "测试约定", "text": text,
                               "ref": source["ref"], "quote": quote or source["text"][:10]}]}, ensure_ascii=False)
        return summarize

    def test_restart_reuses_same_day_and_manual_new_session(self):
        with patch.object(engine_module, "local_day", return_value="2026-10-29"), \
                patch.object(engine_module.agentcfg, "now_iso", return_value="2026-10-29 12:00:00"):
            self.session("old", "2026-10-28")
            self.restart()
            first = self.engine.ensure_session()
            self.assertNotEqual(first["id"], "old")
            self.restart()
            self.assertEqual(self.engine.ensure_session()["id"], first["id"])
            second = self.engine.new_session()
            self.assertNotEqual(first["id"], second["id"])
            self.restart()
            self.assertEqual(self.engine.ensure_session()["id"], second["id"])
            self.assertTrue((self.dir / "sessions" / "old.json").exists())

    def test_first_upgrade_reuses_existing_today_session(self):
        self.session("today", "2026-10-29")
        self.restart()
        with patch.object(engine_module, "local_day", return_value="2026-10-29"):
            self.assertEqual(self.engine.ensure_session()["id"], "today")

    def test_next_day_rolls_on_use_and_does_not_interrupt_busy_turn(self):
        self.engine.session = self.session("yesterday", "2026-10-28")
        self.engine._session_day = "2026-10-28"
        self.engine._busy.set()
        with patch.object(engine_module, "local_day", return_value="2026-10-29"), \
                patch.object(engine_module.agentcfg, "now_iso", return_value="2026-10-29 12:00:00"):
            self.assertEqual(self.engine.ensure_session()["id"], "yesterday")
            self.engine._busy.clear()
            self.assertNotEqual(self.engine.ensure_session()["id"], "yesterday")

    def test_explicit_history_selection_is_restored_after_restart(self):
        self.session("chosen", "2026-10-28")
        with patch.object(engine_module, "local_day", return_value="2026-10-29"):
            self.engine.load_session("chosen")
            self.restart()
            self.assertEqual(self.engine.ensure_session()["id"], "chosen")

    def test_archived_history_selection_is_restored_after_restart(self):
        self.session("chosen", "2026-10-28")
        folder = self.dir / "archive" / "sessions"
        folder.mkdir(parents=True)
        (self.dir / "sessions" / "chosen.json").rename(folder / "chosen.json")
        with patch.object(engine_module, "local_day", return_value="2026-10-29"):
            self.engine.load_session("chosen")
            self.restart()
            self.assertEqual(self.engine.ensure_session()["id"], "chosen")

    def test_clean_only_unused_empty_sessions_preserves_pending_and_content(self):
        self.session("empty", "2026-10-28", "")
        self.session("current", "2026-10-29", "")
        self.session("pending", "2026-10-28", "")
        self.session("summary", "2026-10-28", "", summary="已保留的重要内容")
        self.session("attachment", "2026-10-28", "", attachments=["original.txt"])
        self.session("archive", "2026-10-28", "", history_archive=[{"role": "user", "text": "原文"}])
        self.session("todo", "2026-10-28", "", todos=["待办"])
        PendingMessages(self.engine.daily.path).add("pending", "待发送", "待发送")
        self.assertEqual(self.engine.daily.clean_empty({"current"}), 1)
        self.assertTrue((self.dir / "archive" / "empty_sessions" / "empty.json").exists())
        self.assertEqual({p.stem for p in (self.dir / "sessions").glob("*.json")},
                         {"current", "pending", "summary", "attachment", "archive", "todo"})

    def test_cleanup_protects_sessions_referenced_by_tasks(self):
        self.session("task", "2026-10-28", "")
        self.engine.personal.start_task("待核对任务", "task")
        self.engine._clean_empty_sessions()
        self.assertTrue((self.dir / "sessions" / "task.json").exists())

    def test_existing_history_is_not_summarized_on_first_upgrade(self):
        self.session("existing", "2026-01-01")
        summarize = Mock()
        self.assertEqual(self.engine.daily.prepare("2026-10-30", summarize), "")
        summarize.assert_not_called()

    def test_important_memory_persists_and_is_not_repeated_on_restart(self):
        self.enable_history()
        self.session("one", "2026-10-28", "答应明天继续处理报表")
        path = self.dir / "sessions" / "one.json"
        original = path.read_bytes()
        summarize = Mock(side_effect=self.reply("承诺继续处理报表，尚未完成。"))
        prompt = self.engine.daily.prepare("2026-10-29", summarize)
        self.assertIn("承诺继续处理报表", prompt)
        self.assertEqual(path.read_bytes(), original)
        restored = DailyMemory(self.engine.daily.path, self.dir)
        self.assertEqual(restored.prepare("2026-10-29", summarize), prompt)
        self.assertEqual(summarize.call_count, 1)

    def test_unimportant_day_saves_no_summary_and_is_not_retried(self):
        self.enable_history()
        self.session("one", "2026-10-28", "今天天气怎么样")
        summarize = Mock(side_effect=self.reply(NO_IMPORTANCE))
        self.assertEqual(self.engine.daily.prepare("2026-10-29", summarize), "")
        self.engine.daily.prepare("2026-10-29", summarize)
        self.assertEqual(summarize.call_count, 1)
        with self.engine.daily.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_memories WHERE summary!=''").fetchone()[0], 0)

    def test_catch_up_all_new_dates_and_keep_memory_through_empty_days(self):
        self.enable_history()
        self.session("one", "2026-10-25", "约好了处理报表")
        self.session("two", "2026-10-26", "普通闲聊")
        self.session("three", "2026-10-28", "报表已完成，接下来做文档")
        answers = iter(["约好了处理报表", NO_IMPORTANCE, "报表已完成，接下来做文档"])
        summarize = Mock(side_effect=lambda instruction, request: self.reply(next(answers))(instruction, request))
        prompt = self.engine.daily.prepare("2026-10-29", summarize)
        self.assertEqual(summarize.call_count, 3)
        self.assertIn("约好了处理报表", summarize.call_args_list[2].args[1])
        self.assertIn("报表已完成", prompt)
        self.assertEqual(self.engine.daily.remembered("2026-11-03"), prompt)

    def test_message_dates_cover_multiple_manual_sessions_and_archive(self):
        self.enable_history()
        self.session("one", "2026-10-28", "第一段重要交流")
        self.session("two", "2026-10-28", "第二段重要交流")
        target = self.dir / "archive" / "sessions"
        target.mkdir(parents=True)
        (self.dir / "sessions" / "one.json").rename(target / "one.json")
        spanning = self.session("spanning", "2026-10-27", "较早交流")
        spanning["messages"].append({"id": "later", "role": "assistant", "text": "第三段重要交流", "created_at": "2026-10-28 14:00:00"})
        (self.dir / "sessions" / "spanning.json").write_text(json.dumps(spanning), encoding="utf-8")
        sources = self.engine.daily.groups("2026-10-29")
        self.assertIn("较早交流", sources["2026-10-27"])
        for text in ("第一段重要交流", "第二段重要交流", "第三段重要交流"):
            self.assertIn(text, sources["2026-10-28"])

    def test_failure_does_not_mark_done_or_remove_original_and_can_resume(self):
        self.enable_history()
        self.session("one", "2026-10-28", "重要内容" * 100)
        first = self.reply("第一部分重要内容")
        def interrupted(instruction, request):
            if calls.call_count == 1:
                return first(instruction, request)
            raise OSError("模拟中断")
        calls = Mock(side_effect=interrupted)
        with self.assertRaises(OSError):
            self.engine.daily.prepare("2026-10-29", calls, chunk_size=250)
        with self.engine.daily.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_memories").fetchone()[0], 0)
        completed = Mock(side_effect=self.reply(NO_IMPORTANCE))
        self.assertIn("第一部分重要内容", self.engine.daily.prepare("2026-10-29", completed, chunk_size=250))
        self.assertTrue((self.dir / "sessions" / "one.json").exists())
        self.assertNotIn("当日资料分段：1/", completed.call_args_list[0].args[1])

    def test_empty_model_result_is_not_a_success_and_calls_are_bounded(self):
        self.enable_history()
        self.session("one", "2026-10-28", "重要内容" * 100)
        with self.assertRaises(ValueError):
            self.engine.daily.prepare("2026-10-29", lambda *_: "")
        summarize = Mock(side_effect=self.reply(NO_IMPORTANCE))
        with self.assertRaises(RuntimeError):
            self.engine.daily.prepare("2026-10-29", summarize, chunk_size=100, max_calls=2)
        self.assertEqual(summarize.call_count, 2)

    def test_reunion_context_uses_real_gap_and_is_only_in_first_return_turn(self):
        now = datetime.now().astimezone()
        self.assertIn("想念", reunion_prompt((now - timedelta(days=3)).isoformat(), now))
        self.assertIn("小脾气", reunion_prompt((now - timedelta(days=3)).isoformat(), now))
        self.assertEqual(reunion_prompt((now - timedelta(hours=4)).isoformat(), now), "")
        self.engine.daily.record_user((now - timedelta(days=3)).isoformat())
        seen = []
        def fake(cfg, messages, tools, event):
            seen.append(messages[0]["text"])
            return {"text": "你好", "tool_calls": []}
        with patch.object(model_client, "stream_chat", side_effect=fake):
            self.engine.submit("我回来了")
            self.finish()
            self.engine.submit("接着聊天")
            self.finish()
        self.assertEqual(self.engine._turn_errors, [])
        self.assertIn("# 重逢情境", seen[0])
        self.assertNotIn("# 重逢情境", seen[1])

    def test_saved_daily_memory_is_used_without_blocking_reply(self):
        self.enable_history()
        self.session("yesterday", "2026-10-28", "明天继续完成报表")
        self.engine.daily.prepare("2026-10-29", self.reply("报表尚未完成，约好继续。"))
        requests = []
        def fake(cfg, messages, tools, event):
            requests.append((cfg.get("_purpose"), messages[0]["text"]))
            if cfg.get("_purpose") == "每日重要记忆":
                self.assertEqual(tools, [])
                return {"text": "2026-10-28：报表尚未完成，约好继续。", "tool_calls": []}
            self.assertIn("报表尚未完成", messages[0]["text"])
            return {"text": "我们接着处理报表。", "tool_calls": []}
        with patch.object(engine_module, "local_day", return_value="2026-10-29"), \
                patch.object(model_client, "stream_chat", side_effect=fake):
            with patch.object(self.engine.daily, "prepare") as prepare:
                self.engine.submit("早上好")
                self.finish()
                prepare.assert_not_called()
        self.assertEqual(self.engine._turn_errors, [])
        self.assertEqual([purpose for purpose, _ in requests], [None])


class DailyDesktopTests(DesktopFixture):
    def test_splash_restores_history_without_creating_new_session(self):
        self.engine.session["messages"] = [{"role": "user", "text": "保留当天聊天"}]
        with patch.object(self.engine, "new_session") as create:
            self.o.greet_after_splash()
        create.assert_not_called()
        self.assertIn("保留当天聊天", self.o.text.get("1.0", "end"))
