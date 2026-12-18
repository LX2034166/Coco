"""第一批桌面能力：记忆、人设、模型、费用与可撤回的消息队列。"""
from __future__ import annotations

import difflib
import hashlib
from pathlib import Path
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from .knowledge import CATEGORIES, KnowledgeStore
from .logsetup import redact
from .message_queue import PendingMessages
from .paths import ROOT
from .preferences import read_settings, update_settings
from .ui_jobs import LatestJob

BG, PANEL, FG, DIM, ACCENT = "#12161c", "#171d25", "#e6e9ee", "#8b98a9", "#68b7f5"


class Phase1UI:
    def __init__(self, overlay):
        self.o = overlay
        self.engine = overlay.engine
        self.store = self.engine.knowledge
        self.preferences = self.engine.preferences
        self.pending = PendingMessages(self.store.path)
        self.usage_job = LatestJob(overlay.events, "usage-read")
        self.queue_job = LatestJob(overlay.events, "queue-read")
        self.dispatch_job = LatestJob(overlay.events, "queue-preflight")
        self.queue_count = 0
        self.paused = bool(self.pending.items())
        self.resume_after_interrupt = False
        self.closing = False
        self.pages = {}
        self.memory_baseline = None
        self.persona_baseline = None
        self.connection_running = False
        self.model_baseline = None
        self.queue_var = tk.StringVar()
        self.context_var = tk.StringVar(value="上下文：等待会话")
        self.bar = tk.Frame(overlay.root, bg=BG)
        self.bar.pack(fill="x", padx=26, pady=(0, 5), before=overlay.text.master)
        tk.Label(self.bar, textvariable=self.queue_var, bg=BG, fg=DIM).pack(side="left")
        self.button(self.bar, "消息队列", self.open_queue).pack(side="left", padx=12)
        self.button(self.bar, "记忆与模型", self.open_settings).pack(side="left")
        self.button(self.bar, "日历", self.open_calendar).pack(side="left", padx=6)
        tk.Label(self.bar, textvariable=self.context_var, bg=BG, fg=DIM).pack(side="right")
        self.queue_window = None
        self.queue_list = None
        self.refresh_queue()
        self.refresh_context()
        from .agent_ui import DispatchPanel
        self.dispatch_panel = DispatchPanel(self)

    def button(self, parent, text, command):
        return tk.Button(parent, text=text, command=command, bg=PANEL, fg=ACCENT,
                         activebackground=BG, activeforeground=FG, relief="flat", padx=10, pady=5, cursor="hand2")

    def label(self, parent, text):
        return tk.Label(parent, text=text, bg=BG, fg=DIM, anchor="w", justify="left", wraplength=700)

    def entry(self, parent, var=None, **kwargs):
        return tk.Entry(parent, textvariable=var, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", **kwargs)

    def editor(self, parent, **kwargs):
        return tk.Text(parent, bg=PANEL, fg=FG, insertbackground=FG, wrap="word", undo=True, relief="flat", **kwargs)

    def report(self, action):
        try:
            return action()
        except Exception as exc:
            messagebox.showerror("未完成", redact(str(exc)), parent=self.o.root)
            return None

    def open_settings(self):
        self.o.open_settings()
        self.o._settings_tabs.select(self.settings_page)

    def open_calendar(self):
        self.open_settings()
        self.inner.select(self.pages["日历"])

    def build(self, parent):
        self.settings_page = parent
        from .vertical_tabs import VerticalTabs
        inner = VerticalTabs(parent, bg=BG, width=14)
        self.inner = inner
        inner.pack(fill="both", expand=True, pady=8)
        for title in ("日历", "记忆", "个人记忆", "上下文", "分工与速度", "实时语音", "模型", "用量", "人设", "学习", "情绪", "成长与近况", "回复自检"):
            frame = tk.Frame(inner, bg=BG)
            inner.add(frame, text=title)
            self.pages[title] = frame
        self.build_memory(self.pages["记忆"])
        from .rag_ui import PersonalMemoryUI
        self.rag_ui = PersonalMemoryUI(self, self.pages["个人记忆"])
        self.build_context(self.pages["上下文"])
        self.build_models(self.pages["模型"])
        self.build_usage(self.pages["用量"])
        self.build_persona(self.pages["人设"])
        from .learning_ui import LearningUI
        self.learning_ui = LearningUI(self, self.pages["学习"])
        from .emotion_ui import EmotionUI
        self.emotion_ui = EmotionUI(self, self.pages["情绪"])
        from .growth_ui import GrowthUI
        self.growth_ui = GrowthUI(self, self.pages["成长与近况"])
        from .review_ui import ReviewUI
        self.review_ui = ReviewUI(self, self.pages["回复自检"])
        from .agent_ui import AgentUI
        self.agent_ui = AgentUI(self, self.pages["分工与速度"])
        from .calendar_ui import CalendarUI
        self.calendar_ui = CalendarUI(self, self.pages["日历"])
        from .realtime_voice_ui import RealtimeVoiceUI
        self.realtime_voice_ui = RealtimeVoiceUI(self, self.pages["实时语音"])
        if getattr(self.o, "phase2", None) is not None:
            self.o.phase2.build(inner)

    def memory_state(self):
        return (self.category.get(), self.title.get(), self.memory_body.get("1.0", "end-1c"))

    def allow_memory_switch(self):
        return self.memory_baseline is None or self.memory_state() == self.memory_baseline or messagebox.askyesno(
            "记忆尚未保存", "放弃这条记忆的未保存修改？", parent=self.o.root)

    def build_memory(self, parent):
        self.label(parent, "独立记忆 · 首次继承内核自带的旧记忆，之后与内核分开管理；归档保留历史。最多显示 500 条。 ").pack(fill="x", padx=10, pady=8)
        self.search = tk.StringVar()
        self.include_archived = tk.BooleanVar()
        top = tk.Frame(parent, bg=BG)
        top.pack(fill="x", padx=10)
        self.entry(top, self.search).pack(side="left", fill="x", expand=True)
        self.button(top, "搜索", self.refresh_memory).pack(side="left", padx=6)
        tk.Checkbutton(top, text="含归档", variable=self.include_archived, command=self.refresh_memory,
                       bg=BG, fg=FG, selectcolor=PANEL).pack(side="left")
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=10, pady=8)
        self.memory_list = tk.Listbox(body, bg=PANEL, fg=FG, selectbackground="#294a67", exportselection=False, width=24)
        self.memory_list.pack(side="left", fill="y", padx=(0, 10))
        self.memory_list.bind("<<ListboxSelect>>", self.select_memory)
        detail = tk.Frame(body, bg=BG)
        detail.pack(side="left", fill="both", expand=True)
        row = tk.Frame(detail, bg=BG)
        row.pack(fill="x")
        self.category = tk.StringVar(value="资料")
        ttk.Combobox(row, textvariable=self.category, values=CATEGORIES, state="readonly", width=12).pack(side="left")
        self.title = tk.StringVar()
        self.entry(row, self.title).pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.memory_body = self.editor(detail, height=10)
        self.memory_body.pack(fill="both", expand=True, pady=8)
        actions = tk.Frame(detail, bg=BG)
        actions.pack(fill="x")
        for text, command in (("新建", self.new_memory), ("保存", self.save_memory),
                              ("归档 / 恢复", self.archive_memory), ("版本对比", self.memory_history)):
            self.button(actions, text, command).pack(side="left", padx=(0, 5))
        self.note_id, self.note_archived = "", False
        self.memory_baseline = self.memory_state()
        self.refresh_memory()

    def refresh_memory(self):
        self.memory_items = self.store.notes(self.search.get(), self.include_archived.get())
        self.memory_list.delete(0, "end")
        for note in self.memory_items:
            self.memory_list.insert("end", ("[归档] " if note["archived"] else "") + note["category"] + " · " + note["title"])

    def select_memory(self, event=None):
        selection = self.memory_list.curselection()
        if not selection or not self.allow_memory_switch():
            return
        note = self.memory_items[selection[0]]
        self.note_id, self.note_archived = note["id"], bool(note["archived"])
        self.category.set(note["category"])
        self.title.set(note["title"])
        self.memory_body.delete("1.0", "end")
        self.memory_body.insert("1.0", note["body"])
        self.memory_baseline = self.memory_state()

    def new_memory(self):
        if not self.allow_memory_switch():
            return
        self.note_id, self.note_archived = "", False
        self.category.set("资料")
        self.title.set("")
        self.memory_body.delete("1.0", "end")
        self.memory_baseline = self.memory_state()

    def save_memory(self):
        def save():
            self.note_id = self.store.save_note(*self.memory_state(), self.note_id, self.note_archived)
            self.memory_baseline = self.memory_state()
            self.refresh_memory()
        self.report(save)

    def archive_memory(self):
        if not self.note_id:
            return
        old = self.note_archived
        self.note_archived = not old
        try:
            self.note_id = self.store.save_note(*self.memory_state(), self.note_id, self.note_archived)
            self.memory_baseline = self.memory_state()
            self.refresh_memory()
        except Exception as exc:
            self.note_archived = old
            messagebox.showerror("未完成", redact(str(exc)), parent=self.o.root)

    def history_window(self, title, versions, current, use):
        window = tk.Toplevel(self.o.root)
        window.title(title)
        window.geometry("900x620")
        window.configure(bg=BG)
        window.transient(self.o.root)
        choices = tk.Listbox(window, height=5, bg=PANEL, fg=FG, exportselection=False)
        choices.pack(fill="x", padx=12, pady=12)
        for item in versions:
            choices.insert("end", item["at"])
        diff = self.editor(window)
        diff.pack(fill="both", expand=True, padx=12)
        def show(_event=None):
            selected = choices.curselection()
            if selected:
                diff.configure(state="normal")
                diff.delete("1.0", "end")
                diff.insert("1.0", "\n".join(difflib.unified_diff(versions[selected[0]]["body"].splitlines(), current.splitlines(), fromfile="历史版本", tofile="当前编辑内容", lineterm="")) or "内容相同")
                diff.configure(state="disabled")
        choices.bind("<<ListboxSelect>>", show)
        def restore():
            selected = choices.curselection()
            if selected:
                use(versions[selected[0]])
                window.destroy()
        self.button(window, "将所选版本放入编辑器（需再点保存）", restore).pack(pady=12)

    def memory_history(self):
        if self.note_id:
            def use(version):
                self.category.set(version["category"])
                self.title.set(version["title"])
                self.memory_body.delete("1.0", "end")
                self.memory_body.insert("1.0", version["body"])
            self.history_window("记忆版本", self.store.versions(self.note_id), self.memory_body.get("1.0", "end-1c"), use)

    def build_context(self, parent):
        self.label(parent, "上下文接近预算时先交接再压缩；原始消息保留在会话历史中。Token 为本地粗估。 ").pack(fill="x", padx=12, pady=12)
        self.context_detail = self.editor(parent, height=12)
        self.context_detail.pack(fill="both", expand=True, padx=12)
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", padx=12, pady=10)
        self.button(row, "刷新状态", self.refresh_context).pack(side="left")
        self.button(row, "查看完整会话历史", self.show_history).pack(side="left", padx=10)
        self.refresh_context()

    def refresh_context(self, status=None):
        status = self.engine.context_status() if status is None else status
        self.context_var.set("上下文 ≈%s token · %d%%" % (status["estimated_tokens"], status["characters"] * 100 // max(1, status["budget"])))
        editor = getattr(self, "context_detail", None)
        if editor is not None and editor.winfo_exists():
            editor.configure(state="normal")
            editor.delete("1.0", "end")
            editor.insert("1.0", "字符：%d / %d\n上次交接：%s\n\n当前交接笔记：\n%s" % (
                status["characters"], status["budget"], status["last_handoff"], (self.engine.session or {}).get("summary", "尚无")))
            editor.configure(state="disabled")

    def show_history(self):
        session = self.engine.ensure_session()
        window = tk.Toplevel(self.o.root)
        window.title("完整会话历史 · 本地原文")
        window.geometry("900x650")
        editor = self.editor(window)
        scroll = tk.Scrollbar(window, command=editor.yview)
        scroll.pack(side="right", fill="y")
        editor.configure(yscrollcommand=scroll.set)
        editor.pack(fill="both", expand=True)
        for message in list(session.get("history_archive") or []) + list(session.get("messages") or []):
            editor.insert("end", "[%s] %s\n\n" % (message.get("role", ""), redact(str(message.get("text") or ""))))
        editor.configure(state="disabled")

    def build_models(self, parent):
        self.label(parent, "新增连接请先保存，再点击启用。更换地址时须重填 API Key。\n单价按每百万 Token 计，留空表示未计价。看图需模型支持。")
        self.profile_labels = {"新连接": ""}
        for key, value in self.preferences.public_profiles().items():
            self.profile_labels[value["name"] + " · " + key[:6]] = key
        self.profile_choice = tk.StringVar(value=next((label for label, key in self.profile_labels.items() if key == self.preferences.active()), "新连接"))
        selector = ttk.Combobox(parent, values=list(self.profile_labels), textvariable=self.profile_choice, state="readonly")
        selector.pack(fill="x", padx=10)
        selector.bind("<<ComboboxSelected>>", lambda _e: self.load_profile())
        grid = tk.Frame(parent, bg=BG)
        grid.pack(fill="x", padx=10, pady=8)
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)
        self.model_fields = {}
        fields = [("name", "连接名称"), ("model", "模型名称"), ("base_url", "接口基地址"), ("protocol", "协议"),
                  ("input_rate", "输入单价"), ("output_rate", "输出单价"), ("cache_rate", "缓存命中单价"),
                  ("currency", "计价币种"), ("exchange_rate", "美元折算人民币"), ("context_char_budget", "上下文字符预算")]
        for index, (key, title) in enumerate(fields):
            row, col = index // 2, (index % 2) * 2
            tk.Label(grid, text=title, bg=BG, fg=DIM).grid(row=row, column=col, sticky="w", pady=4, padx=(0, 6))
            var = tk.StringVar()
            self.model_fields[key] = var
            if key in ("protocol", "currency"):
                widget = ttk.Combobox(grid, textvariable=var, values=("openai", "anthropic") if key == "protocol" else ("CNY", "USD"), state="readonly", width=12)
            else:
                widget = self.entry(grid, var)
            widget.grid(row=row, column=col + 1, sticky="ew", padx=(0, 12))
        self.api_key = tk.StringVar()
        tk.Label(grid, text="API Key（同址留空保留）", bg=BG, fg=DIM).grid(row=5, column=0, sticky="w")
        self.entry(grid, self.api_key, show="●").grid(row=5, column=1, sticky="ew", padx=(0, 12))
        self.vision = tk.BooleanVar()
        tk.Checkbutton(grid, text="模型支持看图", variable=self.vision, bg=BG, fg=FG, selectcolor=PANEL).grid(row=5, column=2, columnspan=2, sticky="w")
        actions = tk.Frame(parent, bg=BG)
        actions.pack(fill="x", padx=10, pady=8)
        for text, command in (("新建连接", self.new_profile), ("保存连接", self.save_profile),
                              ("启用所选连接", self.activate_profile), ("测试连接（少量调用）", self.test_connection)):
            self.button(actions, text, command).pack(side="left", padx=(0, 5))
        self.model_status = tk.StringVar()
        tk.Label(parent, textvariable=self.model_status, bg=BG, fg=ACCENT, wraplength=700, justify="left").pack(fill="x", padx=10)
        self.model_baseline = None
        self.load_profile()

    def model_state(self):
        return tuple(var.get() for var in self.model_fields.values()) + (self.api_key.get(), self.vision.get())

    def allow_model_switch(self):
        return self.model_baseline is None or self.model_state() == self.model_baseline or messagebox.askyesno(
            "模型连接尚未保存", "放弃当前连接的未保存修改？", parent=self.o.root)

    def load_profile(self):
        if not self.allow_model_switch():
            self.profile_choice.set(self.previous_profile_choice)
            return
        key = self.profile_labels.get(self.profile_choice.get(), "")
        cfg = self.preferences.public_profiles().get(key)
        cfg = cfg or {}
        self.profile_id = key
        defaults = {"name": "新连接", "model": "", "base_url": "", "protocol": "openai", "currency": "CNY", "exchange_rate": 7.2, "context_char_budget": 100000}
        for field, var in self.model_fields.items():
            value = cfg.get(field, defaults.get(field, ""))
            var.set("" if value is None else value)
        self.api_key.set("")
        self.vision.set(bool(cfg.get("vision", False)))
        self.model_status.set("当前使用：" + str(self.engine.cfg.get("_profile_name", "新连接")) + "；修改后保存并启用才会切换。")
        self.previous_profile_choice = self.profile_choice.get()
        self.model_baseline = self.model_state()

    def new_profile(self):
        if not self.allow_model_switch():
            return
        self.profile_id = ""
        self.profile_choice.set("新连接")
        for field, var in self.model_fields.items():
            var.set({"protocol": "openai", "currency": "CNY", "exchange_rate": "7.2", "context_char_budget": "100000"}.get(field, ""))
        self.api_key.set("")
        self.vision.set(False)
        self.previous_profile_choice = self.profile_choice.get()
        self.model_baseline = self.model_state()

    def save_profile(self):
        def save():
            fields = {key: var.get() for key, var in self.model_fields.items()}
            fields["vision"] = self.vision.get()
            supplied = self.api_key.get() or None
            key = self.preferences.save(fields, self.profile_id, supplied)
            self.profile_id = key
            label = fields["name"] + " · " + key[:6]
            self.profile_labels[label] = key
            for child in self.pages["模型"].winfo_children():
                if isinstance(child, ttk.Combobox):
                    child.configure(values=list(self.profile_labels))
            self.profile_choice.set(label)
            self.api_key.set("")
            self.previous_profile_choice = label
            self.model_baseline = self.model_state()
            self.model_status.set("连接已保存。当前任务不变；点启用后用于下一轮。")
        self.report(save)

    def activate_profile(self):
        def activate():
            if self.engine.busy:
                raise ValueError("请先等待当前任务结束，再切换模型")
            key = self.profile_id
            if not key:
                raise ValueError("请先保存新连接")
            self.preferences.activate(key)
            self.engine.refresh_config()
            self.model_status.set("已启用：" + str(self.engine.cfg.get("_profile_name", "新连接")))
            self.refresh_context()
        self.report(activate)

    def test_connection(self):
        if self.connection_running:
            return
        if self.engine.busy:
            self.model_status.set("请先等当前任务结束，再测试连接。")
            return
        if self.model_state() != self.model_baseline:
            self.model_status.set("请先保存当前修改，再测试。")
            return
        if self.api_key.get():
            self.model_status.set("请先保存连接，再测试；输入框中的凭据不会写入其他文件。")
            return
        if not self.profile_id:
            self.model_status.set("请先保存新连接。")
            return
        cfg = dict(self.engine.cfg)
        if self.profile_id:
            cfg.update(self.preferences.profiles()[self.profile_id])
            cfg["_profile_name"] = cfg["name"]
            cfg["_pricing"] = {k: cfg.get(k) for k in ("input_rate", "output_rate", "cache_rate", "currency", "exchange_rate")}
        cfg.update(max_tokens=64, request_timeout_sec=20)
        for field in ("_abort_event", "_usage_hook", "_balance_hook", "_memory_prompt"):
            cfg.pop(field, None)
        self.connection_running = True
        self.model_status.set("正在测试，仅发送一条无个人内容的短消息…")
        store, events = self.store, self.o.events
        def worker():
            from . import model_client
            messages = [{"role": "user", "text": "请只回复：连接成功"}]
            try:
                result = model_client.stream_chat(cfg, messages, [], lambda *_: None)
                store.record(cfg, result, messages, purpose="连接测试")
                event = {"type": "phase1_connection", "message": "连接成功，已记录本次测试用量。"}
            except Exception as exc:
                event = {"type": "phase1_connection", "message": "连接失败，请核对网络、地址、模型及授权。", "balance": getattr(exc, "balance", False)}
            events.put(event)
        threading.Thread(target=worker, daemon=True, name="model-connection-check").start()

    def build_usage(self, parent):
        self.label(parent, "仅统计升级后的本机调用，包含交接、子任务与连接测试。金额按连接单价估算；未计价调用不计入预算金额。\n失败/断流调用也可能被服务商计费。不能查询账户余额。").pack(fill="x", padx=12, pady=12)
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", padx=12)
        self.label(row, "月预算 ¥（0 为关闭提醒）").pack(side="left")
        self.budget = tk.StringVar(value=str(self.preferences.budget()))
        self.entry(row, self.budget, width=12).pack(side="left", padx=10)
        self.button(row, "保存预算", lambda: self.report(lambda: self.preferences.set_budget(self.budget.get()))).pack(side="left")
        self.button(row, "刷新用量", self.refresh_usage).pack(side="left", padx=10)
        self.usage_editor = self.editor(parent, height=12)
        self.usage_editor.pack(fill="both", expand=True, padx=12, pady=12)
        self.refresh_usage()

    def refresh_usage(self, background=False):
        editor = getattr(self, "usage_editor", None)
        if editor is None or not editor.winfo_exists():
            return
        if background:
            self.usage_job.submit(lambda: (self.store.month(), self.preferences.budget()), self._usage_ready)
            return
        self._usage_ready((self.store.month(), self.preferences.budget()), None)

    def _usage_ready(self, result, error):
        editor = getattr(self, "usage_editor", None)
        if error is not None or editor is None or not editor.winfo_exists():
            return
        summary, budget = result
        editor.configure(state="normal")
        editor.delete("1.0", "end")
        editor.insert("1.0", "%s · 已计价约 ¥%.4f / 预算 ¥%.2f\n未计价 %d 次；Token 粗估 %d 次\n\n" % (
            summary["month"], summary["cost_cny"], budget, summary["unpriced"], summary["estimated"]))
        for row in summary["rows"]:
            editor.insert("end", "%s / %s\n%d 次 · 输入 %s · 输出 %s · 缓存命中 %s · 约 ¥%.4f\n\n" % (
                row["profile"], row["model"], row["requests"], row["input_tokens"], row["output_tokens"], row["cached_tokens"], row["cost_cny"]))
        editor.configure(state="disabled")

    def build_persona(self, parent):
        self.label(parent, "人格正文与工作规则分开管理；历史完整保留。保存后下一轮生效，表达偏好和经验可在学习页查看、纠正、撤回。").pack(fill="x", padx=10, pady=8)
        self.tone = tk.StringVar(value=read_settings(self.preferences.path).get("reply_tone", "原有人设"))
        self.tone_baseline = self.tone.get()
        ttk.Combobox(parent, values=("原有人设", "工作简洁", "闲聊自然"), textvariable=self.tone, state="readonly").pack(fill="x", padx=10)
        self.persona_editor = self.editor(parent, height=10)
        self.persona_editor.pack(fill="both", expand=True, padx=10, pady=8)
        self.persona_target = ROOT / "persona.md"
        self.reload_persona(initial=True)
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", padx=10, pady=8)
        for text, command in (("保存人设", self.save_persona), ("重新载入", self.reload_persona),
                              ("版本对比", self.persona_history), ("预览生效提示词", self.preview_prompt)):
            self.button(row, text, command).pack(side="left", padx=(0, 6))

    def reload_persona(self, initial=False):
        if not initial and self.persona_editor.get("1.0", "end-1c") != self.persona_baseline:
            if not messagebox.askyesno("未保存", "放弃当前人设修改并重新载入？", parent=self.o.root):
                return
        text = self.persona_target.read_text(encoding="utf-8") if self.persona_target.exists() else ""
        self.persona_editor.delete("1.0", "end")
        visible = text if self.persona_target.exists() else (ROOT / "core" / "persona.md").read_text(encoding="utf-8")
        self.persona_editor.insert("1.0", redact(visible))
        self.persona_baseline = redact(visible)
        self.persona_digest = hashlib.sha256(text.encode()).hexdigest()

    def save_persona(self):
        def save():
            text = self.persona_editor.get("1.0", "end-1c")
            self.persona_digest = self.store.save_persona(text, self.persona_digest, self.persona_target)
            update_settings({"reply_tone": self.tone.get()}, self.preferences.path)
            self.persona_baseline = text
            self.tone_baseline = self.tone.get()
            messagebox.showinfo("已保存", "人设已保存，下一轮生效。当前任务继续使用本轮人设。", parent=self.o.root)
        self.report(save)

    def persona_history(self):
        def use(version):
            self.persona_editor.delete("1.0", "end")
            self.persona_editor.insert("1.0", version["body"])
        self.history_window("人设版本", self.store.persona_versions(), self.persona_editor.get("1.0", "end-1c"), use)

    def preview_prompt(self):
        from . import engine as engine_module
        cfg = dict(self.engine.cfg, _tone=self.tone.get(), _memory_prompt=self.store.prompt(),
                   _learning_prompt=self.engine.learning.prompt(),
                    _growth_prompt=self.engine.growth.prompt(),
                   _learning_enabled=read_settings(self.preferences.path).get("learning_enabled", True))
        prompt = engine_module._build_prompt_with_summary(cfg, cfg.get("workspace", str(ROOT)))
        window = tk.Toplevel(self.o.root)
        window.title("当前已保存人设的生效提示词预览（不调用模型）")
        window.geometry("900x650")
        editor = self.editor(window)
        editor.pack(fill="both", expand=True)
        editor.insert("1.0", redact(prompt))
        editor.configure(state="disabled")

    def dirty(self):
        if not self.pages or not self.settings_page.winfo_exists():
            return False
        return (self.memory_state() != self.memory_baseline or self.persona_editor.get("1.0", "end-1c") != self.persona_baseline
                or self.model_state() != self.model_baseline or self.tone.get() != self.tone_baseline
                  or self.learning_ui.dirty() or self.rag_ui.dirty() or self.growth_ui.dirty() or self.review_ui.dirty() or self.agent_ui.dirty() or self.calendar_ui.dirty() or self.realtime_voice_ui.dirty()
                or (getattr(self.o, "phase2", None) is not None and self.o.phase2.dirty()))

    def can_close(self):
        if hasattr(self, "calendar_ui") and self.calendar_ui.writing():
            self.calendar_ui.status.set("日历正在保存，请稍后再关闭。")
            return False
        if hasattr(self, "agent_ui") and self.agent_ui.writing():
            self.agent_ui.status.set("分工设置正在保存，请稍后再关闭。")
            return False
        if hasattr(self, "review_ui") and self.review_ui.writing():
            self.review_ui.status.set("设置或日程正在保存，请稍后再关闭。")
            return False
        if self.pages and self.settings_page.winfo_exists():
            if self.dirty() and not messagebox.askyesno("未保存的修改", "关闭设置并放弃未保存的记忆、人设、成长、分工、语音或连接修改？", parent=self.o.root):
                return False
            self.api_key.set("")
            self.realtime_voice_ui.secret.set("")
        if hasattr(self, "agent_ui"):
            self.agent_ui.close()
        if hasattr(self, "calendar_ui"):
            self.calendar_ui.close()
        self.pages = {}
        return True

    def enqueue(self, text, payload, text_only=False, paths=(), origin="desktop"):
        session = self.engine.ensure_session()
        self.pending.add(session["id"], text, payload, text_only, paths, origin=origin)
        self.refresh_queue()

    def refresh_queue(self, background=False):
        if background:
            self.queue_job.submit(self.pending.items, self._queue_ready)
            return
        self._queue_ready(self.pending.items(), None)

    def _queue_ready(self, items, error):
        if error is not None or self.closing:
            return
        self.queue_count = len(items)
        self.queue_var.set("排队 %d 条%s" % (len(items), " · 已暂停" if self.paused else ""))
        if self.queue_list is not None and self.queue_list.winfo_exists():
            self.queue_items = items
            self.queue_list.delete(0, "end")
            for item in items:
                prefix = "待核对 · " if item["state"] == "handed" else ("优先 · " if item["priority"] else "")
                self.queue_list.insert("end", prefix + ("手机 · " if item.get("origin") == "mobile" else "") + item["text"][:100])

    def open_queue(self):
        if self.queue_window is not None and self.queue_window.winfo_exists():
            self.queue_window.deiconify()
            self.queue_window.lift()
            return
        window = self.queue_window = tk.Toplevel(self.o.root)
        window.title("消息队列")
        window.geometry("700x380")
        window.configure(bg=BG)
        self.label(window, "忙时发送会排队；立即发送会先请求中断当前任务。重启、失败或手动中断后暂停，需点恢复。 ").pack(fill="x", padx=12, pady=12)
        self.queue_list = tk.Listbox(window, bg=PANEL, fg=FG, selectbackground="#294a67", exportselection=False)
        self.queue_list.pack(fill="both", expand=True, padx=12)
        row = tk.Frame(window, bg=BG)
        row.pack(fill="x", padx=12, pady=12)
        for text, command in (("立即发送所选", self.send_immediately), ("撤回到输入框", self.withdraw),
                              ("恢复队列", self.resume), ("暂停队列", self.pause)):
            self.button(row, text, command).pack(side="left", padx=(0, 6))
        self.refresh_queue()

    def selected_pending(self):
        selection = self.queue_list.curselection()
        return self.queue_items[selection[0]] if selection else None

    def send_immediately(self):
        item = self.selected_pending()
        if item is None:
            return
        self.pending.prioritize(item["id"])
        self.paused = False
        if self.o.busy:
            self.resume_after_interrupt = True
            self.o.stop_speaking()
            self.engine.abort()
            self.o._cancel_ask("插话中断")
        else:
            self.dispatch()
        self.refresh_queue()

    def withdraw(self):
        item = self.selected_pending()
        if item is None:
            return
        if self.o.entry.get().strip() or self.o.workspace.paths:
            messagebox.showinfo("保留当前草稿", "请先处理主输入框的文字或附件，再撤回排队消息。", parent=self.queue_window)
            return
        self.o.entry.insert(0, item["text"])
        self.o.workspace.add_files([Path(p) for p in item["paths"]])
        self.o.workspace.text_only_next = bool(item["text_only"])
        self.pending.remove(item["id"])
        self.refresh_queue()

    def resume(self):
        self.paused = False
        self.engine._balance_exhausted = False
        self.dispatch()

    def pause(self):
        self.paused = True
        self.refresh_queue()

    def dispatch(self, background=False):
        if getattr(self.o, "voice_call", None) is not None and self.o.voice_call.active:
            return
        if self.closing or self.paused or self.o.busy or self.engine.busy or self.o._ask_pending is not None:
            return
        if background:
            def check():
                return self.o.held.snapshot()["enabled"], self.pending.items()

            def ready(result, error):
                if getattr(self.o, "voice_call", None) is not None and self.o.voice_call.active:
                    return
                if error is not None:
                    self.paused = True
                    self.o._append("\n  队列预检失败，消息保留在本机；请稍后手动恢复。\n", "err")
                    return
                if (self.closing or self.paused or self.o.busy or self.engine.busy
                        or self.o._ask_pending is not None or self.o._hold_state["enabled"] or result[0]):
                    return
                self._dispatch_items(result[1])

            self.dispatch_job.submit(check, ready)
            return
        if self.o.held.snapshot()["enabled"]:
            return
        items = self.pending.items()
        self._dispatch_items(items)

    def _dispatch_items(self, items):
        if not items:
            self._queue_ready([], None)
            return
        item = items[0]
        if item["state"] == "handed":
            self.paused = True
            self.o._append("\n  上次有消息已移交，执行结果需核对。请查看任务记录，再手动立即发送或撤回；不会自动重放。\n", "dim")
        elif self.engine.ensure_session()["id"] != item["session_id"]:
            self.paused = True
            self.o._append("\n  队列属于另一会话，请打开原会话后恢复，或撤回消息。\n", "dim")
        else:
            # 保留移交记录；若此处崩溃，重启后标为待核对，既不丢文字也不自动重放。
            self.pending.handoff(item["id"])
            if self.o._submit_turn(item["text"], item["payload"], bool(item["text_only"]), image_paths=item["paths"], origin=item.get("origin", "desktop")):
                self.pending.remove(item["id"])
            else:
                self.pending.restore(item["id"])
                self.paused = True
        self.refresh_queue()

    def handle(self, event):
        kind = event.get("type")
        self.dispatch_panel.handle(event)
        if kind == "dispatch_warning" and hasattr(self, "agent_ui") and self.pages:
            self.agent_ui.status.set(event["message"])
        if kind == "personal_memory_search" and hasattr(self, "rag_ui"):
            self.rag_ui.handle(event)
            return
        if kind == "phase1_connection":
            self.connection_running = False
            if hasattr(self, "model_status"):
                self.model_status.set(event["message"])
            if event.get("balance"):
                self.o._append("\n  " + event["message"] + "\n", "err")
            self.refresh_usage()
        elif kind in ("balance_exhausted", "budget_notice", "accounting_warning"):
            self.o._append("\n  " + event["message"] + "\n", "err" if kind == "balance_exhausted" else "dim")
            if kind == "balance_exhausted":
                self.paused = True
                self.refresh_queue()
            try:
                if self.o.tray_api:
                    self.o.tray_api.notify("Coco · 费用提醒", event["message"])
            except Exception:
                pass
        elif kind == "accounting":
            self.refresh_usage(background=True)
        elif kind == "context_status":
            self.refresh_context(event.get("status"))

    def finished(self, event):
        if event.get("balance_exhausted") or (event.get("state") != "completed" and not self.resume_after_interrupt):
            self.paused = True
        self.resume_after_interrupt = False
        self.refresh_queue(background=True)
        self.refresh_context()
        if not self.closing:
            self.o.root.after_idle(lambda: self.dispatch(background=True))
