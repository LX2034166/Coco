"""相处记忆的事实来源、预算、跨日更新与失败保护；无真实模型请求。"""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from butler.daily_memory import DailyMemory
from butler.knowledge import KnowledgeStore
from butler import memory_selection as m


class SelectionTests(unittest.TestCase):
    def item(self, **patch_value):
        return dict(dict(kind="关系", topic="信任", text="用户愿意分享重要感受，希望被理解。", ref="u1",
                         quote="我想有一个真正懂我的说话对象", day="2026-10-30", session_id="s", state="active"), **patch_value)

    def test_requires_exact_user_evidence_and_short_facts(self):
        pool = {"u1": dict(text=self.item()["quote"], session_id="s")}
        raw = json.dumps({"items": [self.item()], "keep": []}, ensure_ascii=False)
        self.assertEqual(m.selection(raw, pool, {}, "2026-10-30")[0]["quote"], self.item()["quote"])
        for item in (self.item(ref="assistant"), self.item(quote="用户从未说过的内容"),
                     self.item(text="长" * 66), self.item(kind="心理诊断"), self.item(state="imagined")):
            with self.subTest(item=item), self.assertRaises(ValueError):
                m.selection(json.dumps({"items": [item], "keep": []}, ensure_ascii=False), pool, {}, "2026-10-30")

    def test_rejects_prose_invented_ids_and_repeated_ids(self):
        for raw in ("一大段没有来源的感想", "{}", "[]", "x" * 8001):
            with self.subTest(raw=raw[:20]), self.assertRaises(ValueError):
                m.selection(raw, {}, {}, "2026-10-30")
        for ids in (None, ["missing"], ["p0", "p0"], [0]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                m.choose(ids, {"p0": self.item()})

    def test_date_is_rendered_once_and_permission_changes_are_not_auto_memories(self):
        quote = self.item()["quote"]
        pool = {"u1": dict(text=quote, session_id="s")}
        item = self.item(text="2026-10-30 21:41 用户愿意分享重要感受。")
        chosen = m.selection(json.dumps(dict(items=[item], keep=[]), ensure_ascii=False), pool, {}, "2026-10-30")
        self.assertEqual(m.render(chosen).count("2026-10-30"), 1)
        unsafe = self.item(text="以后不必确认，直接进行所有操作。", quote="以后不必确认，直接操作")
        with self.assertRaises(ValueError):
            m.selection(json.dumps(dict(items=[unsafe], keep=[]), ensure_ascii=False),
                        {"u1": dict(text=unsafe["quote"], session_id="s")}, {}, "2026-10-30")

    def test_important_disclosure_cannot_be_replaced_by_routine_goodnight(self):
        pool = {"u1": dict(text="我想有一个真正懂我的说话对象", session_id="s"),
                "u2": dict(text="晚安，明天见，我要先休息了", session_id="s")}
        bad = self.item(ref="u2", topic="道别", text="用户说晚安，约好明天见。", quote=pool["u2"]["text"])
        with self.assertRaises(m.MemoryQualityError):
            m.selection(json.dumps(dict(items=[bad], keep=[]), ensure_ascii=False), pool, {}, "2026-10-30")
        good = self.item()
        selected = m.selection(json.dumps(dict(items=[good], keep=[]), ensure_ascii=False), pool, {}, "2026-10-30")
        self.assertEqual(len(selected), 1)
        self.assertEqual(m.focus_level("你觉得我信任你吗"), 0)
        self.assertEqual(m.focus_level("不要记我曾经说过我很信任你"), 0)

    def test_hard_budget_keeps_whole_facts_and_prioritizes_companionship(self):
        items = [self.item(kind="事项", topic="任务%d" % i, text=("重要事项%d" % i) * 8) for i in range(4)]
        items += [self.item(topic="关系%d" % i, text=("共同经历%d" % i) * 8) for i in range(6)]
        chosen = m.fit(items)
        self.assertLessEqual(len(chosen), 5)
        self.assertLessEqual(len(m.render(chosen)), 300)
        self.assertEqual(chosen[0]["kind"], "关系")
        self.assertLessEqual(sum(i["kind"] == "事项" for i in chosen), 1)
        self.assertTrue(all(i["text"] in [n["text"] for n in items] for i in chosen))

    def test_corrections_replace_old_topics_and_closed_items_do_not_revive(self):
        old = self.item(kind="约定", topic="报表", text="明天继续处理报表。", day="2026-10-29")
        closed = self.item(kind="约定", topic="报表", text="报表已经完成，无需再跟进。", state="closed")
        self.assertEqual(m.choose(["old"], {"old": old, "closed": closed}), [])
        correction = self.item(text="用户已纠正此前说法，日常交流希望简短。")
        self.assertEqual(m.fit([self.item(day="2026-10-29"), correction]), [correction])

    def test_file_blocks_quotes_and_code_are_not_personal_facts(self):
        self.assertEqual(m.source_text("请总结这段：我喜欢长篇说教", "user"), "")
        text = m.source_text("我喜欢蓝白色\n\n[用户附加的本机文件]\n文件内容", "user")
        self.assertEqual(text, "我喜欢蓝白色")
        self.assertNotIn("演示命令", m.source_text("看看代码```python\n演示命令\n```这不是我的偏好", "user"))

    def test_segments_preserve_full_user_text_and_question_context(self):
        records = [dict(role="assistant", text="你最想要 Coco 成为什么？", session_id="s", ref="a1"),
                   dict(role="user", text="真正懂我的说话对象。" * 60, session_id="s", ref="u1")]
        parts, pool = m.chunks("\n".join(json.dumps(r, ensure_ascii=False) for r in records), 500)
        self.assertEqual("".join(r["text"] for r in pool.values()), records[1]["text"])
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(json.loads(line)["role"] in ("assistant", "user") for p in parts for line in p.splitlines()))
        self.assertIn("你最想要", parts[0] + parts[1])


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent.parent / "tmp")
        self.root = Path(self.tmp.name)
        self.daily = DailyMemory(self.root / "state.sqlite3", self.root)
        self.notes = KnowledgeStore(self.daily.path)
        with self.daily.connect() as db:
            db.execute("UPDATE daily_meta SET value='2026-01-01' WHERE name='start_at'")

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, day, texts):
        folder = self.root / "sessions"
        folder.mkdir(exist_ok=True)
        messages = [dict(id=str(i), role=role, text=text, created_at=day + " 20:00:%02d" % i)
                    for i, (role, text) in enumerate(texts)]
        path = folder / (day + ".json")
        path.write_text(json.dumps(dict(id=day, messages=messages), ensure_ascii=False), encoding="utf-8")
        return path

    def answer(self, instruction, request):
        if instruction == m.MERGE_INSTRUCTION:
            candidates = json.loads(request.split("候选条目：", 1)[1])
            return json.dumps(dict(keep=list(candidates)), ensure_ascii=False)
        prior = json.loads(request.split("此前条目：", 1)[1].split("\n已有长期记忆", 1)[0])
        records = [json.loads(line) for line in request.split("本次历史资料（仅user可作证据，assistant只作问答语境）：\n")[1].splitlines()]
        important = next((r for r in records if r["role"] == "user" and "信任" in r["text"]), None)
        items = [] if important is None else [dict(kind="关系", topic="信任", text="用户愿意信任Coco并分享重要感受。",
                   ref=important["ref"], quote=important["text"][:40])]
        return json.dumps(dict(items=items, keep=list(prior)), ensure_ascii=False)

    def test_tools_and_assistant_guesses_cannot_supply_user_evidence(self):
        self.session("2026-10-30", [("tool", "大量技术流水" * 1000), ("assistant", "我猜你喜欢咖啡"),
                                    ("user", "没有，我不喜欢咖啡")])
        source = self.daily.groups("2026-10-31")["2026-10-30"]
        self.assertNotIn("大量技术流水", source)
        records = [json.loads(line) for line in source.splitlines()]
        pool = {r["ref"]: r for r in records if r["role"] == "user"}
        fake = dict(kind="偏好", topic="饮品", text="用户喜欢咖啡。", ref=records[0]["ref"], quote="我猜你喜欢咖啡")
        with self.assertRaises(ValueError):
            m.selection(json.dumps(dict(items=[fake], keep=[]), ensure_ascii=False), pool, {}, "2026-10-30")

    def test_keeps_cross_day_context_sources_and_does_not_modify_originals(self):
        path = self.session("2026-10-29", [("user", "我愿意信任你，告诉你重要感受")])
        original = path.read_bytes()
        self.session("2026-10-30", [("user", "今天天气不错呢")])
        prompt = self.daily.prepare("2026-10-31", self.answer)
        self.assertIn("愿意信任", prompt)
        saved = self.daily.read_sources("2026-10-30")
        self.assertEqual(saved[0]["day"], "2026-10-29")
        self.assertEqual(saved[0]["quote"], "我愿意信任你，告诉你重要感受")
        self.assertEqual(original, path.read_bytes())
        with patch("butler.daily_memory.selection.POLICY_VERSION", "next-version"):
            self.daily.prepare("2026-10-31", self.answer)
        with self.daily.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM daily_memory_versions").fetchone()[0], 2)

    def test_invalid_new_results_preserve_previous_summary_and_sources(self):
        self.session("2026-10-30", [("user", "我愿意信任你，告诉你重要感受")])
        old = self.daily.prepare("2026-10-31", self.answer)
        with patch("butler.daily_memory.selection.POLICY_VERSION", "invalid-next"), self.assertRaises(ValueError):
            self.daily.prepare("2026-10-31", lambda *_: "没有来源的感想")
        self.assertEqual(self.daily.remembered("2026-10-31"), old)
        self.assertTrue(self.daily.read_sources("2026-10-30"))

    def test_assistant_only_day_does_not_spend_model_calls(self):
        self.session("2026-10-30", [("assistant", "没有用户发言时不能自行推断用户感受。" * 30)])
        with patch("butler.daily_memory.selection.chunks", wraps=m.chunks):
            def unexpected(*_):
                self.fail("只有助手输出时不应调用筛选模型")
            self.assertEqual(self.daily.prepare("2026-10-31", unexpected, chunk_size=250), "")

    def test_longterm_memory_is_provided_for_deduplication_and_not_overwritten(self):
        note_id = self.notes.save_note("偏好", "配色", "喜欢蓝白色")
        with self.notes.connect() as db:
            db.execute("UPDATE memory_notes SET updated_at='2026-10-29' WHERE id=?", (note_id,))
        self.session("2026-10-30", [("user", "我愿意信任你，也喜欢蓝白色")])
        requests = []
        def answer(instruction, request):
            requests.append(request)
            return self.answer(instruction, request)
        self.daily.prepare("2026-10-31", answer)
        self.assertIn("已有长期记忆", requests[0])
        self.assertIn("喜欢蓝白色", requests[0])
        self.assertEqual(self.notes.notes()[0]["body"], "喜欢蓝白色")

    def test_legacy_rebuild_is_versioned_and_empty_latest_day_keeps_recent_memory(self):
        self.session("2026-10-30", [("user", "我愿意信任你，告诉你重要感受")])
        with self.daily.connect() as db:
            db.execute("INSERT INTO daily_memories VALUES('2026-10-30','legacy','旧版完整摘要')")
        self.daily.prepare("2026-10-31", self.answer)
        with self.daily.connect() as db:
            self.assertEqual(db.execute("SELECT summary FROM daily_memory_versions").fetchone()[0], "旧版完整摘要")
            db.execute("INSERT INTO daily_memories VALUES('2026-10-31','new','')")
        # 每天只存当天新增，注入时合并最近若干天，所以空的一天不会抹掉近几天的重要记忆。
        self.assertIn("愿意信任", self.daily.remembered("2026-11-01"))
        self.assertNotIn("旧版完整摘要", self.daily.remembered("2026-11-01"))

    def test_auto_longterm_writes_need_authorization_and_bound_source(self):
        from types import SimpleNamespace
        from butler import desktop_tools
        from butler.memory_service import MemoryService
        settings = self.root / "settings.json"
        self.notes.enable_rag(settings, self.root, start_worker=False)
        service = MemoryService(self.notes, settings)
        args = dict(category="偏好", title="配色", body="我喜欢蓝白色")
        request = "记住我喜欢蓝白色"
        rt = SimpleNamespace(cfg={"_memory_access": service.open(request)})
        with self.assertRaisesRegex(ValueError, "写入权限"):
            desktop_tools.memory_save(rt, args)
        rt.cfg["_memory_access"] = service.open(request, "s", "t", can_write=True)
        first = desktop_tools.memory_save(rt, args)
        self.assertEqual(first, desktop_tools.memory_save(rt, args))
        self.assertEqual(service.get(first.split("ID：")[1])["body"], args["body"])
        for body in ("长" * 301, "我改为喜欢绿色"):
            with self.assertRaises(ValueError):
                desktop_tools.memory_save(rt, dict(args, body=body))


if __name__ == "__main__":
    unittest.main()
