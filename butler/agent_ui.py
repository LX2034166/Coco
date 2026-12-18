"""简短对话进度条与设置中的分工、速度、运行记录。"""
from datetime import datetime
import tkinter as tk
from tkinter import ttk

from .agent_dispatch import (MODES, ROUTES, REASONS, STATES, CODES, load_options,
                             save_options, options)
from .performance import DEFAULTS as SPEED_DEFAULTS
from .temporal_memory import SHANGHAI
from .ui_jobs import LatestJob
from agent_policy import LIMITS

BG, PANEL, FG, DIM = "#12161c", "#171d25", "#e6e9ee", "#8b98a9"
SPEED_LABELS = {
    "enabled": "启用回复加速", "adaptive_thinking": "按任务调整思考",
    "stable_prefix": "稳定提示词前缀", "parallel_reads": "并行只读工具",
    "idle_context": "空闲整理上下文", "compact_memory": "紧凑记忆参考",
    "adaptive_review": "减少按需自检误触发",
}
HELP = """智能分工：本地规则识别任务，不额外调用模型。普通交流直接回复，单项操作由Coco处理；多项查证、比较或明确要求分工时，主模型可以按需派发。判断可能不准确，可切换“始终开放”。
始终开放：向主模型开放委派工具，不代表每轮都会启动子代理。仅Coco：关闭委派，原有主代理工具和记忆继续使用。本轮明确要求不分工时优先遵守。
独立只读子任务最多两个并发；有依赖的项等待前置全部完成。子代理不改文件、不运行命令、不操作电脑、不改记忆。个人记忆仅交付当轮明确授权的少量ID，不能读整库；主Coco负责整合和实际操作。
共享预算跨本轮所有单项和批次，重试计入请求数；下一轮重新开始。Token先估算预留，再按有效服务商用量结算；失败或无用量时保守扣预留，不是精确账单或绝对计费上限。主Coco回答与自检不消耗子任务额度，仍遵守既有费用规则。
停止后不安排新项、不接纳迟到结论；在途阻塞读取可能需等待超时，返回前仍占用并发名额。没有自动重放实际操作。失败依赖不继续，部分完成按真实回执说明。
回复加速总开关关闭时，其余加速项暂停。按任务调整思考与稳定前缀只作用于已识别的兼容模型；显式思考配置优先。紧凑记忆缩短注入参考，原文按需回查。减少误触发仅影响按需自检，严格自检仍逐条审查。空闲整理上下文沿用既有后台维护，会产生正常模型费用。
运行记录只保存状态、数量、路由类别和耗时，不保存任务提示、记忆内容或模型结论。Token准入统计和用量账本可能不同：未知失败请求不能当作已确认账单。并发可能减少独立任务等待，也可能增加请求和费用，不保证固定提速比例。"""


def record_text(records, cost):
    lines = ["本月子任务：已记录%d次 · 约¥%.4f · 未计价%d次 · 含估算%d次（以服务商账单为准）" % (
        cost["requests"], cost["cost_cny"], cost["unpriced"], cost["estimated"]),
        "只保存运行元数据；首字等待包含生成、工具和自检，完成耗时包含本轮收尾。"]
    for row in records:
        route, budget, limits = row["route"], row["budget"], row["limits"]
        first = "未输出正文" if row["first_content_ms"] is None else "首字%.2fs" % (row["first_content_ms"] / 1000)
        lines.append("%s · %s · %s · 完成%.2fs · %s\n%s · %s" % (
            datetime.fromtimestamp(row["at"], SHANGHAI).strftime("%m-%d %H:%M"),
            ROUTES.get(route["route"], "Coco 处理"), STATES.get(row["state"], "未完成"),
            row["elapsed_ms"] / 1000, first, MODES.get(route["mode"], "智能分工"), REASONS.get(route["reason"], "")))
        if budget:
            lines.append("任务%d/%d · 请求%d/%d · Token结算%d/%d · 在途预留%d%s" % (
                budget.get("tasks", 0), limits.get("tasks", 0), budget.get("requests", 0), limits.get("requests", 0),
                budget.get("tokens", 0), limits.get("tokens", 0), budget.get("reserved_tokens", 0),
                " · 含估算" if budget.get("estimated") else ""))
        for index, batch in enumerate(row["batches"], 1):
            for item in batch:
                dep = " · 等待前置" + ",".join(map(str, item["depends_on"])) if item["depends_on"] else ""
                lines.append("  批%d / 项%d · %s · %.2fs%s%s" % (
                    index, item["number"], STATES.get(item["status"], "未完成"), item["elapsed_ms"] / 1000,
                    dep, " · " + CODES.get(item["error_code"], "未完成") if item["error_code"] else ""))
        if row.get("omitted_batches"):
            lines.append("另有%d批较早进度未在元数据中保留；实际回执在原会话。" % row["omitted_batches"])
        lines.append("")
    return "\n".join(lines)


