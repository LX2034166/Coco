"""原文分页使用真实 Tk 文本组件，不启动模型或桌面后台服务。"""
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from butler.chat_history import ChatHistory
from butler.overlay import Overlay


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.o = Overlay.__new__(Overlay)
        self.o.root = self.root
        self.o.text = tk.Text(self.root, width=60, height=8)
        self.o.text.pack()
        self.o.text.tag_configure("user", foreground="blue")
        self.o._msg_seq = 0
        self.o._msg_meta = {}
        self.o._msg_tag = None
        self.o._last_time_day = ""
        self.o._cur = None
        self.o._reply_buf = ""
        self.o._release_held_marks = Mock()
        self.o._replay_held = Mock()
        self.o.chat_history = ChatHistory(self.o)

    def tearDown(self):
        self.o.chat_history.clear()
        self.root.destroy()

    def messages(self, count):
        return [dict(role="user" if i % 2 == 0 else "assistant", text="消息%04d" % i,
                     created_at="2026-11-03 08:%02d:00" % (i % 60)) for i in range(count)]

    def content(self):
        return self.o.text.get("1.0", "end-1c")

    def test_all_404_messages_and_archive_are_reachable_in_order_without_duplication(self):
        messages = self.messages(404)
        original = repr(messages)
        self.o._replay_session(dict(id="old", history_archive=messages[:300], messages=messages[300:]))
        self.assertEqual(self.o.chat_history.before, 384)
        self.assertIn("还有 384 条", self.content())
        self.assertNotIn("消息0000", self.content())
        self.assertIn("消息0403", self.content())
        for _ in range(21):
            if not self.o.chat_history.load_earlier():
                break
        self.assertEqual(self.o.chat_history.before, 0)
        content = self.content()
        self.assertNotIn("查看更早", content)
        positions = [content.index("消息%04d" % i) for i in range(404)]
        self.assertEqual(positions, sorted(positions))
        for i in range(404):
            self.assertEqual(content.count("消息%04d" % i), 1)
        self.assertEqual(repr(messages), original)
        self.assertFalse(self.o.chat_history.load_earlier())
        self.assertEqual(len(self.o._msg_meta), 404)

    def test_page_does_not_replace_live_reply_or_its_tags(self):
        self.o._replay_session(dict(id="old", messages=self.messages(60)))
        self.o._last_time_day = "2026-11-03"
        self.o._cur, self.o._msg_tag = "assistant", "live_reply"
        self.o._append("新回复上半段", "assistant", extra="live_reply")
        before = self.o.text.tag_ranges("live_reply")
        self.o.chat_history.load_earlier(preserve=True)
        self.o._append("新回复下半段", "assistant", extra="live_reply")
        self.assertEqual(self.o._cur, "assistant")
        self.assertEqual(self.o._msg_tag, "live_reply")
        self.assertEqual(self.o._last_time_day, "2026-11-03")
        self.assertTrue(before)
        ranges = self.o.text.tag_ranges("live_reply")
        self.assertEqual(self.o.text.get(ranges[0], ranges[-1]), "新回复上半段新回复下半段")
        self.assertIsNone(self.o.chat_history.insert_mark)

    def test_clear_cancels_old_session_page_job(self):
        self.o._replay_session(dict(id="old", messages=self.messages(60)))
        self.o.chat_history._schedule()
        self.assertIsNotNone(self.o.chat_history._job)
        self.o._clear(reset_input=False)
        self.o._replay_session(dict(id="new", messages=[dict(role="assistant", text="新会话")]))
        self.root.update_idletasks()
        self.assertEqual(self.o.chat_history.before, 0)
        self.assertIn("新会话", self.content())
        self.assertNotIn("消息", self.content())

    def test_upward_wheel_and_scrollbar_can_load_earlier_at_top(self):
        self.o._replay_session(dict(id="old", messages=self.messages(60)))
        self.o.text.yview_moveto(0)
        self.o.chat_history._wheel(SimpleNamespace(delta=120))
        self.root.update_idletasks()
        self.assertEqual(self.o.chat_history.before, 20)
        self.o.chat_history.yview("moveto", "0")
        self.root.update_idletasks()
        self.assertEqual(self.o.chat_history.before, 0)

    def test_tool_and_empty_pages_finish_and_preserve_held_messages(self):
        messages = [dict(role="tool", text="输出") for _ in range(41)]
        self.o._replay_session(dict(id="s", messages=messages))
        for _ in range(3):
            self.o.chat_history.load_earlier()
        self.assertEqual(self.content().count("工具结果"), 41)
        self.o._replay_held.assert_called_once_with("s")
        self.o._clear(reset_input=False)
        self.o._replay_session(dict(id="empty", messages=[]))
        self.assertEqual(self.content(), "")
        self.assertFalse(self.o.chat_history.load_earlier())
