"""设置中的自检模式切换、周期日程和不含草稿的状态记录。"""
import json
import tkinter as tk
from tkinter import ttk
from datetime import datetime

from .reply_review import HELP, MODES, options, save_options
from .ui_jobs import LatestJob
from .temporal_memory import SHANGHAI

BG, FG, PANEL = "#12161c", "#e6e9ee", "#171d25"


class ReviewUI:
    def __init__(self, helper, parent):
        self.h, self.engine, self.page = helper, helper.engine, parent
        self.read_job = LatestJob(helper.o.events, "review-settings-read")
        self.mode_job = LatestJob(helper.o.events, "review-mode-save")
        self.write_job = LatestJob(helper.o.events, "schedule-save")
        self.mode = tk.StringVar(value=options(self.engine.preferences.path)["mode"])
        self.status = tk.StringVar(value="模式对下一轮生效；已有课表仅表示计划，不代表实际到场。")
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", padx=12, pady=10)
        helper.label(row, "回复发出前自检：").pack(side="left")
        for mode, title in MODES.items():
            tk.Radiobutton(row, text=title, variable=self.mode, value=mode, indicatoron=False,
                           command=self.save_mode, bg=PANEL, fg=FG, selectcolor="#294a67",
                           activebackground="#294a67", activeforeground=FG, padx=16, pady=7,
                           relief="flat", cursor="hand2").pack(side="left", padx=4)
        helper.button(row, "刷新记录", self.refresh).pack(side="right")
        helper.button(row, "重试最近核对", self.retry_review).pack(side="right", padx=6)
        tk.Label(parent, textvariable=self.status, bg=BG, fg="#8b98a9", wraplength=740, justify="left", anchor="w").pack(fill="x", padx=12)
        from .vertical_tabs import VerticalTabs
        tabs = VerticalTabs(parent, bg=BG, width=11)
        tabs.pack(fill="both", expand=True, padx=12, pady=8)
        schedule, records, guide = [tk.Frame(tabs, bg=BG) for _ in range(3)]
        for name, frame in (("日程与作息", schedule), ("最近自检", records), ("功能说明", guide)):
            tabs.add(frame, text=name)
        helper.label(schedule, "填写你确认的课表或作息。星期1～7以逗号分隔；跨夜结束时间可早于开始时间；日期用YYYY-MM-DD。停课/假期可填例外日期。").pack(fill="x", pady=5)
        body = tk.Frame(schedule, bg=BG)
        body.pack(fill="both", expand=True)
        self.list = tk.Listbox(body, bg=PANEL, fg=FG, width=24, exportselection=False)
        self.list.pack(side="left", fill="both", padx=(0, 10))
        self.list.bind("<<ListboxSelect>>", self.select)
        form = tk.Frame(body, bg=BG)
        form.pack(side="left", fill="both", expand=True)
        self.fields = {}
        labels = (("title", "名称"), ("weekdays", "星期（1～7）"), ("start", "开始时间"), ("end", "结束时间"),
                  ("valid_from", "生效日期"), ("valid_until", "截止日期"), ("skip_dates", "例外日期（逗号分隔）"))
        for index, (key, title) in enumerate(labels):
            helper.label(form, title).grid(row=index, column=0, sticky="w", pady=3)
            var = self.fields[key] = tk.StringVar()
            helper.entry(form, var, width=30).grid(row=index, column=1, sticky="ew", padx=8, pady=3)
        self.interval = tk.StringVar(value="每周")
        helper.label(form, "周期（隔周以生效日期所在周为起始周）").grid(row=7, column=0, sticky="w")
        ttk.Combobox(form, values=("每周", "隔周"), state="readonly", textvariable=self.interval, width=12).grid(row=7, column=1, sticky="w", padx=8)
        form.columnconfigure(1, weight=1)
        buttons = tk.Frame(schedule, bg=BG)
        buttons.pack(fill="x", pady=8)
        for title, action in (("新建", self.clear), ("保存并确认日程", self.save_schedule), ("停用所选", self.archive)):
            helper.button(buttons, title, action).pack(side="left", padx=(0, 8))
        self.records = helper.editor(records)
        self.records.pack(fill="both", expand=True)
        self.records.configure(state="disabled")
        editor = helper.editor(guide)
        editor.pack(fill="both", expand=True)
        editor.insert("1.0", HELP)
        editor.configure(state="disabled")
        self.items, self.selected = [], ""
        self.baseline = self.state()
        self.refresh()

    def state(self):
        return tuple(var.get() for var in self.fields.values()) + (self.interval.get(),)

    def dirty(self):
        return self.state() != self.baseline

    def _done(self, callback):
        def finish(result, error):
            if not self.page.winfo_exists():
                return
            if error is not None:
                self.status.set("操作未完成，原有记录保留；请检查输入后重试。")
            else:
                callback(result)
        return finish

    def save_mode(self):
        mode = self.mode.get()
        self.mode_job.submit(lambda: save_options(self.engine.preferences.path, mode),
                             self._done(lambda _: self.status.set(MODES[mode] + "已保存，下一轮生效。")))

    def refresh(self):
        self.read_job.submit(lambda: (self.engine.temporal.items(), self.engine.review_store.recent(), self.engine.review_store.cost_summary()), self._done(self._loaded))

    def retry_review(self):
        if self.h.o.busy or self.h.o._ask_pending is not None:
            self.status.set("请先等待当前回复或确认结束。")
            return
        if self.engine.retry_last_review():
            self.h.o._set_busy(True)
            self.status.set("正在重新核对最近草稿，不重放工具。")
        else:
            self.status.set("没有本会话可重试的草稿，或当前正在忙；新消息会清除旧草稿。")

    def _loaded(self, result):
        self.items, records, cost = result
        self.list.delete(0, "end")
        for item in self.items:
            self.list.insert("end", ("" if item["valid"] else "停用/需重存 · ") + item["rule"]["title"])
        states = {"local": "本地检查放行", "passed": "审查通过", "revised": "已修订", "failed": "未发布", "cancelled": "已取消"}
        labels = {"time": "时间", "memory": "记忆", "assumption": "无依据猜测", "persona": "人设", "tone": "语气", "relevance": "相关性", "tool_result": "工具结果", "none": "无"}
        lines = ["只记录状态与问题分类，不保存原始草稿。",
                 "本月自检已记账约 ¥%.4f · %d 次 · 未计价 %d 次 · Token估算 %d 次（以实际账单为准）" % (
                     cost["cost_cny"], cost["requests"], cost["unpriced"], cost["estimated"])]
        for row in records:
            lines.append("%s · %s · %s · %d次请求 · %dms · %s" % (
                datetime.fromtimestamp(row["at"], SHANGHAI).strftime("%m-%d %H:%M"), MODES[row["mode"]],
                states.get(row["state"], row["state"]), row["calls"], row["elapsed_ms"], "、".join(labels[c] for c in json.loads(row["issues"])) or "无"))
        self.records.configure(state="normal")
        self.records.delete("1.0", "end")
        self.records.insert("1.0", "\n\n".join(lines))
        self.records.configure(state="disabled")

    def select(self, _event=None):
        if self.write_job.busy:
            self.status.set("日程正在保存，请稍后再切换。")
            return
        picked = self.list.curselection()
        if not picked:
            return
        if self.dirty():
            self.status.set("请先保存当前修改，或点击“新建”清空编辑后再选择。")
            return
        item = self.items[picked[0]]
        self.selected = item["id"]
        for key, var in self.fields.items():
            var.set(item["rule"][key])
        self.interval.set("隔周" if item["rule"]["interval_weeks"] == 2 else "每周")
        self.baseline = self.state()

    def clear(self):
        if self.write_job.busy:
            self.status.set("日程正在保存，请稍后再新建。")
            return
        self.selected = ""
        for var in self.fields.values():
            var.set("")
        self.interval.set("每周")
        self.baseline = self.state()

    def save_schedule(self):
        if self.write_job.busy:
            self.status.set("日程正在保存，请稍候。")
            return
        from .temporal_memory import validate
        try:
            rule = validate(dict({key: var.get() for key, var in self.fields.items()}, interval_weeks=2 if self.interval.get() == "隔周" else 1))
        except ValueError as exc:
            self.status.set(str(exc))
            return
        selected, snapshot = self.selected, self.state()
        def saved(key):
            self.selected = key
            self.baseline = snapshot
            self.status.set("日程已保存到关联记忆；仅代表安排，本轮自述与临时变化优先。")
            self.refresh()
        self.write_job.submit(lambda: self.engine.temporal.save(rule, selected), self._done(saved))

    def archive(self):
        if not self.selected or self.write_job.busy:
            self.status.set("请先选中日程，并等待当前保存结束。")
            return
        key = self.selected
        self.write_job.submit(lambda: self.engine.temporal.archive(key), self._done(lambda _: (self.clear(), self.refresh())))

    def writing(self):
        return self.mode_job.busy or self.write_job.busy
