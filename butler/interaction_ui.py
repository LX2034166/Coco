"""轻量交流设置与反馈入口，不占用原能力管理的分页。"""
import tkinter as tk
from tkinter import ttk, messagebox

from .interaction import CHOICES, FEEDBACK, options, save_options
from .logsetup import redact


class InteractionUI:
    def __init__(self, overlay):
        self.o = overlay
        self.window = None
        self.variables = {}

    def open(self):
        if self.window is not None and self.window.winfo_exists():
            self._present()
            return
        from .overlay import BG, PANEL, FG, DIM, ACCENT
        win = self.window = tk.Toplevel(self.o.root)
        win.title("Coco · 相处与交流")
        win.geometry("610x620")
        win.minsize(520, 540)
        win.configure(bg=BG)
        data = self.o.interaction_options()
        tk.Label(win, text="按你的习惯相处", bg=BG, fg=FG, font=(self.o.family, 17)).pack(anchor="w", padx=22, pady=(18, 5))
        tk.Label(win, text="这些偏好两端共用；当前一句话的要求仍优先。保存后下一轮生效。",
                 bg=BG, fg=DIM, wraplength=550, justify="left").pack(anchor="w", padx=22)
        grid = tk.Frame(win, bg=BG)
        grid.pack(fill="x", padx=22, pady=12)
        self.variables = {}
        names = {"length": "回复长度", "closeness": "亲切程度", "humor": "玩笑程度", "initiative": "主动程度"}
        for row, (key, choices) in enumerate(CHOICES.items()):
            tk.Label(grid, text=names[key], bg=BG, fg=FG).grid(row=row, column=0, sticky="w", pady=5)
            var = self.variables[key] = tk.StringVar(value=data[key])
            ttk.Combobox(grid, textvariable=var, values=choices, state="readonly", width=24).grid(row=row, column=1, padx=18, sticky="w")
        for key, label in (("voice_review", "语音识别后先校对，再发送"),
                           ("compact", "使用可调整大小的聊天窗口"),
                           ("continuity", "允许使用最近两天的跨会话交流节选"),
                           ("daily_memory", "空闲时整理每日记忆（会产生模型费用）")):
            var = self.variables[key] = tk.BooleanVar(value=data[key])
            tk.Checkbutton(win, text=label, variable=var, bg=BG, fg=FG, selectcolor=PANEL).pack(anchor="w", padx=22, pady=2)
        row = tk.Frame(win, bg=BG)
        row.pack(fill="x", padx=22, pady=6)
        tk.Label(row, text="语速微调", bg=BG, fg=FG).pack(side="left")
        var = self.variables["voice_rate"] = tk.IntVar(value=data["voice_rate"])
        tk.Spinbox(row, from_=-3, to=3, textvariable=var, width=6).pack(side="left", padx=18)
        tk.Button(row, text="保存偏好", command=self.save, bg=PANEL, fg=ACCENT).pack(side="right")
        tk.Label(win, text="刚才的回应哪里不合适？", bg=BG, fg=FG).pack(anchor="w", padx=22, pady=(12, 5))
        self.category = tk.StringVar(value=FEEDBACK[0])
        ttk.Combobox(win, textvariable=self.category, values=FEEDBACK, state="readonly").pack(fill="x", padx=22)
        self.note = tk.Entry(win, bg=PANEL, fg=FG, insertbackground=FG)
        self.note.pack(fill="x", padx=22, pady=6)
        row = tk.Frame(win, bg=BG)
        row.pack(fill="x", padx=22)
        tk.Button(row, text="记录反馈", command=self.feedback, bg=PANEL, fg=ACCENT).pack(side="left")
        tk.Button(row, text="撤回最近反馈", command=self.undo, bg=PANEL, fg=DIM).pack(side="left", padx=10)
        self.status = tk.StringVar(value="可补充具体说明；不包含凭据或敏感信息。反馈7天内供后续回复参考。")
        tk.Label(win, textvariable=self.status, bg=BG, fg=DIM, wraplength=550, justify="left").pack(fill="x", padx=22, pady=12)
        self._present()

    def _present(self):
        """作为置顶主面板的从属窗口显示，首次打开与再次打开使用同一流程。"""
        self.window.transient(self.o.root)
        self.window.attributes("-topmost", True)
        self.window.deiconify()
        self.window.lift(self.o.root)
        self.window.focus_force()

    def save(self):
        try:
            prefs = save_options(self.o.interaction_settings_path(), {k: v.get() for k, v in self.variables.items()})
            self.o._compact = prefs["compact"]
            self.o._fit_screen()
            self.status.set("偏好已保存，两端共用。语速是相对现有音色配置的调整。")
            self._present()
        except Exception as exc:
            messagebox.showerror("未保存", redact(str(exc)), parent=self.window)

    def feedback(self):
        try:
            self.o.engine.interaction.feedback(str((self.o.engine.session or {}).get("id", "")), self.category.get(), self.note.get())
            self.note.delete(0, "end")
            self.status.set("已记录，可撤回；后续回复会参考，不会新增模型请求。")
        except Exception as exc:
            messagebox.showerror("反馈未记录", redact(str(exc)), parent=self.window)

    def undo(self):
        items = self.o.engine.interaction.feedback_items()
        if items:
            self.o.engine.interaction.dismiss_feedback(items[0]["id"])
        self.status.set("最近反馈已撤回。")
