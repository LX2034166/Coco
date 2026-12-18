"""能力与管理中的成长说明、来源审阅和只读近况。"""
from __future__ import annotations

from datetime import datetime
import json
import tkinter as tk
from tkinter import ttk

from .growth import HELP, KINDS, STATES
from .inner_state import manage, snapshot


def stamp(value):
    return datetime.fromtimestamp(value).astimezone().strftime("%m-%d %H:%M") if value else "—"


class GrowthUI:
    def __init__(self, helper, parent):
        self.h, self.engine = helper, helper.engine
        self.selected = None
        self.baseline = ""
        self.page = parent
        self.options = self.engine.growth.options()
        helper.label(parent, "一点点形成自己的特点，保留每一次相处的依据。近况只读已有数据；后台整理会使用当前聊天模型。").pack(fill="x", padx=10, pady=8)
        row = tk.Frame(parent, bg="#12161c")
        row.pack(fill="x", padx=10)
        self.enabled = tk.BooleanVar(value=self.options["enabled"])
        self.automatic = tk.BooleanVar(value=self.options["automatic"])
        for title, var in (("启用成长", self.enabled), ("允许后台整理（消耗模型额度）", self.automatic)):
            tk.Checkbutton(row, text=title, variable=var, command=lambda: helper.report(self.save),
                           bg="#12161c", fg="#e6e9ee", selectcolor="#171d25").pack(side="left", padx=(0, 10))
        controls = tk.Frame(parent, bg="#12161c")
        controls.pack(fill="x", padx=10, pady=5)
        self.interval = tk.StringVar(value=str(self.options["interval"]))
        self.daily_limit = tk.StringVar(value=str(self.options["daily_limit"]))
        helper.label(controls, "每轮数 / 每日最多次数：").pack(side="left")
        ttk.Spinbox(controls, from_=25, to=100, textvariable=self.interval, width=5).pack(side="left", padx=4)
        ttk.Spinbox(controls, from_=1, to=4, textvariable=self.daily_limit, width=4).pack(side="left", padx=4)
        helper.button(controls, "保存", lambda: helper.report(self.save)).pack(side="left", padx=6)
        helper.button(controls, "安排空闲整理", lambda: helper.report(self.request)).pack(side="left")
        helper.button(controls, "刷新", self.refresh).pack(side="right")
        self.status = tk.StringVar()
        tk.Label(parent, textvariable=self.status, bg="#12161c", fg="#8b98a9", anchor="w", wraplength=700, justify="left").pack(fill="x", padx=10, pady=4)
        from .vertical_tabs import VerticalTabs
        notebook = VerticalTabs(parent, bg="#12161c", width=9)
        notebook.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        current, records, explanation = [tk.Frame(notebook, bg="#12161c") for _ in range(3)]
        for title, frame in (("Coco近况", current), ("成长记录", records), ("功能说明", explanation)):
            notebook.add(frame, text=title)
        self.current = helper.editor(current, height=10)
        self.current.pack(fill="both", expand=True)
        self.current.configure(state="disabled")
        self.filter = tk.StringVar(value="全部")
        combo = ttk.Combobox(records, textvariable=self.filter, values=("全部", *STATES.values()), state="readonly", width=12)
        combo.pack(anchor="w", pady=5)
        combo.bind("<<ComboboxSelected>>", lambda _: self.refresh_records())
        body = tk.Frame(records, bg="#12161c")
        body.pack(fill="both", expand=True)
        self.list = tk.Listbox(body, width=24, bg="#171d25", fg="#e6e9ee", exportselection=False)
        self.list.pack(side="left", fill="y", padx=(0, 10))
        self.list.bind("<<ListboxSelect>>", self.select)
        detail = tk.Frame(body, bg="#12161c")
        detail.pack(side="left", fill="both", expand=True)
        self.source = helper.editor(detail, height=6)
        self.source.pack(fill="both", expand=True)
        self.source.configure(state="disabled")
        helper.label(detail, "特点正文（最多32字，修改后需保存确认）：").pack(fill="x", pady=(6, 0))
        self.editor = helper.editor(detail, height=2)
        self.editor.pack(fill="x", pady=4)
        buttons = tk.Frame(records, bg="#12161c")
        buttons.pack(fill="x", pady=6)
        for title, action in (("确认 / 保存并生效", "approve"), ("拒绝", "reject"), ("停用", "archive"), ("撤回上次人工变更", "undo")):
            helper.button(buttons, title, lambda action=action: helper.report(lambda: self.decide(action))).pack(side="left", padx=(0, 5))
        guide = helper.editor(explanation)
        guide.pack(fill="both", expand=True)
        guide.insert("1.0", HELP)
        guide.configure(state="disabled")
        self.refresh()

    def dirty(self):
        if not self.page.winfo_exists():
            return False
        return (self.editor.get("1.0", "end-1c") != self.baseline or
                (self.enabled.get(), self.automatic.get(), self.interval.get(), self.daily_limit.get()) !=
                (self.options["enabled"], self.options["automatic"], str(self.options["interval"]), str(self.options["daily_limit"])))

    def save(self):
        try:
            values = dict(enabled=self.enabled.get(), automatic=self.automatic.get(),
                          interval=int(self.interval.get()), daily_limit=int(self.daily_limit.get()))
            manage(self.engine, "growth_options", dict(options=values))
        except Exception:
            # 立即保存的复选框失败时恢复真实状态；数字草稿仍留给用户修正。
            self.enabled.set(self.options["enabled"])
            self.automatic.set(self.options["automatic"])
            raise
        self.options = self.engine.growth.options()
        self.refresh_status()

    def request(self):
        result = manage(self.engine, "growth_request", {})
        self.refresh_status()
        self.status.set(result["message"])

    def refresh_status(self):
        data = self.engine.growth.status()
        funnel = data.get("funnel") or {}
        traits = funnel.get("traits") or {}
        runs = funnel.get("runs") or {}
        text = "待整理 %d 轮（含 %d 轮互动指代）/ %d轮 · 今日 %d/%d 次调用 · %s" % (
            data["pending_rounds"], funnel.get("eligible_pending", 0), data["options"]["interval"],
            data["today_calls"], data["options"]["daily_limit"],
            "成长已关闭" if not data["options"]["enabled"] else "自动整理已暂停" if not data["options"]["automatic"] else
            "正在整理" if self.engine.growth_service.running else "已安排空闲整理" if self.engine.growth_service.requested else "等待空闲与足够材料")
        text += "\n漏斗：已生效 %d · 待确认 %d · 累计整理 %d 次（成功 %d / 失败 %d）" % (
            traits.get("active", 0), traits.get("pending", 0),
            funnel.get("runs_total", 0), runs.get("completed", 0), runs.get("failed", 0))
        if data["last_run"]:
            text += "\n上次：" + data["last_run"]["note"]
        if data["collection_full"]:
            text += "\n待整理材料已积压2000轮，暂停新增采集，整理后可继续；现有来源完整保留。"
        self.status.set(text)

    def refresh(self):
        if not self.dirty():
            self.options = self.engine.growth.options()
            self.enabled.set(self.options["enabled"])
            self.automatic.set(self.options["automatic"])
            self.interval.set(str(self.options["interval"]))
            self.daily_limit.set(str(self.options["daily_limit"]))
        self.refresh_status()
        data = snapshot(self.engine)
        lines = ["当前关注：" + data["focus"], "\n模拟心情（%s）：" % ("仅影响表达" if data["emotion"]["enabled"] else "已关闭，当前数值不参与回复")]
        lines += ["%s：%+.1f" % pair for pair in data["emotion"]["values"].items()]
        lines += ["\n近期影响："] + ["%s · %s · %s" % (stamp(r["at"]), r["kind"], r["source"]) for r in data["emotion"]["recent"]]
        states = dict(running="进行中", completed="已完成", failed="未完成", cancelled="已中断", interrupted="意外中断")
        lines += ["\n真实任务："] + ["%s · %s" % (states.get(r["state"], "待核对"), r["title"]) for r in data["tasks"]]
        lines += ["\n仍在延续的待办："] + [r["title"] for r in data["reminders"]]
        lines += ["\n相处记忆：", data["shared_memory"], "\n主动联系记录："] + [r["text"] for r in data["proactive"]]
        lines += ["\n今天真实说过的话（当前会话节选）："] + [r["text"] for r in data["said_today"]]
        lines += ["\n尚未接入："] + data["missing"]
        self.current.configure(state="normal")
        self.current.delete("1.0", "end")
        self.current.insert("1.0", "\n".join(lines))
        self.current.configure(state="disabled")
        if not self.dirty():
            self.refresh_records()

    def refresh_records(self):
        if self.dirty():
            return
        wanted = next((key for key, label in STATES.items() if label == self.filter.get()), "")
        self.items = [r for r in self.engine.growth.items() if not wanted or r["effective_status"] == wanted]
        self.list.delete(0, "end")
        for item in self.items:
            self.list.insert("end", "[%s] %s · %s" % (STATES[item["effective_status"]], KINDS[item["kind"]], item["body"]))
        self.selected, self.baseline = None, ""
        self.editor.delete("1.0", "end")
        self.source.configure(state="normal")
        self.source.delete("1.0", "end")
        self.source.configure(state="disabled")

    def select(self, _event=None):
        choice = self.list.curselection()
        if not choice or self.dirty():
            return
        self.selected = item = self.items[choice[0]]
        self.baseline = item["body"]
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", item["body"])
        lines = ["状态：%s · 独立日期依据：至少%d" % (STATES[item["effective_status"]], item["maturity"]),
                 "复核：" + stamp(item["review_at"]), "\n用户原话依据："]
        lines += ["%s · 会话 %s\n%s" % (r["day"], r["session_id"], r["quote"]) for r in item["evidence"]]
        lines += ["\n变更历史："]
        for version in self.engine.growth.versions(item["id"]):
            before = json.loads(version["snapshot"])
            action = dict(strengthen="补充依据", approve="确认生效", edit="修改特点", archive="停用", reject="拒绝").get(version["action"], "变更")
            lines.append("%s · %s%s · 之前：%s" % (stamp(version["at"]), action, "（已撤回）" if version["reverted"] else "", before["body"]))
        self.source.configure(state="normal")
        self.source.delete("1.0", "end")
        self.source.insert("1.0", "\n".join(lines))
        self.source.configure(state="disabled")

    def decide(self, action):
        if not self.selected:
            return
        text = self.editor.get("1.0", "end-1c")
        payload = dict(id=self.selected["id"], operation=action)
        name = "growth_undo" if action == "undo" else "growth_decide"
        if action == "approve" and text != self.baseline:
            name, payload["body"] = "growth_edit", text
        manage(self.engine, name, payload)
        self.baseline = text
        self.refresh_records()
        self.refresh_status()
