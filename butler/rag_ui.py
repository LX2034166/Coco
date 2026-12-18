"""个人记忆管理与本地检索；界面线程不运行嵌入模型。"""
import json
import threading
import tkinter as tk
from tkinter import ttk, messagebox
import uuid

from .knowledge import CATEGORIES
from .rag import KINDS
from .logsetup import redact

FILTERS = {"全部": "", "已确认": "active", "待确认": "pending", "生活原话": "episode", "旧版事实": "superseded", "已归档": "archived", "已拒绝": "rejected"}
SOURCE_LABELS = {"manual": "手动填写", "explicit": "用户明确表达", "proposal": "Coco建议", "conversation": "历史用户原话", "legacy": "旧记忆"}


class PersonalMemoryUI:
    def __init__(self, helper, page):
        self.h, self.page, self.store = helper, page, helper.store.rag
        self.selected, self.baseline, self.token = None, None, ""
        if self.store is None:
            helper.label(page, "个人记忆库未在此实例启用。").pack(padx=15, pady=20)
            return
        options = self.store.options()
        helper.label(page, "本机个人记忆 · 事实、待确认建议与历史原话分开。只检索少量相关资料；选中片段仍会随回复发送给当前聊天模型。\n敏感资料建议手动填写；密码与密钥不进库。归档停止检索，版本仍保留。").pack(fill="x", padx=10, pady=5)
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=10)
        self.flags = {}
        for key, label in (("enabled", "启用个人记忆库"), ("automatic", "允许自主记忆"), ("history", "索引生活原话")):
            var = self.flags[key] = tk.BooleanVar(value=options[key])
            tk.Checkbutton(row, text=label, variable=var, command=self.save_options,
                           bg="#12161c", fg="#e6e9ee", selectcolor="#171d25").pack(side="left")
        self.status = tk.StringVar()
        tk.Label(page, textvariable=self.status, bg="#12161c", fg="#8b98a9", anchor="w").pack(fill="x", padx=10)
        settings_row = tk.Frame(page, bg="#12161c")
        settings_row.pack(fill="x", padx=10)
        self.endpoint = tk.StringVar(value=options["endpoint"])
        self.model = tk.StringVar(value=options["model"])
        helper.entry(settings_row, self.endpoint).pack(side="left", fill="x", expand=True)
        helper.entry(settings_row, self.model).pack(side="left", fill="x", expand=True, padx=6)
        helper.button(settings_row, "保存连接 / 继续索引", self.save_options).pack(side="left")
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=10, pady=5)
        self.query, self.filter = tk.StringVar(), tk.StringVar(value="全部")
        helper.entry(row, self.query).pack(side="left", fill="x", expand=True)
        ttk.Combobox(row, textvariable=self.filter, values=tuple(FILTERS), width=9, state="readonly").pack(side="left", padx=5)
        helper.button(row, "查记录", self.refresh).pack(side="left")
        helper.button(row, "语义检索", self.search).pack(side="left")
        body = tk.Frame(page, bg="#12161c")
        body.pack(fill="both", expand=True, padx=10)
        self.listbox = tk.Listbox(body, bg="#171d25", fg="#e6e9ee", width=26, exportselection=False)
        self.listbox.pack(side="left", fill="y", padx=(0, 8))
        self.listbox.bind("<<ListboxSelect>>", self.select)
        detail = tk.Frame(body, bg="#12161c")
        detail.pack(side="left", fill="both", expand=True)
        self.fields = {}
        for keys in (("category", "kind", "title"), ("entity", "tags"), ("event_at", "valid_from", "valid_until")):
            line = tk.Frame(detail, bg="#12161c")
            line.pack(fill="x", pady=2)
            labels = dict(title="主题", entity="人物/事项", tags="标签", event_at="发生日期", valid_from="生效日期", valid_until="失效日期")
            for key in keys:
                var = self.fields[key] = tk.StringVar(value="资料" if key == "category" else "事实" if key == "kind" else "")
                if key in ("category", "kind"):
                    ttk.Combobox(line, textvariable=var, values=CATEGORIES if key == "category" else KINDS,
                                 state="readonly", width=8).pack(side="left", padx=(0, 4))
                else:
                    tk.Label(line, text=labels[key], bg="#12161c", fg="#8b98a9").pack(side="left")
                    helper.entry(line, var, width=12).pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.pinned = tk.BooleanVar()
        tk.Checkbutton(detail, text="少量重要背景常驻（最多取两条）", variable=self.pinned,
                       bg="#12161c", fg="#8b98a9", selectcolor="#171d25").pack(anchor="w")
        self.editor = helper.editor(detail, height=5)
        self.editor.pack(fill="both", expand=True, pady=4)
        self.source = tk.StringVar(value="日期使用YYYY-MM-DD；普通事实建议每条120字以内。")
        tk.Label(detail, textvariable=self.source, bg="#12161c", fg="#8b98a9", wraplength=480, justify="left", anchor="w").pack(fill="x")
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=10, pady=5)
        for label, command in (("新建", self.new), ("保存为已确认", self.save), ("确认建议", lambda: self.decide("approve")),
                               ("拒绝", lambda: self.decide("reject")), ("归档", lambda: self.decide("archive")),
                               ("恢复为待确认", lambda: self.decide("restore")), ("版本", self.versions)):
            helper.button(row, label, command).pack(side="left", padx=(0, 3))
        self.rows = []
        self.baseline = self.state()
        self.refresh()

    def state(self):
        return ({k: v.get() for k, v in self.fields.items()}, self.editor.get("1.0", "end-1c"), self.pinned.get())

    def dirty(self):
        return self.store is not None and bool(self.page.winfo_exists() and self.baseline != self.state())

    def allow_switch(self):
        return not self.dirty() or messagebox.askyesno("个人记忆尚未保存", "放弃此条未保存修改？", parent=self.h.o.root)

    def refresh(self):
        self.rows = self.store.list(self.query.get(), FILTERS[self.filter.get()])
        self.display()
        info = self.store.stats()
        self.status.set("%s · 向量 %d/%d 段 · 待确认%d条" % (info["status"], info["indexed"], info["chunks"], info["counts"].get("pending", 0)))

    def display(self):
        self.listbox.delete(0, "end")
        for row in self.rows:
            self.listbox.insert("end", "[%s] %s" % (next((k for k, v in FILTERS.items() if v == row["status"]), row["status"]), row["title"]))

    def select(self, _event=None):
        selected = self.listbox.curselection()
        if not selected or not self.allow_switch():
            return
        self.selected = self.store.get(self.rows[selected[0]]["id"])
        for key, var in self.fields.items():
            var.set(self.selected[key])
        self.editor.configure(state="normal")
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", self.selected["body"])
        if self.selected["source"] == "conversation":
            self.editor.configure(state="disabled")
        self.pinned.set(bool(self.selected["pinned"]))
        self.source.set("%s · %s · 会话%s\n原话：%s" % (SOURCE_LABELS.get(self.selected["source"], self.selected["source"]), self.selected["updated_at"], self.selected["session_id"], self.selected["quote"][:240]))
        self.baseline = self.state()

    def new(self):
        if not self.allow_switch():
            return
        self.selected = None
        for key, var in self.fields.items():
            var.set("资料" if key == "category" else "事实" if key == "kind" else "")
        self.editor.configure(state="normal")
        self.editor.delete("1.0", "end")
        self.pinned.set(False)
        self.source.set("手动填写；建议一条只记一个主题。日期可留空。")
        self.baseline = self.state()

    def values(self):
        return dict({k: v.get() for k, v in self.fields.items()}, body=self.editor.get("1.0", "end-1c"), pinned=self.pinned.get())

    def save(self):
        def action():
            values = self.values()
            if self.selected:
                if self.selected["status"] == "pending":
                    # 编辑建议仍保留原引用、来源与待确认状态，再按确认进行替代。
                    memory_id = self.store.save(dict(values, id=self.selected["id"], expected_digest=self.selected["digest"], supersedes=self.selected["supersedes"]),
                                                source="manual", status="pending", quote=self.selected["quote"],
                                                session_id=self.selected["session_id"], turn_id=self.selected["turn_id"])
                    self.store.decide(memory_id, "approve")
                else:
                    memory_id = self.store.save(dict(values, id=self.selected["id"], expected_digest=self.selected["digest"]))
            else:
                memory_id = self.store.save(values)
            self.selected = self.store.get(memory_id)
            self.baseline = self.state()
            self.refresh()
        self.h.report(action)

    def decide(self, action):
        if self.selected:
            def run():
                if self.dirty():
                    raise ValueError("请先保存修改，再处理建议")
                replacement = {}
                if action == "approve" and not self.selected["supersedes"]:
                    conflicts = self.store.conflicts(self.selected["id"])
                    if len(conflicts) > 1:
                        raise ValueError("同主题有多条不同记录，请先细分主题或核对归档，再确认建议")
                    if conflicts:
                        old = conflicts[0]
                        if not messagebox.askyesno("确认替代旧记忆", "旧记录：%s\n%s\n\n新记录：%s\n%s\n\n是否确认用新记录替代旧记录？旧版仍可回查。" % (
                                old["title"], old["body"][:500], self.selected["title"], self.selected["body"][:500]), parent=self.h.o.root):
                            return
                        replacement = dict(replacement_id=old["id"], replacement_digest=old["digest"])
                self.store.decide(self.selected["id"], action, expected_digest=self.selected["digest"], **replacement)
                self.selected = self.store.get(self.selected["id"])
                self.refresh()
            self.h.report(run)

    def save_options(self):
        def save():
            self.store.save_options(dict({k: v.get() for k, v in self.flags.items()}, endpoint=self.endpoint.get(), model=self.model.get()))
            self.store.start()
            self.refresh()
        self.h.report(save)

    def search(self):
        query = self.query.get().strip()
        if not query:
            return self.refresh()
        self.token = uuid.uuid4().hex
        token = self.token
        self.status.set("正在本机检索…")
        def run():
            try:
                rows = self.store.search(query, limit=20)
                event = dict(type="personal_memory_search", token=token, rows=rows)
            except Exception as exc:
                event = dict(type="personal_memory_search", token=token, error=redact(str(exc)))
            self.h.engine.events.put(event)
        threading.Thread(target=run, daemon=True, name="personal-memory-search").start()

    def handle(self, event):
        if self.page.winfo_exists() and event.get("token") == self.token:
            self.status.set(event.get("error", "本机检索完成；点击记录查看来源"))
            self.rows = event.get("rows", [])
            self.display()

    def versions(self):
        if not self.selected:
            return
        versions = self.store.versions(self.selected["id"])
        window = tk.Toplevel(self.h.o.root)
        window.title("个人记忆版本 · 原始记录保留")
        window.transient(self.h.o.root)
        window.attributes("-topmost", True)
        editor = self.h.editor(window, height=22, width=85)
        editor.pack(fill="both", expand=True)
        editor.insert("1.0", "\n\n".join(v["at"] + "\n" + json.dumps(json.loads(v["snapshot"]), ensure_ascii=False, indent=2) for v in versions))
        editor.configure(state="disabled")
