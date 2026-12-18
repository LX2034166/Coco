"""自身状态与后台修改感知：只使用临时存储和模拟模型。"""
import json
from unittest.mock import patch

from test_learning import EngineFixture
from butler import engine as engine_module, model_client
from butler.preferences import update_settings
from butler.self_context import SelfContext


class SelfContextTests(EngineFixture):
    def prompt(self, persona="原有人设", behavior="原有行为"):
        return self.engine.self_context.prompt(persona, behavior, self.engine.emotion)

    def test_first_read_and_restart_change_detection(self):
        self.assertIn("尚无可比较", self.prompt())
        restored = SelfContext(self.engine.self_context.path)
        prompt = restored.prompt("新的语气设定", "新的行为", self.engine.emotion)
        self.assertIn("观察到人设变化", prompt)
        self.assertIn("观察到行为设定变化", prompt)
        self.assertIn("新的语气设定", prompt)
        self.assertIn("是否说明由你", prompt)
        self.assertEqual(prompt, restored.prompt("新的语气设定", "新的行为", self.engine.emotion))

    def test_emotion_reset_and_settings_are_visible(self):
        self.prompt()
        self.engine.emotion.capture("你真棒", "one")
        self.assertIn("观察到情绪数据", self.prompt())
        self.engine.emotion.reset()
        update_settings({"emotion": {"enabled": False, "expression": "含蓄"}}, self.engine.preferences.path)
        prompt = self.prompt()
        self.assertIn('"enabled": false', prompt)
        self.assertIn("含蓄", prompt)
        self.assertEqual(self.engine.emotion.prompt(), "")

    def test_decay_is_not_a_new_backend_change(self):
        self.engine.emotion.apply("认可", "one", "明确交流", now=1000)
        self.prompt()
        self.engine.emotion.snapshot(now=22600)
        self.assertIn("尚无可比较", self.prompt())

    def test_persona_is_redacted_before_persistence(self):
        with patch("butler.self_context.redact", return_value="安全内容"):
            self.prompt("不应保存的内容", "不应保存的内容")
        with self.engine.self_context.connect() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM self_context")]
        self.assertNotIn("不应保存的内容", json.dumps(rows, ensure_ascii=False))

    def test_updates_are_read_again_after_tool_result(self):
        persona = {"text": "当前人设甲"}
        seen = []

        def fake(cfg, messages, tools, event):
            seen.append(messages[0]["text"])
            if len(seen) == 1:
                persona["text"] = "当前人设乙"
                update_settings({"emotion": {"expression": "鲜明"}}, self.engine.preferences.path)
                return {"text": "", "tool_calls": [{"id": "feel", "name": "emotion_reflect",
                    "args_json": json.dumps({"kind": "新鲜事", "quote": "发现一个新爱好"}, ensure_ascii=False)}]}
            return {"text": "听起来很有趣。", "tool_calls": []}

        with patch.object(engine_module, "_load_persona", side_effect=lambda: persona["text"]), \
                patch.object(engine_module.agentcfg, "load_persona", side_effect=lambda: persona["text"]), \
                patch.object(model_client, "stream_chat", side_effect=fake):
            self.assertTrue(self.engine.submit("我发现一个新爱好"))
            self.finish()
        self.assertEqual(self.engine._turn_errors, [])
        self.assertEqual(len(seen), 2)
        self.assertIn("当前人设甲", seen[0])
        self.assertIn("当前人设乙", seen[1])
        self.assertIn("观察到人设变化", seen[1])
        self.assertIn("鲜明", seen[1])
        self.assertIn("近期真实事件类别：新鲜事", seen[1])
