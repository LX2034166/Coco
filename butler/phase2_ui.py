"""第二批桌面入口：明确看屏幕、停止操作、主动联系设置和跟进清单。"""
from __future__ import annotations

from datetime import datetime
import time
import threading
import re
import ctypes
from ctypes import wintypes
import tkinter as tk
from tkinter import ttk, messagebox

from .preferences import read_settings, update_settings
from .proactive import DEFAULTS, SHANGHAI, validate_preferences, quiet
from .logsetup import redact
from . import elevation
from .ui_jobs import LatestJob

PERMISSIONS = {"important": "仅重要操作确认", "task": "每个任务一次", "step": "每一步询问"}


class Phase2UI:
    def __init__(self, overlay):
        self.o = overlay
        self.engine = overlay.engine
        self.helper = overlay.phase1
        self.controller = None
        self.was_visible = False
        self.prepared = False
        self.status = tk.StringVar(value="屏幕：仅按你的明确要求读取")
        bar = tk.Frame(overlay.root, bg="#0a0c0f")
        bar.pack(fill="x", padx=26, pady=(0, 4), before=overlay.text.master)
        self.helper.button(bar, "本次看屏幕", self.look).pack(side="left")
        self.helper.button(bar, "停止电脑操作", self.stop).pack(side="left", padx=10)
        self.helper.button(bar, "查看最近截图", self.preview_capture).pack(side="left", padx=(0, 10))
        tk.Label(bar, textvariable=self.status, bg="#0a0c0f", fg="#7d8794").pack(side="left")
        self.fields = None
        self.baseline = None
        self.pages = []
        self.next_tick = 0
        self.maintenance = LatestJob(overlay.events, "idle-preflight")
        self.maintenance_cancel = threading.Event()
        self.last_capture = None

    def preview_capture(self):
        if not self.last_capture:
            self.status.set("尚无本次截图；先明确发起看屏幕")
            return
        from PIL import Image, ImageTk
        window = tk.Toplevel(self.o.root)
        window.title("Coco · 最近实际截图")
        with Image.open(self.last_capture) as source:
            image = source.copy()
        image.thumbnail((1100, 700))
        photo = ImageTk.PhotoImage(image)
        label = tk.Label(window, image=photo)
        label.image = photo
        label.pack()

    def look(self):
        if self.o.busy or self.o.entry.get().strip() or self.o.workspace.paths:
            messagebox.showinfo("保留当前任务和草稿", "请先处理当前任务、输入或附件，再发起看屏幕。", parent=self.o.root)
            return
        self.o._submit_turn("请看一下我当前屏幕的内容，只分析，不操作鼠标键盘。", "请看一下我当前屏幕的内容，只分析，不操作鼠标键盘。", screen=True)

    def handle_local(self, text):
        clean = text.strip().rstrip("。！!")
        if clean in ("今天让我安静会儿", "今天别主动找我", "今天不要主动联系我"):
            from .interaction import quiet_today
            quiet_today(self.engine.preferences.path)
            self.engine.proactive.stop()
            self.o.entry.delete(0, "end")
            self.o._append("\n  好，今天先不主动打扰你。原有到点提醒照常。\n", "dim")
            return True
        if clean in ("停止电脑操作", "停止操作电脑", "中断电脑操作"):
            self.stop()
            self.o.entry.delete(0, "end")
            return True
        match = re.fullmatch(r"(?:请)?(开启|恢复|暂停|停止|关闭)(?:你的)?主动(?:联系|关心|闲聊|消息)", clean)
        stop = re.fullmatch(r"(?:别再|不要)(?:再)?主动(?:找我|联系我|说话|跟我说话)(?:了)?", clean)
        if match is None and stop is None:
            return False
        enabled = bool(match and match[1] in ("开启", "恢复"))
        try:
            config = validate_preferences(read_settings(self.engine.preferences.path).get("proactive", {}))
            config["enabled"] = enabled
            update_settings({"proactive": config}, self.engine.preferences.path)
            if enabled:
                self.engine.proactive.failures = 0
                self.engine.proactive.balance_paused = False
            else:
                self.engine.proactive.stop()
            self.o.entry.delete(0, "end")
            self.o._append("\n  主动联系已%s，原有到点提醒照常。\n" % ("恢复" if enabled else "暂停"), "dim")
        except Exception as exc:
            self.o._append("\n  主动联系设置未保存：%s\n" % redact(str(exc)), "err")
        return True

    def stop_hint(self):
        from .keyfmt import pretty_combo
        manager = self.o.hotkey_api
        if manager is not None:
            combo = manager.combo_of("emergency_stop")
            if isinstance(combo, str) and manager.alive_of("emergency_stop"):
                return "全局停止：" + pretty_combo(combo)
        return "请使用下方停止按钮（全局键未确认注册）"

    def stop(self):
        self.engine.computer.stop()
        self.engine.abort()
        self.o._cancel_ask("你停止了电脑操作")
        self.engine.proactive.stop()
        self.o.stop_speaking()
        self.o.phase1.pause()
        self.status.set("操作已停止；已执行步骤请核对")

    def build(self, notebook):
        self.pages = []
        for title in ("电脑操作", "主动联系"):
            page = tk.Frame(notebook, bg="#12161c")
            notebook.add(page, text=title)
            self.pages.append(page)
        h = self.helper
        data = read_settings(self.engine.preferences.path)
        self.computer_enabled = tk.BooleanVar(value=data.get("computer_enabled", False))
        self.permission = tk.StringVar(value=PERMISSIONS.get(data.get("computer_permission", "task"), PERMISSIONS["task"]))
        self.windows_permission = tk.StringVar(value=elevation.PERMISSION_REQUESTS.get(data.get("windows_permission_request", "standard"), elevation.PERMISSION_REQUESTS["standard"]))
        page = self.pages[0]
        h.label(page, "仅在你本轮明确要求看屏幕或操作电脑时截图，不后台看屏幕。\n仅重要操作确认：普通步骤连续执行；删除、覆盖、外发、付款、系统变更等具体内容仍需确认。").pack(fill="x", padx=12, pady=12)
        tk.Checkbutton(page, text="允许在明确请求后使用屏幕与电脑操作", variable=self.computer_enabled,
                       bg="#12161c", fg="#e6e9ee", selectcolor="#171d25", command=self.save).pack(anchor="w", padx=12)
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=12, pady=12)
        h.label(row, "普通步骤授权：").pack(side="left")
        ttk.Combobox(row, textvariable=self.permission, values=tuple(PERMISSIONS.values()), state="readonly", width=18).pack(side="left", padx=10)
        h.label(page, "默认全局停止：Ctrl+Alt+F12（可在快捷键页修改；注册失败时状态栏会提示）。\n每个任务最多 10 分钟／60 步（含截图）。用户正在输入或移动时让位。").pack(fill="x", padx=12)
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=12, pady=10)
        h.label(row, "Windows 权限申请：").pack(side="left")
        ttk.Combobox(row, textvariable=self.windows_permission, values=tuple(elevation.PERMISSION_REQUESTS.values()), state="readonly", width=24).pack(side="left", padx=10)
        self.windows_status = tk.StringVar(value="实际权限：" + ("管理员（已获得）；切回普通权限需退出后正常启动。" if elevation.is_admin() else "普通权限（未获得管理员）。"))
        tk.Label(page, textvariable=self.windows_status, bg="#12161c", fg="#e6e9ee", anchor="w").pack(fill="x", padx=12)
        h.label(page, "保存只记住选项；点击应用后才申请 Windows UAC，日常启动不自动提权。\n完全访问作用于整个程序和已启用工具（含远程工具），可修改系统文件，持续到本次退出。\n删除、覆盖、外发等重要操作仍确认；Windows 保护和停止功能继续生效。").pack(fill="x", padx=12, pady=8)
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=12, pady=(0, 8))
        h.button(row, "保存电脑操作设置", self.save).pack(side="left")
        h.button(row, "应用所选权限（本次运行）", self.request_admin).pack(side="left", padx=10)
        page = self.pages[1]
        config = validate_preferences(data.get("proactive", {}))
        h.label(page, "允许适度主动关心和闲聊，跟进受静默与频率限制，准点事项请用原提醒。静默按北京时间。\n只生成通知，不看屏幕、不操作电脑、不自动外发消息；不抢屏、不主动朗读。原有到点提醒仍照常抢屏响铃。").pack(fill="x", padx=12, pady=8)
        self.fields = {key: tk.BooleanVar(value=config[key]) if key in ("enabled", "chat") else tk.StringVar(value=str(config[key])) for key in DEFAULTS}
        for key, text in (("enabled", "启用主动联系"), ("chat", "允许适度关心和闲聊")):
            tk.Checkbutton(page, text=text, variable=self.fields[key], bg="#12161c", fg="#e6e9ee",
                           selectcolor="#171d25", command=self.save).pack(anchor="w", padx=12)
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=12, pady=8)
        for key, text in (("quiet_start", "静默开始"), ("quiet_end", "结束"), ("daily_limit", "每天最多"), ("cooldown_minutes", "间隔分钟")):
            h.label(row, text).pack(side="left")
            h.entry(row, self.fields[key], width=7).pack(side="left", padx=6)
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=12)
        self.follow_title = tk.StringVar()
        self.follow_when = tk.StringVar(value="30分钟后")
        h.label(row, "跟进内容").pack(side="left", padx=(0, 6))
        h.entry(row, self.follow_title).pack(side="left", fill="x", expand=True)
        h.entry(row, self.follow_when, width=14).pack(side="left", padx=6)
        h.button(row, "添加跟进", self.add_followup).pack(side="left")
        self.follow_list = tk.Listbox(page, bg="#171d25", fg="#e6e9ee", exportselection=False, height=5)
        self.follow_list.pack(fill="both", expand=True, padx=12, pady=8)
        row = tk.Frame(page, bg="#12161c")
        row.pack(fill="x", padx=12, pady=(0, 8))
        for text, command in (("保存设置", self.save), ("刷新跟进", self.refresh), ("重新安排", self.reschedule), ("取消所选", self.cancel_followup),
                              ("查看主动通知", self.o.workspace.open_inbox)):
            h.button(row, text, command).pack(side="left", padx=(0, 5))
        self.baseline = self.values()
        self.refresh()

    def values(self):
        return ({k: v.get() for k, v in self.fields.items()}, self.computer_enabled.get(), self.permission.get(), self.windows_permission.get()) if self.fields else None

    def request_admin(self):
        if self.o.busy or self.engine.busy or self.o.plugins.recorder.active or self.o._recording:
            messagebox.showinfo("先完成当前操作", "任务、录音或录屏进行中，请结束后再申请管理员重启。", parent=self.o.root)
            return
        if self.helper.dirty() or self.o.entry.get().strip() or self.o.workspace.paths:
            messagebox.showinfo("保留当前修改", "请先保存设置，并处理输入草稿和附件，再申请管理员重启。", parent=self.o.root)
            return
        try:
            mode = elevation.requested_permission(self.engine.preferences.path)
            admin = elevation.is_admin()
        except Exception as exc:
            messagebox.showerror("无法核对权限", redact(str(exc)), parent=self.o.root)
            return
        if mode == "standard":
            messagebox.showinfo("普通权限", "当前已是普通权限，无需重启。" if not admin else "当前仍为管理员。请退出 Coco，再从普通资源管理器正常启动恢复普通权限；修改选项不会在运行中降权。", parent=self.o.root)
            return
        if admin:
            self.windows_status.set("实际权限：管理员（已获得），无需重复申请。")
            return
        if not messagebox.askyesno("申请完全访问（管理员）", "将为本次 Coco 运行申请 Windows 管理员权限。\n\n获准后可修改系统文件与安全设置，已启用的命令、文件和远程工具也会继承权限，并持续到本次 Coco 退出。删除、覆盖、外发等重要操作仍需确认。\n此操作将重启 Coco，随后需你亲自批准 Windows UAC。保存的选项不会让日常启动自动提权。\n完成系统操作后，请退出并正常启动恢复普通权限。\n\n现在申请？", parent=self.o.root):
            return
        try:
            elevation.request_restart(self.o.root.winfo_id())
            if not self.o.quit():
                messagebox.showinfo("未退出当前程序", "当前 Coco 保持运行；管理员启动器最多等待30秒，届时会取消重启。", parent=self.o.root)
        except Exception as exc:
            messagebox.showerror("未完成管理员重启", redact(str(exc)), parent=self.o.root)

    def dirty(self):
        return bool(self.pages and self.pages[0].winfo_exists() and self.values() != self.baseline)

    def save(self):
        def apply():
            if self.fields is None:
                return
            config = validate_preferences({k: v.get() for k, v in self.fields.items()})
            if self.permission.get() not in PERMISSIONS.values():
                raise ValueError("请选择普通步骤的授权方式")
            if self.windows_permission.get() not in elevation.PERMISSION_REQUESTS.values():
                raise ValueError("请选择 Windows 权限申请档位")
            update_settings({"proactive": config, "computer_enabled": self.computer_enabled.get(),
                             "computer_permission": next(key for key, value in PERMISSIONS.items() if value == self.permission.get()),
                             "windows_permission_request": next(key for key, value in elevation.PERMISSION_REQUESTS.items() if value == self.windows_permission.get())}, self.engine.preferences.path)
            if not config["enabled"]:
                self.engine.proactive.stop()
            if not self.computer_enabled.get():
                self.engine.computer.stop()
            self.engine.proactive.balance_paused = False
            self.engine.proactive.failures = 0
            self.baseline = self.values()
            self.status.set("设置已保存；Windows 权限仅在手动应用时申请")
        previous = self.baseline
        try:
            apply()
        except Exception as exc:
            if previous:
                for key, value in previous[0].items():
                    self.fields[key].set(value)
                self.computer_enabled.set(previous[1])
                self.permission.set(previous[2])
                self.windows_permission.set(previous[3])
            messagebox.showerror("设置未保存", redact(str(exc)), parent=self.o.root)

    def refresh(self):
        self.follow_items = self.engine.proactive.store.items()
        self.follow_list.delete(0, "end")
        for item in self.follow_items:
            state = {"pending": "待跟进", "running": "生成中", "paused": "已暂停", "cancelled": "已取消", "completed": "项目已完成", "done": "已完成"}.get(item["state"], item["state"])
            suffix = " · 持续关心" if item.get("ongoing") and item["state"] not in ("completed", "cancelled") else ""
            self.follow_list.insert("end", "%s · %s · %s%s" % (state, datetime.fromtimestamp(item["due_at"], SHANGHAI).strftime("%m-%d %H:%M"), item["title"], suffix))

    def add_followup(self):
        def add():
            self.engine.proactive.store.add(self.follow_title.get(), self.follow_when.get())
            self.follow_title.set("")
            self.refresh()
        self.helper.report(add)

    def cancel_followup(self):
        selected = self.follow_list.curselection()
        if selected:
            self.engine.proactive.store.cancel(self.follow_items[selected[0]]["id"])
            self.refresh()

    def reschedule(self):
        selected = self.follow_list.curselection()
        if selected:
            def apply():
                self.engine.proactive.store.reschedule(self.follow_items[selected[0]]["id"], self.follow_when.get())
                self.refresh()
            self.helper.report(apply)

    def prepare(self, future):
        if future.done():
            return
        if self.o._settings_win is not None:
            future.set_exception(RuntimeError("请先关闭设置，再看屏幕或操作电脑"))
            return
        if not self.prepared:
            self.was_visible = self.o.visible()
            self.prepared = True
        self.o.root.withdraw()
        if self.controller is None or not self.controller.winfo_exists():
            self.controller = tk.Toplevel(self.o.root)
            self.controller.withdraw()
            self.controller.title("Coco · 电脑操作")
            self.controller.attributes("-topmost", True)
            self.controller.geometry("340x90+%d+%d" % (max(0, self.o.root.winfo_screenwidth() - 360), max(0, self.o.root.winfo_screenheight() - 150)))
            self.helper.label(self.controller, self.stop_hint()).pack(pady=8)
            self.helper.button(self.controller, "停止电脑操作", self.stop).pack()
            self.controller.protocol("WM_DELETE_WINDOW", self.stop)
            # 停止浮窗不能成为待操作窗口，也不能在截图前抢走目标的焦点。
            self.controller.update_idletasks()
            u32 = ctypes.windll.user32
            u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            u32.GetAncestor.restype = wintypes.HWND
            hwnd = u32.GetAncestor(self.controller.winfo_id(), 2)
            get_style = u32.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else u32.GetWindowLongW
            set_style = u32.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else u32.SetWindowLongW
            get_style.argtypes, get_style.restype = [wintypes.HWND, ctypes.c_int], ctypes.c_ssize_t
            set_style.argtypes, set_style.restype = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t], ctypes.c_ssize_t
            set_style(hwnd, -20, get_style(hwnd, -20) | 0x08000080)  # NOACTIVATE | TOOLWINDOW
            if not get_style(hwnd, -20) & 0x08000000:
                self.controller.destroy()
                future.set_exception(RuntimeError("停止浮窗无法设置为不抢焦点，电脑操作未开始"))
                return
            self.engine.computer.excluded_windows = {int(hwnd), int(u32.GetAncestor(self.o.root.winfo_id(), 2))}
            self.controller.deiconify()
        self.controller.attributes("-topmost", True)
        self.o.root.update_idletasks()
        # 让系统先恢复目标窗口，不阻塞 Tk 消息泵。
        self.o.root.after(160, lambda: None if future.done() else future.set_result(True))

    def handle(self, event):
        kind = event.get("type")
        if kind == "computer_prepare":
            self.prepare(event["future"])
        elif kind == "computer_status":
            self.status.set(event["message"])
        elif kind == "computer_capture":
            self.last_capture = event["path"]
        elif kind == "proactive_ready":
            if not self.engine.proactive.store.notice_is_current(event["ref_id"]):
                return
            with self.engine.personal.connect() as db:
                notice = self.engine.personal._notice(db, "proactive", "Coco 主动联系", event["text"], event["ref_id"], time.time())
            current = validate_preferences(read_settings(self.engine.preferences.path).get("proactive", {}))
            if current["enabled"] and not quiet(datetime.now(SHANGHAI), current):
                self.o.workspace.notify(notice)
        elif kind == "done":
            if self.controller is not None and self.controller.winfo_exists():
                self.controller.destroy()
            if self.prepared and self.was_visible:
                self.o.show()
            self.prepared = False

    def tick(self):
        blocked = (self.o.busy or self.engine.busy or self.o._ask_pending is not None or self.o._capturing
                   or self.o._hold_state["enabled"]
                   or bool(self.o.entry.get().strip()) or bool(self.o.workspace.paths))
        if blocked:
            self.maintenance_cancel.set()
            self.engine.idle_memory.stop()
            self.engine.proactive.stop()
            return
        if time.monotonic() < self.next_tick:
            return
        self.next_tick = time.monotonic() + 15
        if self.maintenance.busy:
            return
        self.maintenance_cancel = cancel = threading.Event()

        def finished(result, error):
            if error is not None:
                self.status.set("后台维护暂不可用，已有记录保留；请查看日志")

        self.maintenance.submit(lambda: self._maintenance_tick(cancel), finished)

    def _maintenance_tick(self, cancel):
        # 所有数据库预检、预算检查和提示词准备都在工作线程。
        # 这里只读线程安全的数据源，不访问 Tk 控件。
        if self.maintenance.closed or cancel.is_set() or self.engine.busy:
            return
        blocked = (self.o.held.snapshot()["enabled"] or bool(self.o.phase1.pending.items())
                   or bool(getattr(self.o, "voice_call", None) and self.o.voice_call.active))
        idle = self.engine.computer.backend.idle_seconds()
        if self.maintenance.closed or cancel.is_set() or self.engine.busy:
            return
        growth = self.engine.growth_service
        if not growth.running:
            self.engine.idle_memory.tick(blocked or idle < 60 or self.engine.proactive.running, preflight_cancel=cancel)
        if self.maintenance.closed or cancel.is_set() or self.engine.busy:
            return
        growth.tick(blocked or idle < 60 or self.engine.proactive.running
                    or self.engine.idle_memory.running or self.engine.idle_context.running, preflight_cancel=cancel)
        if self.maintenance.closed or cancel.is_set() or self.engine.busy:
            return
        self.engine.proactive.tick(blocked or idle < 600 or self.engine.idle_memory.running
                                   or self.engine.idle_context.running or growth.running, preflight_cancel=cancel)

    def close(self):
        self.maintenance_cancel.set()
        self.maintenance.close()
        if self.engine.knowledge.rag is not None:
            self.engine.knowledge.rag.close()
        self.engine.idle_memory.stop()
        self.engine.proactive.stop()
        self.engine.computer.stop()
        if self.controller is not None and self.controller.winfo_exists():
            self.controller.destroy()