class DispatchPanel:
    def __init__(self, helper):
        self.h, self.turn_id, self.batches = helper, "", {}
        self.frame = tk.Frame(helper.o.root, bg=BG)
        self.text = tk.StringVar()
        tk.Label(self.frame, textvariable=self.text, bg=BG, fg=DIM, anchor="w").pack(side="left", fill="x", expand=True)
        helper.button(self.frame, "查看分工", self.open_settings).pack(side="right")

    def open_settings(self):
        self.h.open_settings()
        self.h.inner.select(self.h.pages["分工与速度"])
        self.h.agent_ui.refresh()

    def clear(self):
        self.turn_id, self.batches = "", {}
        self.frame.pack_forget()

    def show(self, text):
        self.text.set(text)
        self.frame.pack(fill="x", padx=26, pady=(0, 4), before=self.h.o.text.master)

    def handle(self, event):
        kind = event.get("type")
        if kind in ("agent_route", "agent_progress", "agent_finished"):
            session_id = str((self.h.engine.session or {}).get("id", ""))
            current = getattr(self.h.engine, "_visual_task_id", event.get("turn_id"))
            if event.get("session_id") != session_id or event.get("turn_id") != current:
                return
        if kind == "agent_route":
            self.clear()
            self.turn_id = event["turn_id"]
            if event.get("route") == "research":
                self.show("Coco · 可按需分工查证 · " + REASONS.get(event.get("reason"), ""))
        elif kind in ("agent_progress", "agent_finished") and event.get("turn_id") == self.turn_id:
            if kind == "agent_progress":
                self.batches[event["batch_id"]] = event["tasks"]
                if len(self.batches) > 12:
                    del self.batches[next(iter(self.batches))]
                rows = [r for group in self.batches.values() for r in group]
                done = sum(r["status"] == "completed" for r in rows)
                active = sum(r["status"] == "running" for r in rows)
                waiting = sum(r["status"] in ("waiting", "queued") for r in rows)
                self.show("分工 %d/%d 完成 · %d执行中 · %d等待 · 请求%d/%d" % (
                    done, len(rows), active, waiting, event["budget"]["requests"], event["limits"]["requests"]))
            elif self.batches:
                self.show("本轮分工已收尾 · " + STATES.get(event["state"], "未完成") + " · 可查看各项结果")
            else:
                self.frame.pack_forget()


