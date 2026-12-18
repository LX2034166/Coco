"""设置中的月历、按日事项及当天说明；数据库操作放到后台。"""
import calendar
from datetime import date, datetime
import tkinter as tk
from tkinter import ttk

from .calendar_store import HELP, options, save_options
from .temporal_memory import SHANGHAI
from .ui_jobs import LatestJob

BG, PANEL, FG, DIM, ACCENT = "#12161c", "#171d25", "#e6e9ee", "#8b98a9", "#68b7f5"
STATUSES = {"planned": "计划中", "cancelled": "已取消", "completed": "已明确完成"}


class CalendarUI:
    def __init__(self, helper, parent):
        self.h, self.o, self.store, self.page = helper, helper.o, helper.engine.calendar, parent
        self.read_job = LatestJob(self.o.events, "calendar-read")
        self.write_job = LatestJob(self.o.events, "calendar-write")
        self.month_job = LatestJob(self.o.events, "calendar-month")
        self.day = datetime.now(SHANGHAI).date()
        self.month = self.day.replace(day=1)
        self.items, self.selected, self.version, self.note_version = [], "", "", "0"
        self.status = tk.StringVar(value="明确交代可直接保存；推测先确认。事项只是计划，不代表已经到场。")
        top = tk.Frame(parent, bg=BG)
        top.pack(fill="x", padx=10, pady=8)
        cfg = options(self.store.settings_path)
        self.options_baseline = dict(cfg)
        self.enabled, self.include = tk.BooleanVar(value=cfg["enabled"]), tk.BooleanVar(value=cfg["include_today"])
        for title, var in (("启用日历", self.enabled), ("回复时读取今日安排", self.include)):
            tk.Checkbutton(top, text=title, variable=var, command=self.save_options, bg=BG, fg=FG, selectcolor=PANEL).pack(side="left")
        helper.button(top, "今天", self.today).pack(side="right")
        helper.button(top, "刷新", self.refresh).pack(side="right", padx=5)
        tk.Label(parent, textvariable=self.status, bg=BG, fg=DIM, wraplength=850, justify="left").pack(fill="x", padx=10)
        body = tk.Frame(parent, bg=BG)
        body.pack(fill="both", expand=True, padx=10, pady=8)
        left = tk.Frame(body, bg=BG)
        left.pack(side="left", fill="y", padx=(0, 12))
        navigation = tk.Frame(left, bg=BG)
        navigation.pack(fill="x")
        helper.button(navigation, "‹", lambda: self.move_month(-1)).pack(side="left")
        self.month_label = tk.Label(navigation, bg=BG, fg=FG, width=15)
        self.month_label.pack(side="left")
        helper.button(navigation, "›", lambda: self.move_month(1)).pack(side="left")
        self.grid = tk.Frame(left, bg=BG)
        self.grid.pack(pady=6)
        self.date_var = tk.StringVar(value=self.day.isoformat())
        helper.entry(left, self.date_var, width=20).pack(fill="x", pady=4)
        helper.button(left, "转到日期", self.go_date).pack(fill="x")
        helper.button(left, "日历使用说明", self.show_help).pack(fill="x", pady=5)
        helper.label(left, "带 · 的日期有事项或说明\n周期事项可在某一天单独修改\n不填时间可选上午/下午/待定\n结束早于开始表示跨夜").pack(fill="x", pady=12)
        right = tk.Frame(body, bg=BG)
        right.pack(side="left", fill="both", expand=True)
        list_wrap = tk.Frame(right, bg=BG)
        list_wrap.pack(fill="both", expand=True)
        self.list = ttk.Treeview(list_wrap, columns=("clock", "title", "state"), show="headings", height=5, selectmode="browse")
        for key, title, width in (("clock", "时间", 100), ("title", "事项", 230), ("state", "状态", 90)):
            self.list.heading(key, text=title)
            self.list.column(key, width=width, minwidth=65)
        self.list.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(list_wrap, orient="vertical", command=self.list.yview)
        scroll.pack(side="right", fill="y")
        self.list.configure(yscrollcommand=scroll.set)
        self.list.bind("<<TreeviewSelect>>", self.select)
        form = tk.Frame(right, bg=BG)
        form.pack(fill="x", pady=5)
        self.fields = {}
        for index, (key, title) in enumerate((("title", "标题"), ("date", "日期"), ("start", "开始"), ("end", "结束"))):
            tk.Label(form, text=title, bg=BG, fg=DIM).grid(row=index//2, column=(index%2)*2, sticky="w", pady=3)
            var = self.fields[key] = tk.StringVar()
            helper.entry(form, var, width=22).grid(row=index//2, column=(index%2)*2+1, sticky="ew", padx=6)
        self.period, self.item_status = tk.StringVar(value="待定"), tk.StringVar(value="计划中")
        ttk.Combobox(form, textvariable=self.period, state="readonly", values=("", "全天", "上午", "中午", "下午", "晚上", "待定"), width=12).grid(row=2, column=1, sticky="w", pady=3)
        ttk.Combobox(form, textvariable=self.item_status, state="readonly", values=tuple(STATUSES.values()), width=14).grid(row=2, column=3, sticky="w")
        for col in (1, 3):
            form.columnconfigure(col, weight=1)
        helper.label(right, "事项备注（长备注按需查询，不全部带入聊天）").pack(anchor="w")
        self.note = helper.editor(right, height=2)
        self.note.pack(fill="x")
        actions = tk.Frame(right, bg=BG)
        actions.pack(fill="x", pady=5)
        for title, action in (("新建 / 放弃编辑", self.clear), ("保存事项", self.save), ("取消所选", lambda: self.change("cancel")),
                              ("标为完成", lambda: self.change("complete"))):
            helper.button(actions, title, action).pack(side="left", padx=(0, 5))
        helper.label(right, "当天补充说明（建议简短；详细说明可在聊天中按需读取）").pack(anchor="w")
        self.day_note = helper.editor(right, height=2)
        self.day_note.pack(fill="x")
        note_actions = tk.Frame(right, bg=BG)
        note_actions.pack(fill="x", pady=4)
        helper.button(note_actions, "保存当天说明", self.save_day_note).pack(side="right")
        helper.button(note_actions, "放弃说明编辑", self.reset_day_note).pack(side="right", padx=5)
        self.note_baseline = ""
        self.clear()
        self.refresh()
        parent.bind("<Destroy>", lambda event: self.close() if event.widget == parent else None, add="+")

    def state(self):
        return tuple(v.get() for v in self.fields.values()) + (self.period.get(), self.item_status.get(), self.note.get("1.0", "end-1c"))

    def show_help(self):
        win = tk.Toplevel(self.o.root)
        win.title("日历使用说明")
        win.geometry("650x510")
        win.configure(bg=BG)
        text = self.h.editor(win)
        text.pack(fill="both", expand=True, padx=12, pady=12)
        text.insert("1.0", HELP)
        text.configure(state="disabled")

    def dirty(self):
        return self.state() != self.baseline or self.day_note.get("1.0", "end-1c") != self.note_baseline

    def writing(self):
        return self.write_job.busy

    def clear(self):
        if self.writing():
            self.status.set("正在保存，请稍后再编辑。")
            return
        self.selected, self.version = "", ""
        for key, var in self.fields.items():
            var.set(self.day.isoformat() if key == "date" else "")
        self.period.set("待定")
        self.item_status.set("计划中")
        self.note.delete("1.0", "end")
        self.baseline = self.state()

    def _done(self, callback):
        def finish(result, error):
            if not self.page.winfo_exists():
                return
            if error is not None:
                from .logsetup import redact
                self.status.set("未保存或读取未完成："+redact(str(error)))
            else:
                callback(result)
        return finish

    def save_options(self):
        if self.writing():
            self.enabled.set(self.options_baseline["enabled"])
            self.include.set(self.options_baseline["include_today"])
            self.status.set("正在保存，请稍后切换开关。")
            return
        values = dict(enabled=self.enabled.get(), include_today=self.include.get())
        def done(result, error):
            if not self.page.winfo_exists():
                return
            if error is None:
                self.options_baseline = values
                self.status.set("日历设置已保存；后续模型请求读取最新设置。")
            else:
                self.enabled.set(self.options_baseline["enabled"])
                self.include.set(self.options_baseline["include_today"])
                self.status.set("设置未保存，已恢复原开关。")
        self.write_job.submit(lambda: save_options(self.store.settings_path, **values),
                              done)

    def _switch(self, day):
        if self.writing() or self.dirty():
            self.status.set("请先保存事项与当天说明，或放弃未保存编辑，再切换日期。")
            return False
        self.day, self.month = day, day.replace(day=1)
        self.date_var.set(day.isoformat())
        self.clear()
        self.refresh()
        return True

    def today(self):
        self._switch(datetime.now(SHANGHAI).date())

    def go_date(self):
        try:
            self._switch(date.fromisoformat(self.date_var.get()))
        except ValueError:
            self.status.set("日期请填YYYY-MM-DD。")

    def move_month(self, offset):
        number = self.month.year*12+self.month.month-1+offset
        if not 1 <= number//12 <= 9999:
            self.status.set("年份超出范围，请使用1～9999年。")
            return
        self._switch(date(number//12, number%12+1, 1))

    def refresh(self):
        if self.writing() or self.dirty():
            self.status.set("请先保存修改，再刷新。")
            return
        day, month = self.day.isoformat(), self.month
        self.read_job.submit(lambda: self.store.day(day), self._done(self._loaded))
        def load_month():
            counts = {}
            for n in range(1, calendar.monthrange(month.year, month.month)[1]+1):
                if self.month_job.closed:
                    break
                day_data = self.store.day(date(month.year, month.month, n).isoformat())
                counts[n] = len(day_data["items"])+bool(day_data["note"])
            return counts
        self.month_job.submit(load_month, self._done(lambda counts: self._month_loaded(month, counts)))

    def _month_loaded(self, month, counts):
        if self.month != month:
            return
        self.month_label.configure(text=month.strftime("%Y 年 %m 月"))
        for child in self.grid.winfo_children():
            child.destroy()
        for col, label in enumerate("一二三四五六日"):
            tk.Label(self.grid, text=label, bg=BG, fg=DIM).grid(row=0, column=col)
        for row, week in enumerate(calendar.monthcalendar(month.year, month.month), 1):
            for col, number in enumerate(week):
                if number:
                    target = date(month.year, month.month, number)
                    tk.Button(self.grid, text=str(number)+(" ·" if counts.get(number) else ""), width=3, relief="flat",
                              bg="#294a67" if target == self.day else PANEL, fg=FG,
                              command=lambda d=target: self._switch(d)).grid(row=row, column=col, padx=1, pady=1)

    def _loaded(self, result):
        if result["date"] != self.day.isoformat() or self.dirty():
            return
        self.items = result["items"]
        for item in self.list.get_children():
            self.list.delete(item)
        for index, item in enumerate(self.items):
            clock = item["start"]+("–"+item["end"] if item["end"] else "") if item["start"] else item["period"] or "待定"
            self.list.insert("", "end", iid=str(index), values=(clock, item["title"], STATUSES[item["status"]]))
        self.note_version, self.note_baseline = result["note_version"], result["note"]
        self.day_note.delete("1.0", "end")
        self.day_note.insert("1.0", self.note_baseline)
        self.clear()

    def select(self, _event=None):
        picked = self.list.selection()
        if not picked:
            return
        if self.writing() or self.state() != self.baseline:
            self.status.set("请先保存事项，或点击新建放弃编辑，再选择其他事项。")
            return
        item = self.items[int(picked[0])]
        self.selected, self.version = item["id"], item["version"]
        for key, var in self.fields.items():
            var.set(item[key])
        self.period.set(item["period"])
        self.item_status.set(STATUSES[item["status"]])
        self.note.delete("1.0", "end")
        self.note.insert("1.0", item["note"])
        self.baseline = self.state()

    def _write(self, action, values, key, version):
        if self.writing():
            self.status.set("正在保存，请勿重复提交。")
            return
        submitted_form, submitted_note = self.state(), self.day_note.get("1.0", "end-1c")
        def done(result):
            self.status.set("已保存，Coco后续请求会读取更新后的安排。")
            if action == "note":
                self.note_baseline, self.note_version = submitted_note, result["note_version"]
            else:
                self.baseline = submitted_form
                self.selected, self.version = result["id"], result["version"]
            if self.state() != submitted_form or self.day_note.get("1.0", "end-1c") != submitted_note:
                self.status.set("上一版已保存；保留了你随后输入的未保存修改。")
                return
            self.clear()
            self.refresh()
        self.write_job.submit(lambda: self.store.write(action, values, key=key, version=version), self._done(done))

    def save(self):
        if self.day_note.get("1.0", "end-1c") != self.note_baseline:
            self.status.set("请先保存当天说明，再保存事项。")
            return
        values = {k: v.get() for k, v in self.fields.items()}
        values.update(period=self.period.get(), status=next(k for k,v in STATUSES.items() if v == self.item_status.get()), note=self.note.get("1.0", "end-1c"))
        self._write("save", values, self.selected, self.version)

    def change(self, action):
        if not self.selected or self.dirty():
            self.status.set("先选择事项；请先保存或放弃当前编辑。")
            return
        self._write(action, {}, self.selected, self.version)

    def save_day_note(self):
        if self.state() != self.baseline:
            self.status.set("请先保存事项，再保存当天说明。")
            return
        self._write("note", dict(date=self.day.isoformat(), note=self.day_note.get("1.0", "end-1c")), "", self.note_version)

    def reset_day_note(self):
        if self.writing():
            self.status.set("正在保存，请稍后再放弃编辑。")
            return
        self.day_note.delete("1.0", "end")
        self.day_note.insert("1.0", self.note_baseline)

    def close(self):
        for job in (self.read_job, self.write_job, self.month_job):
            job.close()
