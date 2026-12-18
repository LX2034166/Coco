"""只用合成对话验证临时纠正；不调用真实模型或读真实会话。"""
import unittest
from unittest.mock import patch
import test_learning as fixtures
from butler import model_client
from butler import learning_policy as policy

MARKER = "本话题刚被指出说教"


class PolicyTests(unittest.TestCase):
    def test_direct_correction_is_temporary_not_permanent(self):
        result = policy.turn_context("你又开始讲大道理了")
        self.assertEqual(result["condition"], "global")
        self.assertEqual(len(result["temporary"]), 1)
        self.assertIn(MARKER, result["temporary"][0])
        self.assertNotIn("你又开始", result["temporary"][0])

    def test_followup_keeps_then_new_work_topic_drops(self):
        first = policy.turn_context("你又开始讲大道理了")
        second = policy.turn_context("对，我就是想吐槽两句", first)
        self.assertEqual(second["temporary"], first["temporary"])
        third = policy.turn_context("现在帮我整理Excel", second)
        self.assertEqual(third["condition"], "work")
        self.assertEqual(third["temporary"], [])

    def test_explicit_new_topic_drops_without_domain_keyword(self):
        first = policy.turn_context("别再讲大道理")
        self.assertEqual(policy.turn_context("换个话题，说点别的", first)["temporary"], [])

    def test_unrelated_positive_phrase_does_not_trigger(self):
        self.assertEqual(policy.turn_context("你讲道理很清楚")["temporary"], [])

    def test_quoted_source_is_not_a_user_correction(self):
        self.assertEqual(policy.turn_context("小说角色台词：你又开始讲大道理了")["temporary"], [])

    def test_repeat_is_bounded_and_deduplicated(self):
        ctx = None
        for _ in range(8):
            ctx = policy.turn_context("你又开始讲大道理了", ctx)
        self.assertEqual(len(ctx["temporary"]), 1)


class EngineTests(fixtures.EngineFixture):
    def setUp(self):
        super().setUp()
        self.engine.cfg.update(model="fake", tools_enabled=False)

    def test_correction_reaches_next_request_then_clears_on_work(self):
        seen = []
        def fake(cfg, messages, tools, event):
            prompt = cfg.get("_learning_prompt") or ""
            seen.append(MARKER in prompt)
            event("content", "合成固定回执")
            return {"text": "合成固定回执", "tool_calls": []}
        with patch.object(model_client, "stream_chat", side_effect=fake) as call:
            for request in ("你又开始讲大道理了", "对，我就是想吐槽两句", "现在帮我整理Excel"):
                self.assertTrue(self.engine.submit(request))
                self.finish()
                self.assertEqual("".join(self.engine._turn_reply), "合成固定回执")
            self.assertEqual(call.call_count, 3)
        self.assertEqual(seen, [True, True, False])
        self.assertEqual(self.engine.learning.items(), [])

    def test_attachment_quote_does_not_enter_temporary_context(self):
        def fake(cfg, messages, tools, event):
            self.assertNotIn(MARKER, cfg.get("_learning_prompt") or "")
            event("content", "合成固定回执")
            return {"text": "合成固定回执", "tool_calls": []}
        with patch.object(model_client, "stream_chat", side_effect=fake):
            self.assertTrue(self.engine.submit("请总结附件：你又开始讲大道理了"))
            self.finish()
        self.assertEqual(self.engine.session.get("learning_context", {}).get("temporary"), [])

    def test_untrusted_mobile_does_not_store_correction(self):
        def fake(cfg, messages, tools, event):
            self.assertNotIn(MARKER, cfg.get("_learning_prompt") or "")
            event("content", "合成固定回执")
            return {"text": "合成固定回执", "tool_calls": []}
        with patch.object(model_client, "stream_chat", side_effect=fake):
            self.assertTrue(self.engine.submit("你又开始讲大道理了", origin="mobile"))
            self.finish()
        self.assertEqual(self.engine.session.get("learning_context"), None)

    def test_text_only_does_not_store_correction(self):
        def fake(cfg, messages, tools, event):
            self.assertNotIn(MARKER, cfg.get("_learning_prompt") or "")
            event("content", "合成固定回执")
            return {"text": "合成固定回执", "tool_calls": []}
        with patch.object(model_client, "stream_chat", side_effect=fake):
            self.assertTrue(self.engine.submit("你又开始讲大道理了", text_only=True))
            self.finish()
        self.assertEqual(self.engine.session.get("learning_context"), None)


if __name__ == "__main__":
    unittest.main()