class AgentUI:
    def __init__(self, helper, parent):
        self.h, self.page, self.engine = helper, parent, helper.engine
        self.read_job = LatestJob(helper.o.events, "agent-settings-read")
        self.write_job = LatestJob(helper.o.events, "agent-settings-save")
        self.mode = tk.StringVar(value="auto")
        self.fields = {k: tk.StringVar(value=str(v[0])) for k, v in LIMITS.items()}
        self.speed = {k: tk.BooleanVar(value=v) for k, v in SPEED_DEFAULTS.items()}
        self.status = tk.StringVar(value="正在读取设置；保存后下一轮生效，当前任务沿用本轮预算。")
        self.revision = 0
        from .vertical_tabs import VerticalTabs
        tabs = VerticalTabs(parent, bg=BG, width=9)
        tabs.pack(fill="both", expand=True, padx=12, pady=8)
        settings, records, guide = [tk.Frame(tabs, bg=BG) for _ in range(3)]
        for title, frame in (("设置", settings), ("最近运行", records), ("使用说明", guide)):
            tabs.add(frame, text=title)
        actions = tk.Frame(settings, bg=BG)
        self.actions = actions
        actions.pack(side="bottom", fill="x", pady=6)
        self.canvas = tk.Canvas(settings, bg=BG, highlightthickness=0)
        scroll = ttk.Scrollbar(settings, orient="vertical", command=self.canvas.yview)
        scroll.pack(side="right", fill="y")
        self.canvas.configure(yscrollcommand=scroll.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        form = tk.Frame(self.canvas, bg=BG)
        window = self.canvas.create_window(0, 0, window=form, anchor="nw")
        form.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda event: self.canvas.itemconfigure(window, width=event.width))
        helper.label(form, "让 Coco 按任务分工，统一回复；简单交流直接处理。").pack(fill="x", pady=(10, 6))
        row = tk.Frame(form, bg=BG)
        row.pack(fill="x")
        for mode, title in MODES.items():
            tk.Radiobutton(row, text=title, variable=self.mode, value=mode, indicatoron=False,
                bg=PANEL, fg=FG, selectcolor="#294a67", activebackground="#294a67", activeforeground=FG,
                padx=18, pady=7, relief="flat", cursor="hand2").pack(side="left", padx=(0, 8))
        helper.label(form, "整轮子任务预算 · 多次派发和自动重试共用；主 Coco 回复与自检另按原规则执行。").pack(fill="x", pady=(14, 5))
        grid = tk.Frame(form, bg=BG)
        grid.pack(fill="x")
        for i, (key, (_, maximum, label)) in enumerate(LIMITS.items()):
            row, col = divmod(i, 2)
            helper.label(grid, label).grid(row=row, column=col * 2, sticky="w", pady=5)
            tk.Spinbox(grid, from_=1, to=maximum, textvariable=self.fields[key], width=10,
                bg=PANEL, fg=FG, insertbackground=FG, buttonbackground=PANEL, relief="flat").grid(
                    row=row, column=col * 2 + 1, sticky="w", padx=(12, 28))
        helper.label(form, "回复加速 · 沿用现有策略，不额外增加路由模型请求。").pack(fill="x", pady=(14, 5))
        grid = tk.Frame(form, bg=BG)
        grid.pack(fill="x")
        for i, (key, title) in enumerate(SPEED_LABELS.items()):
            tk.Checkbutton(grid, text=title, variable=self.speed[key], bg=BG, fg=FG,
                selectcolor=PANEL, activebackground=BG, activeforeground=FG).grid(row=i // 3, column=i % 3, sticky="w", padx=(0, 12), pady=3)
        helper.label(form, "空闲整理会产生正常模型费用；严格自检不受“减少误触发”影响。Token为准入估算，不是精确账单。").pack(fill="x", pady=7)
        row = actions
        helper.button(row, "保存，下一轮生效", self.save).pack(side="left")
        helper.button(row, "恢复推荐值", self.recommended).pack(side="left", padx=8)
        helper.button(row, "重新读取", self.reload).pack(side="left")
        tk.Label(parent, textvariable=self.status, bg=BG, fg=DIM, anchor="w", justify="left", wraplength=740).pack(fill="x", padx=12, pady=(0, 8))
        helper.button(records, "刷新运行记录", self.refresh).pack(anchor="w", pady=6)
        self.records = helper.editor(records)
        self.records.pack(fill="both", expand=True)
        self.records.configure(state="disabled")
        text = helper.editor(guide)
        text.pack(fill="both", expand=True)
        text.insert("1.0", HELP)
        text.configure(state="disabled")
        self.baseline = self.state()
        self.refresh(load=True)

    def state(self):
        return (self.mode.get(), tuple(v.get() for v in self.fields.values()), tuple(v.get() for v in self.speed.values()))

    def dirty(self):
        return self.state() != self.baseline

    def writing(self):
        return self.write_job.busy

    def _done(self, callback):
        def finish(result, error):
            if not self.page.winfo_exists():
                return
            if error is not None:
                self.status.set("操作未完成；原有设置保留，请重试。")
            else:
                callback(result)
        return finish

    def apply(self, dispatch, speed):
        self.mode.set(dispatch["mode"])
        for key, var in self.fields.items():
            var.set(str(dispatch[key]))
        for key, var in self.speed.items():
            var.set(speed[key])

    def recommended(self):
        self.revision += 1
        self.apply(options(), SPEED_DEFAULTS)
        self.status.set("已填入推荐值，点击保存后下一轮生效。")

    def reload(self):
        if self.dirty() or self.writing():
            self.status.set("请先保存修改；重新读取不会覆盖当前未保存内容。")
            return
        self.refresh(load=True)

    def refresh(self, load=False):
        previous = self.state()
        revision = self.revision
        def read():
            return load_options(self.engine.preferences.path), self.engine.dispatch_store.recent(), self.engine.dispatch_store.cost_summary()
        def loaded(result):
            settings, records, cost = result
            if load and self.state() == previous and not self.writing() and revision == self.revision:
                self.apply(*settings)
                self.baseline = self.state()
                self.status.set("已读取；保存后下一轮生效，当前任务沿用本轮预算。")
            self.records.configure(state="normal")
            self.records.delete("1.0", "end")
            self.records.insert("1.0", record_text(records, cost))
            self.records.configure(state="disabled")
        self.read_job.submit(read, self._done(loaded))

    def save(self):
        try:
            values = {k: int(v.get()) for k, v in self.fields.items()}
            dispatch = options(dict(values, mode=self.mode.get()), strict=True)
        except (ValueError, tk.TclError):
            self.status.set("预算须填写范围内的整数；最大值依次为2、12、24、200000、600、16000。未保存。")
            return
        speed = {k: v.get() for k, v in self.speed.items()}
        saved = self.state()
        self.revision += 1
        def done(_):
            self.baseline = saved
            self.status.set("已保存，下一轮生效。" if self.state() == saved else "上一份设置已保存；当前还有未保存修改。")
        self.write_job.submit(lambda: save_options(self.engine.preferences.path, dispatch, speed), self._done(done))

    def close(self):
        self.read_job.close()
        self.write_job.close()
