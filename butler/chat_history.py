"""聊天原文分批回放；向上翻页时保留当前阅读位置。"""
class ChatHistory:
    PAGE_SIZE = 20

    def __init__(self, overlay):
        self.overlay = overlay
        self.text = overlay.text
        self.messages = ()
        self.before = 0
        self.insert_mark = None
        self._job = None
        self._generation = 0
        self._loading = False
        self.text.tag_configure("history_more", foreground=overlay.text.tag_cget("user", "foreground"))
        self.text.tag_bind("history_more", "<Button-1>", lambda _: self.load_earlier())
        self.text.tag_bind("history_more", "<Enter>", lambda _: self.text.configure(cursor="hand2"))
        self.text.tag_bind("history_more", "<Leave>", lambda _: self.text.configure(cursor="xterm"))
        self.text.bind("<MouseWheel>", self._wheel, add="+")
        for sequence in ("<Prior>", "<Control-Home>", "<Button-4>"):
            self.text.bind(sequence, lambda _: self._schedule(), add="+")

    def clear(self):
        self._generation += 1
        if self._job is not None:
            self.text.after_cancel(self._job)
            self._job = None
        self.messages = ()
        self.before = 0
        self.insert_mark = None

    def replay(self, session):
        self.clear()
        self.messages = tuple(session.get("history_archive") or ()) + tuple(session.get("messages") or ())
        self.before = max(0, len(self.messages) - self.PAGE_SIZE)
        self._render(self.messages[self.before:])
        self._header()
        self.text.see("end")

    def _render(self, messages):
        o = self.overlay
        for message in messages:
            role = message.get("role")
            body = str(message.get("text") or "").strip() if role in ("user", "assistant") else ""
            if role == "user" and body:
                shown = o._append_time_line(message.get("created_at"))
                o._echo_user(body, o._new_msg_tag("user", shown), tight=bool(shown))
            elif role == "assistant" and body:
                shown = o._append_time_line(message.get("created_at"))
                o._append(("" if shown else "\n") + body + "\n", "assistant",
                          extra=o._new_msg_tag("assistant", shown))
            elif role == "tool":
                o._append("  · 工具结果\n", "dim")

    def _header(self):
        if self.before:
            self.text.configure(state="normal")
            self.text.insert("1.0", "  ↑ 查看更早的消息（还有 %d 条）\n\n" % self.before, "history_more")
            self.text.configure(state="disabled")

    def load_earlier(self, *, preserve=False):
        if not self.before or self._loading:
            return False
        self._loading = True
        previous_day = self.overlay._last_time_day
        self.text.mark_set("history_view", self.text.index("@0,0"))
        self.text.mark_gravity("history_view", "right")
        try:
            self.text.configure(state="normal")
            header = self.text.tag_ranges("history_more")
            if header:
                self.text.delete(header[0], header[-1])
            self.text.mark_set("history_insert", "1.0")
            self.text.mark_gravity("history_insert", "right")
            self.insert_mark = "history_insert"
            self.overlay._last_time_day = ""
            start = max(0, self.before - self.PAGE_SIZE)
            self._render(self.messages[start:self.before])
            self.overlay._ensure_blank_before()
            self.before = start
            self._header()
            self.text.yview("history_view" if preserve else "1.0")
            return True
        finally:
            self.insert_mark = None
            self.overlay._last_time_day = previous_day
            self.text.mark_unset("history_insert", "history_view")
            self.text.configure(state="disabled")
            self._loading = False

    def _wheel(self, event):
        if event.delta > 0:
            self._schedule()

    def yview(self, *args):
        self.text.yview(*args)
        self._schedule()

    def _schedule(self):
        if self.before and self._job is None:
            generation = self._generation
            def check():
                self._job = None
                if generation == self._generation and self.text.yview()[0] <= .001:
                    self.load_earlier(preserve=True)
            self._job = self.text.after_idle(check)
