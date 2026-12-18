"""统一记忆入口、来源/冲突、有效期及子任务隔离；仅用隔离数据。"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from butler import engine as engine_module, desktop_tools
from butler.knowledge import KnowledgeStore
from butler.memory_service import MemoryService
from butler.preferences import update_settings
import agent
import tools
from test_learning import EngineFixture


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent.parent / "tmp")
        self.root = Path(self.tmp.name)
        self.knowledge = KnowledgeStore(self.root / "phase1.sqlite3")
        self.settings = self.root / "settings.json"
        self.rag = self.knowledge.enable_rag(self.settings, self.root, start_worker=False)
        self.service = MemoryService(self.knowledge, self.settings, Mock())
        self.access = self.service.open("记住我喜欢喝热茶", "session", "turn", can_write=True)

    def tearDown(self):
        self.rag.close()
        self.tmp.cleanup()

    def save(self, body="我喜欢喝热茶", **kw):
        values = dict(category="偏好", title="饮品", kind="偏好", body=body)
        values.update(kw)
        return self.rag.save(values)

    def visible(self, key):
        self.access.read(key)
        return self.access.fork([key])

    def runtime(self, access=None):
        return tools.ToolRuntime(dict(model="fake",_memory_access=access or self.access),str(self.root),Mock(),threading.Event(),"session")

    def test_read_search_metadata_and_validity_have_same_rules(self):
        key = self.save(valid_until="2001-01-01")
        self.assertEqual(self.access.search("热茶"), [])
        with self.assertRaises(ValueError):self.access.read(key)
        item = self.access.read(key, history=True)
        self.assertFalse(item["valid_now"])
        self.assertEqual(item["evidence_type"], "不在当前有效期")
        self.assertEqual(item["source"], "manual")
        self.assertTrue(self.access.read(key, as_of="2000-01-01")["body"])
        with self.assertRaises(ValueError):self.access.read(key, as_of="invalid")

    def test_future_and_pending_records_are_not_current_facts(self):
        key = self.save(valid_from="2099-01-01")
        with self.assertRaises(ValueError):self.access.read(key)
        self.assertFalse(self.access.read(key, as_of="2099-01-01")["valid_now"])
        pending = self.access.propose(dict(category="偏好",title="其他",body="热茶让我放松",quote="我喜欢喝热茶"))
        self.assertEqual(self.rag.get(pending)["status"], "pending")
        with self.assertRaises(ValueError):self.access.read(pending, history=True)

    def test_child_search_reads_only_explicit_grants_without_full_rag_query(self):
        key = self.save()
        other = self.save("喜欢散步",title="活动")
        child = self.visible(key)
        with patch.object(self.rag,"search",side_effect=AssertionError("子任务不能检索全库")):
            rows = child.search("")
        self.assertEqual([r["id"] for r in rows],[key])
        with self.assertRaises(ValueError):child.read(other)
        with self.assertRaises(ValueError):child.read(key,history=True)
        with self.assertRaises(ValueError):child.propose(dict(body="猜测"))
        with self.assertRaises(ValueError):child.daily_read("2026-11-03")
        with self.assertRaises(ValueError):child.fork([key])

    def test_unseen_sensitive_and_changed_records_cannot_be_granted(self):
        key = self.save()
        with self.assertRaises(ValueError):self.access.fork([key])
        self.access.read(key)
        old = self.rag.get(key)
        self.rag.save(dict(old,body="改为喜欢咖啡",expected_digest=old["digest"]))
        with self.assertRaises(ValueError):self.access.fork([key])
        sensitive = self.save("我有诊断相关情况",title="健康")
        self.access.read(sensitive)
        with self.assertRaises(ValueError):self.access.fork([sensitive])

    def test_archived_updated_or_disabled_grants_are_rejected_on_every_read(self):
        key = self.save()
        child = self.visible(key)
        old = self.rag.get(key)
        self.rag.save(dict(old,body="改为咖啡",expected_digest=old["digest"]))
        with self.assertRaises(ValueError):child.read(key)
        child = self.visible(key)
        self.rag.decide(key,"archive")
        with self.assertRaises(ValueError):child.read(key)
        self.assertEqual(child.search(""),[])
        key2 = self.save(title="另一个主题")
        child = self.visible(key2)
        self.rag.save_options(dict(enabled=False))
        with self.assertRaises(ValueError):child.read(key2)

    def test_turn_change_or_abort_revokes_root_and_child(self):
        active = [True]
        access = self.service.open(current=lambda:active[0])
        key = self.save()
        access.read(key)
        child = access.fork([key])
        active[0] = False
        for cap in (access, child):
            with self.assertRaises(ValueError):cap.read(key)

    def test_child_prompt_cfg_contains_no_parent_private_context(self):
        key = self.save()
        self.access.read(key)
        rt = self.runtime()
        rt.cfg.update(_memory_prompt="PRIVATE_CONTEXT",_daily_prompt="PRIVATE_CONTEXT",
                      _refresh_self_prompt=lambda:"PRIVATE_CONTEXT",_user_request="PRIVATE_CONTEXT")
        with patch.object(agent.llm,"stream_chat",return_value=dict(text="完成",tool_calls=[])) as model:
            result = agent.run_subagent(rt,"只查饮品","饮品",memory_ids=[key])
        self.assertEqual(result.status,"completed")
        cfg,messages,_,_ = model.call_args.args
        self.assertNotIn("PRIVATE_CONTEXT",str(messages))
        self.assertNotIn("_memory_prompt",cfg)
        self.assertNotIn("_refresh_self_prompt",cfg)
        self.assertEqual(set(cfg["_memory_access"].grants),{key})
        self.assertIn(key,messages[0]["text"])

    def test_missing_scope_and_guessed_ids_fail_without_model_request(self):
        key = self.save()
        with patch.object(agent.llm,"stream_chat") as model:
            result = agent.run_subagent(self.runtime(),"测试","测试",memory_ids=[key])
        self.assertEqual(result.status,"failed")
        model.assert_not_called()
        child = self.runtime().child()
        self.assertNotIn("memory_read",child.allowed)
        with self.assertRaises(ValueError):desktop_tools.memory_read(child,dict(id=key))

    def test_child_memory_tool_is_bound_to_scope_and_does_not_use_global_store(self):
        key = self.save()
        self.access.read(key)
        child = self.runtime().child(memory_ids=[key])
        with patch.object(desktop_tools,"_knowledge_store",None):
            ok, output = agent.dispatch(child,"memory_read",dict(id=key))
        self.assertTrue(ok)
        self.assertEqual(json.loads(output)["id"],key)
        ok, _ = agent.dispatch(child,"personal_memory_propose",dict(body="不许写"))
        self.assertFalse(ok)

    def test_write_provenance_is_taken_from_bound_user_turn(self):
        key = self.access.propose(dict(category="偏好",title="饮品",body="我喜欢喝热茶",quote="我喜欢喝热茶"))
        item = self.rag.get(key)
        self.assertEqual((item["source"],item["quote"],item["session_id"],item["turn_id"]),
                         ("explicit","我喜欢喝热茶","session","turn"))
        with self.assertRaises(ValueError):self.access.propose(dict(category="偏好",title="新主题",body="我喜欢冷水",quote="我喜欢冷水"))
        with self.assertRaises(ValueError):self.service.open("记住我喜欢喝热茶").propose(dict(body="不能写"))

    def test_same_topic_conflict_is_pending_until_replacement_is_confirmed(self):
        first = self.save()
        cap = self.service.open("记住我喜欢喝咖啡",can_write=True)
        second = cap.propose(dict(category="偏好",kind="偏好",title="饮品",body="我喜欢喝咖啡",quote="我喜欢喝咖啡"))
        self.assertEqual(self.rag.get(first)["status"],"active")
        self.assertEqual(self.rag.get(second)["status"],"pending")
        with self.assertRaises(ValueError):self.rag.decide(second,"approve")
        old = self.rag.get(second)
        self.rag.save(dict(old,supersedes=first,expected_digest=old["digest"]),status="pending",quote=old["quote"])
        self.rag.decide(second,"approve")
        self.assertEqual(self.rag.get(first)["status"],"superseded")
        self.assertEqual(self.rag.get(second)["status"],"active")

    def test_concurrent_explicit_conflicts_leave_one_active(self):
        gate = threading.Barrier(2,timeout=3)
        def write(body):
            cap = self.service.open("记住"+body,can_write=True)
            gate.wait()
            return cap.propose(dict(category="偏好",title="饮品",body=body,quote=body))
        with ThreadPoolExecutor(max_workers=2) as pool:
            a,b = list(pool.map(write,["我喜欢喝热茶","我喜欢喝咖啡"]))
        self.assertEqual(sorted([self.rag.get(a)["status"],self.rag.get(b)["status"]]),["active","pending"])

    def test_digest_is_rechecked_inside_write_transaction(self):
        key = self.save()
        before = self.rag.get(key)
        original = self.rag.get
        racing = [False]
        def get(identity):
            item = original(identity)
            if not racing[0]:
                racing[0] = True
                self.rag.save(dict(item,body="并发保存的新事实"))
            return item
        with patch.object(self.rag,"get",side_effect=get):
            with self.assertRaises(ValueError):self.rag.save(dict(before,body="不能覆盖并发更改",expected_digest=before["digest"]))
        self.assertEqual(self.rag.get(key)["body"],"并发保存的新事实")

    def test_history_switch_blocks_direct_id_and_daily_sources(self):
        self.rag.observe("以前去湖边散步","s","old")
        row = next(r for r in self.rag.list() if r["status"] == "episode")
        self.rag.save_options(dict(history=False))
        with self.assertRaises(ValueError):self.access.read(row["id"],history=True)
        with self.assertRaises(ValueError):self.access.daily_read("2026-11-03")

    def test_legacy_notes_get_uniform_metadata_and_auto_write_requires_provenance_store(self):
        other = KnowledgeStore(self.root / "legacy.sqlite3")
        key = other.save_note("偏好","早期偏好","简短回复")
        cap = MemoryService(other).open("记住简短回复",can_write=True)
        item = cap.read(key)
        self.assertEqual(item["source"],"legacy")
        self.assertEqual(item["quote"],"")
        self.assertEqual(item["evidence_type"],"已有笔记")
        with self.assertRaises(ValueError):cap.propose(dict(category="偏好",title="格式",body="简短回复",quote="简短回复"))

    def test_retrieval_snapshot_changed_in_between_is_not_relabelled_as_new_evidence(self):
        key = self.save()
        rows = self.rag.search("热茶")
        before = self.rag.get(key)
        self.rag.save(dict(before,body="已经改变的内容"))
        with patch.object(self.rag,"search",return_value=rows):
            self.assertEqual(self.access.search("热茶"),[])

    def conflicting_ui(self):
        from butler.rag_ui import PersonalMemoryUI
        first = self.save()
        cap = self.service.open("记住我喜欢喝咖啡",can_write=True)
        second = cap.propose(dict(category="偏好",title="饮品",body="我喜欢喝咖啡",quote="我喜欢喝咖啡"))
        ui = PersonalMemoryUI.__new__(PersonalMemoryUI)
        ui.store, ui.selected = self.rag, self.rag.get(second)
        ui.dirty = lambda:False
        ui.h = Mock()
        ui.h.report.side_effect = lambda f:f()
        ui.refresh = Mock()
        return first, second, ui

    def test_management_replacement_decline_keeps_both_records_unchanged(self):
        first,second,ui = self.conflicting_ui()
        with patch("butler.rag_ui.messagebox.askyesno",return_value=False) as ask:
            ui.decide("approve")
        ask.assert_called_once()
        self.assertEqual(self.rag.get(first)["status"],"active")
        self.assertEqual(self.rag.get(second)["status"],"pending")

    def test_management_explicit_replacement_preserves_original_quote(self):
        first,second,ui = self.conflicting_ui()
        with patch("butler.rag_ui.messagebox.askyesno",return_value=True):
            ui.decide("approve")
        self.assertEqual(self.rag.get(first)["status"],"superseded")
        item = self.rag.get(second)
        self.assertEqual(item["status"],"active")
        self.assertEqual(item["quote"],"我喜欢喝咖啡")
        self.assertEqual(item["source"],"explicit")

    def test_replacement_confirmation_rejects_changed_target(self):
        first,second,ui = self.conflicting_ui()
        def change(*args,**kw):
            old = self.rag.get(first)
            self.rag.save(dict(old,body="有人刚刚修改了这条记录"))
            return True
        with patch("butler.rag_ui.messagebox.askyesno",side_effect=change):
            with self.assertRaises(ValueError):ui.decide("approve")
        self.assertEqual(self.rag.get(first)["status"],"active")
        self.assertEqual(self.rag.get(second)["status"],"pending")

    def test_concurrent_identical_fact_is_deduplicated(self):
        gate = threading.Barrier(2,timeout=3)
        def write(_):
            cap = self.service.open("记住我喜欢喝热茶",can_write=True)
            gate.wait()
            return cap.propose(dict(category="偏好",title="饮品",body="我喜欢喝热茶",quote="我喜欢喝热茶"))
        with ThreadPoolExecutor(max_workers=2) as pool:
            a,b = list(pool.map(write,range(2)))
        self.assertEqual(a,b)


class EngineMemoryTests(EngineFixture):
    def setUp(self):
        super().setUp()
        self.engine.cfg = dict(model="fake",workspace=str(self.dir),tools_enabled=False,max_steps=2)

    def test_session_switch_revokes_prior_turn_memory_access(self):
        note = self.engine.knowledge.save_note("偏好","语气","简短自然一些")
        with patch.object(engine_module.model_client,"stream_chat",return_value=dict(text="你好",tool_calls=[])) as model:
            self.engine.submit("你好")
            self.finish()
        self.assertEqual(model.call_count,1)
        cap = self.engine.cfg["_memory_access"]
        self.assertTrue(cap.read(note)["body"])
        self.engine.session = dict(self.engine.session)
        with self.assertRaises(ValueError):cap.read(note)

    def test_disabled_memory_does_not_build_prompt_or_read_daily_sources(self):
        update_settings({"personal_memory":{"enabled":False}},self.engine.preferences.path)
        def fake(cfg,messages,tools,event):
            event("content","你好")
            return dict(text="你好",tool_calls=[])
        with patch.object(engine_module.model_client,"stream_chat",side_effect=fake), \
                patch.object(self.engine.knowledge,"prompt",side_effect=AssertionError("不能读取个人库")), \
                patch.object(self.engine.daily,"remembered",side_effect=AssertionError("不能读取日记")):
            self.engine.submit("你好")
            self.finish()
        self.assertEqual(self.engine._turn_reply,["你好"])
        self.assertEqual(self.engine.cfg["_daily_prompt"],"")
        with self.assertRaises(ValueError):self.engine.cfg["_memory_access"].search("")
