"""学习记录的人工审阅、纠正和撤回；不发起模型调用。"""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk, messagebox

from .preferences import read_settings, update_settings
from .learning_policy import SCOPES, CONDITIONS

STATES = {"全部": "", "已生效": "active", "待确认": "pending", "待复核": "review", "已停用": "archived", "已拒绝": "rejected"}


class LearningUI:
    def __init__(self, helper, page):
        self.h, self.page = helper, page
        self.store = helper.engine.learning
        self.selected = None
        self.baseline = ""
        self.scope = tk.StringVar(value="长期")
        self.condition = tk.StringVar(value="一般交流")
        self.valid_until = tk.StringVar()
        self.review_at = tk.StringVar()
        self.meta_baseline = self._metadata()
        self.enabled = tk.BooleanVar(value=read_settings(helper.preferences.path).get("learning_enabled", True))
        helper.label(page, "临时要求留在当前对话；明确的持续偏好才学习。推测、一般事实和核心设定待确认。\n阶段偏好到期停止使用，原记录保留；待复核不会带入回复。最多显示500条。").pack(fill="x", padx=10, pady=8)
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=10)
        tk.Checkbutton(row, text="允许从明确反馈中学习", variable=self.enabled, command=self.save_enabled,
                       bg="#12161c", fg="#e6e9ee", selectcolor="#171d25").pack(side="left")
        self.filter = tk.StringVar(value="全部")
        combo = ttk.Combobox(row, textvariable=self.filter, values=tuple(STATES), state="readonly", width=10)
        combo.pack(side="left", padx=10)
        combo.bind("<<ComboboxSelected>>", lambda _event: self.refresh())
        helper.button(row, "刷新", self.refresh).pack(side="left")
        body = tk.Frame(page, bg="#12161c")
        body.pack(fill="both", expand=True, padx=10, pady=8)
        self.list = tk.Listbox(body, bg="#171d25", fg="#e6e9ee", width=26, exportselection=False)
        self.list.pack(side="left", fill="y", padx=(0, 10))
        self.list.bind("<<ListboxSelect>>", self.select)
        detail = tk.Frame(body, bg="#12161c")
        detail.pack(side="left", fill="both", expand=True)
        self.source = helper.editor(detail, height=6)
        self.source.pack(fill="both", expand=True)
        self.source.configure(state="disabled")
        scope_row = tk.Frame(detail, bg="#12161c")
        scope_row.pack(fill="x", pady=5)
        for variable, values in ((self.scope, tuple(SCOPES.values())), (self.condition, tuple(CONDITIONS.values()))):
            ttk.Combobox(scope_row, textvariable=variable, values=values, state="readonly", width=12).pack(side="left", padx=(0, 8))
        for label, variable in (("截止时间", self.valid_until), ("复核时间", self.review_at)):
            row = tk.Frame(detail, bg="#12161c")
            row.pack(fill="x", pady=2)
            helper.label(row, label + "：").pack(side="left")
            ttk.Entry(row, textvariable=variable).pack(side="left", fill="x", expand=True)
        helper.label(detail, "时间填 YYYY-MM-DD 或完整时间；阶段至少填一项，日期当天 00:00 起停止使用。").pack(fill="x")
        helper.label(detail, "拟用于以后的内容（可编辑后确认生效）：").pack(fill="x", pady=(8, 0))
        self.editor = helper.editor(detail, height=5)
        self.editor.pack(fill="both", expand=True, pady=5)
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=10, pady=(0, 8))
        for label, action in (("确认 / 保存修改并生效", self.approve), ("拒绝建议", self.reject),
                              ("停用", self.archive), ("撤回并恢复上一版", self.undo)):
            helper.button(row, label, lambda fn=action: helper.report(fn)).pack(side="left", padx=(0, 5))
        self.refresh(force=True)

    def dirty(self):
        return bool(self.page.winfo_exists() and (self.editor.get("1.0", "end-1c") != self.baseline or self._metadata() != self.meta_baseline))

    def _metadata(self):
        return (self.scope.get(), self.condition.get(), self.valid_until.get(), self.review_at.get())

    def _discard(self):
        return not self.dirty() or messagebox.askyesno("学习记录未保存", "放弃这条学习记录的未保存修改？", parent=self.h.o.root)

    def save_enabled(self):
        previous = not self.enabled.get()
        try:
            update_settings({"learning_enabled": self.enabled.get()}, self.h.preferences.path)
        except Exception:
            self.enabled.set(previous)
            messagebox.showerror("学习开关未保存", "请检查设置文件是否可写，原开关保持不变。", parent=self.h.o.root)

    def refresh(self, force=False):
        if not force and not self._discard():
            return
        self.items = self.store.items(STATES.get(self.filter.get(), ""))
        self.list.delete(0, "end")
        labels = {value: key for key, value in STATES.items()}
        for item in self.items:
            self.list.insert("end", "[%s] %s · %s" % (labels[item["effective_status"]], item["kind"], item["title"]))
        self.selected, self.baseline = None, ""
        self.scope.set("长期")
        self.condition.set("一般交流")
        self.valid_until.set("")
        self.review_at.set("")
        self.meta_baseline = self._metadata()
        self.editor.delete("1.0", "end")
        self.source.configure(state="normal")
        self.source.delete("1.0", "end")
        self.source.configure(state="disabled")

    def select(self, _event=None):
        choice = self.list.curselection()
        if not choice or not self._discard():
            return
        item = self.items[choice[0]]
        self.selected, self.baseline = item, item["body"]
        self.scope.set(SCOPES.get(item["scope"], "长期"))
        self.condition.set(CONDITIONS.get(item["condition"], "一般交流"))
        self.valid_until.set(item["valid_until"])
        self.review_at.set(item["review_at"])
        self.meta_baseline = self._metadata()
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", item["body"])
        self.source.configure(state="normal")
        self.source.delete("1.0", "end")
        self.source.insert("1.0", "主题：%s\n状态：%s；来源：%s\n用户原话：%s\n会话：%s\n时间：%s" % (item["title"], item["status"], item["source"], item["quote"], item["session_id"] or "手动", item["at"]))
        if item["review_reason"]:
            self.source.insert("end", "\n待复核原因：" + item["review_reason"])
        conflicts = [n for n in self.store.items("active") if n["kind"] == item["kind"] and n["topic"] == item["topic"]
                     and n["condition"] == item["condition"] and n["scope"] == item["scope"] and n["id"] != item["id"]]
        if conflicts:
            self.source.insert("end", "\n确认后将替换：" + conflicts[0]["body"])
        self.source.configure(state="disabled")

    def approve(self):
        if not self.selected:
            return
        item = self.selected
        body = self.editor.get("1.0", "end-1c")
        if item["kind"] == "核心设定" and not messagebox.askyesno("确认核心设定", "将这条内容用于以后的身份、称呼或关系设定？\n" + body, parent=self.h.o.root):
            return
        item_id = item["id"]
        if body != item["body"] or self._metadata() != self.meta_baseline or item["review_reason"]:
            self.store.revise(item_id, body, scope=next(k for k, v in SCOPES.items() if v == self.scope.get()),
                              condition=next(k for k, v in CONDITIONS.items() if v == self.condition.get()),
                              valid_until=self.valid_until.get().strip(), review_at=self.review_at.get().strip())
        else:
            self.store.decide(item_id, True)
        self.refresh(force=True)

    def reject(self):
        if self.selected and self._discard():
            self.store.decide(self.selected["id"], False)
            self.refresh(force=True)

    def archive(self):
        if self.selected and self._discard():
            self.store.archive(self.selected["id"])
            self.refresh(force=True)

    def undo(self):
        if self.selected and self._discard():
            self.store.undo(self.selected["id"])
            self.refresh(force=True)
