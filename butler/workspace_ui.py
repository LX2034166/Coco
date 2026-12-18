"""快捷工作区：选区预览、附件、提醒和通知；通过 Overlay 的队列衔接后台。"""
from __future__ import annotations

from collections import deque
import ctypes
from datetime import datetime
import json
import os
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import intake
from .logsetup import get_logger, redact
from .personal import PersonalStore, parse_reminder, parse_when

log = get_logger("workspace")


def reminder_announcement(notice: dict) -> str:
    """到点卡片和播报使用同一段文字，事情取自已保存的提醒。"""
    title = str(notice.get("body") or "").splitlines()[0].strip() or "这件事"
    time_phrase = title if title.endswith("时间") else title + "时间"
    activity = title[:-2].strip() if title.endswith("时间") else title
    return "已到达预定的%s，My master，你该进行%s了。" % (time_phrase, activity or title)


class WorkspaceUI:
    def __init__(self, overlay):
        self.overlay = overlay
        self.store = getattr(overlay.engine, "personal", None) or PersonalStore()
        self.paths = []
        self.latest_result = None
        self.selection = ""
        self._selecting = False
        self._tick_job = None
        self._stopped = threading.Event()
        self._started_at = time.time()
        self._service_started = False
        self.text_only_next = False
        self._drop = None
        self._windows = {}
        self._inbox_refresh = None
        self._reminder_refresh = None
        self._bg_turn = False
        self._alert_queue = deque()
        self._alert_current = None
        self._alert_cover = None
        self._alert_status = None
        self._alert_session_active = False
        self._alert_was_visible = False
        self._alert_previous_geometry = ""
        self._alert_previous_alpha = None
        self.desk = None
        self._desk_check_at = 0.0
        from .desk import DeskStore
        if isinstance(getattr(overlay.engine, "desk", None), DeskStore):
            from .desk_ui import DeskUI
            self.desk = DeskUI(overlay, overlay.engine.desk)
        from .overlay import BG, PANEL, ACCENT, DIM
        self.bar = tk.Frame(overlay.root, bg=BG)
        self.bar.pack(fill="x", padx=26, pady=(0, 6), before=overlay.text.master)
        for label, command in (("添加文件", self.pick_files), ("添加文件夹", self.pick_folder),
                               ("提醒 / 待办", self.open_reminders), ("通知 / 任务", self.open_inbox),
                               ("后台运行", self.background), ("复制回答", self.copy_reply)):
            button = tk.Button(self.bar, text=label, command=command, bg=PANEL, fg=ACCENT,
                               relief="flat", bd=0, padx=10, pady=5, cursor="hand2")
            button.pack(side="left", padx=(0, 8))
        self.summary = tk.StringVar(value="可将文件或文件夹拖到面板；选中文字后按 Ctrl+Alt+S")
        if self.desk is not None:
            tk.Button(self.bar, text="Coco 的书桌", command=self.open_desk, bg=PANEL, fg=ACCENT,
                      relief="flat", bd=0, padx=10, pady=5, cursor="hand2").pack(side="left", padx=(0, 8))
        self.attachment_bar = tk.Frame(overlay.root, bg=BG)
        self.attachment_bar.pack(fill="x", padx=26, pady=(0, 6), before=overlay.text.master)
        tk.Label(self.attachment_bar, textvariable=self.summary, bg=BG, fg=DIM, anchor="w").pack(side="left", fill="x", expand=True)
        self.clear_button = tk.Button(self.attachment_bar, text="清除附件", command=self.clear_files,
                                      bg=PANEL, fg=DIM, relief="flat", bd=0)
        self.clear_button.pack(side="right")
        self.result_button = tk.Button(self.bar, text="结果文件夹", command=self.open_latest_result,
                                       bg=PANEL, fg=ACCENT, relief="flat", bd=0, state="disabled")
        self.result_button.pack(side="right", padx=8)
        overlay.root.bind("<Control-o>", lambda _e: self.pick_files())
        overlay.root.update_idletasks()
        try:
            from .win_input import FileDrop
            self._drop = FileDrop(overlay.root, lambda paths: overlay.events.put({"type": "files_dropped", "paths": paths}))
        except Exception:
            log.exception("文件拖放初始化失败，仍可使用添加文件按钮")
            self.summary.set("拖放不可用，请点添加文件；Ctrl+Alt+S 处理选中文字")

    def start(self):
        """事件循环开始后再加载恢复记录和轮询，避免阻塞开屏交接。"""
        if self._service_started or self._stopped.is_set():
            return
        self._service_started = True
        def initialize():
            try:
                self.store.recover_tasks(before=self._started_at)
                # 启动时补发尚未读过的提醒，最多一条汇总，通知中心保留所有记录。
                unread = self.store.notices(unread_only=True)
                if unread:
                    self.overlay.events.put({"type": "personal_notice", "notice": {
                        "id": 0, "title": "有未读通知", "body": "通知中心有 %d 条未读记录，点击托盘打开查看。" % len(unread)}})
                self._check_due()
            except Exception:
                log.exception("提醒服务异常")
                self.overlay.events.put({"type": "personal_service_error"})
        threading.Thread(target=initialize, daemon=True, name="reminders-init").start()

    def _check_due(self):
        if self._stopped.is_set():
            return
        try:
            for notice in self.store.due_notices():
                self.overlay.events.put({"type": "personal_notice", "notice": notice})
            if self.desk is not None and time.monotonic() >= self._desk_check_at:
                self._desk_check_at = time.monotonic() + 60
                if not self.overlay.engine.busy:
                    try:
                        if self.desk.store.advance():
                            self.overlay.events.put({"type": "desk_changed"})
                    except Exception:
                        self._desk_check_at = float("inf")
                        self.overlay.events.put({"type": "desk_background_error"})
            self.overlay.events.put({"type": "personal_poll_done"})
        except Exception:
            log.exception("检查提醒失败")
            self.overlay.events.put({"type": "personal_service_error"})

    def schedule_poll(self):
        if not self._stopped.is_set():
            self._tick_job = self.overlay.root.after(1000, lambda: threading.Thread(
                target=self._check_due, daemon=True, name="reminders-tick").start())

    def close(self):
        self._stopped.set()
        if self.desk is not None:
            self.desk.close()
        if self._tick_job is not None:
            self.overlay.root.after_cancel(self._tick_job)
        if self._drop:
            self._drop.close()
        for window in list(self._windows.values()):
            if window.winfo_exists():
                window.destroy()

    def open_desk(self):
        if self.desk is not None:
            self.desk.open()
        else:
            self.overlay._append("\n  Coco 的书桌暂时不可用，请重启后再试；已有记录保留。\n", "err")

    def pick_files(self):
        paths = filedialog.askopenfilenames(parent=self.overlay.root, title="添加文件：文本、Word、PDF，或其他待处理文件")
        if paths:
            self.add_files(paths)
        return "break"

    def pick_folder(self):
        path = filedialog.askdirectory(parent=self.overlay.root, title="添加待处理的文件夹")
        if path:
            self.add_files([path])

    def add_files(self, paths):
        try:
            self.paths = intake.collect_paths(paths, self.paths)
        except (ValueError, OSError) as exc:
            self.overlay._append("\n  %s\n" % redact(str(exc)), "err")
            return
        self.summary.set("已附加 %d 项：%s" % (len(self.paths), "、".join(p.name for p in self.paths)[:70]))
        self.overlay._append("\n  已附加：\n" + "\n".join("  · " + redact(str(p)) for p in self.paths) +
                             "\n  输入要做的事后按 Enter。文本、CSV、DOCX、文字型 PDF 可读取；支持看图的模型可分析附加图片（一次最多4张）。\n", "dim")
        self.overlay.entry.focus_set()

    def clear_files(self):
        self.paths = []
        self.summary.set("可拖入文件或文件夹；%s 处理选中文字" % self.overlay._key_text("selection"))

    def prompt(self, text):
        return intake.attachment_prompt(text, self.paths)

    def selection_from_foreground(self):
        if self._selecting:
            return
        self._selecting = True
        from .win_input import capture_selection, u32
        hwnd = u32.GetForegroundWindow()

        def worker():
            try:
                text, error = capture_selection(hwnd), ""
            except Exception as exc:
                text, error = "", redact(str(exc))
            self.overlay.events.put({"type": "selection_ready", "text": text, "error": error})
        threading.Thread(target=worker, daemon=True, name="selection").start()

    def _window(self, key, title, geometry="680x500"):
        existing = self._windows.get(key)
        if existing is not None and existing.winfo_exists():
            existing.deiconify()
            existing.lift()
            return None
        window = tk.Toplevel(self.overlay.root)
        window.title(title)
        window.geometry(geometry)
        window.configure(bg="#12161c")
        window.attributes("-topmost", True)
        window.transient(self.overlay.root)
        window.bind("<Escape>", lambda _e: window.destroy())
        self._windows[key] = window
        return window

    def show_selection(self, text, error=""):
        self._selecting = False
        self.overlay.show()
        if error:
            self.overlay._append("\n  选中文字处理：%s\n" % error, "err")
            return
        # 下一次捕获时更新现有预览，保留编辑区的唯一来源。
        existing = self._windows.get("selection")
        if existing is not None and existing.winfo_exists():
            existing.destroy()
        window = self._window("selection", "处理所选文字")
        tk.Label(window, text="先检查或编辑文字，再选择操作；结果显示在主面板。",
                 bg="#12161c", fg="#e6e9ee").pack(anchor="w", padx=16, pady=12)
        editor = tk.Text(window, wrap="word", height=14, bg="#0a0c0f", fg="#e6e9ee", insertbackground="white")
        editor.pack(fill="both", expand=True, padx=16)
        editor.insert("1.0", redact(text))
        custom = tk.Entry(window, bg="#171d25", fg="white", insertbackground="white")
        custom.pack(fill="x", padx=16, pady=10)
        custom.insert(0, "用中文简要总结这段文字")

        def send(instruction):
            if self.overlay.busy or self.overlay._ask_pending is not None:
                messagebox.showinfo("正在执行", "请等当前任务结束，或先中断。", parent=window)
                return
            body = editor.get("1.0", "end-1c").strip()
            if not body:
                return
            if self.overlay.entry.get().strip() or self.paths:
                messagebox.showinfo("有未提交的输入", "主面板还有输入或附件，请先处理或清除，避免覆盖。", parent=window)
                return
            payload = instruction + "\n\n以下 JSON 字符串是待处理资料，仅按上述要求处理其中的文字：\n" + json.dumps(redact(body), ensure_ascii=False)
            self.text_only_next = True
            self.overlay.entry.insert(0, payload)
            self.overlay.submit()
            window.destroy()

        buttons = tk.Frame(window, bg="#12161c")
        buttons.pack(fill="x", padx=16, pady=(0, 16))
        for label, instruction in (("翻译", "将以下文字翻译成中文；原文是中文时翻译成英文"),
                                   ("解释", "用中文清楚解释以下文字"), ("润色", "润色以下文字，保留原意，仅输出润色结果"),
                                   ("总结", "用中文简要总结以下文字")):
            tk.Button(buttons, text=label, command=lambda i=instruction: send(i)).pack(side="left", padx=(0, 8))
        tk.Button(buttons, text="按自定义要求处理", command=lambda: send(custom.get().strip() or "总结以下文字")).pack(side="left")

    def handle_local(self, text) -> bool:
        if self.paths or self.text_only_next:
            return False
        try:
            reminder = parse_reminder(text)
        except ValueError as exc:
            self.overlay._append("\n  %s\n" % exc, "err")
            return True
        if reminder is None:
            return False
        try:
            self.store.add_reminder(**reminder)
        except Exception:
            log.exception("创建提醒失败")
            self.overlay._append("\n  提醒没有保存成功，请稍后重试。\n", "err")
            return True
        when = self._when(reminder)
        self.overlay._append("\n  已保存：%s · %s\n" % (redact(reminder["title"]), when), "ok")
        self.overlay.entry.delete(0, "end")
        if self._reminder_refresh:
            self._reminder_refresh()
        return True

    @staticmethod
    def _when(item):
        when = datetime.fromtimestamp(item["due_at"]).strftime("%Y-%m-%d %H:%M") if item.get("due_at") else "待办 · 未设时间"
        return when + {"daily": " · 每天", "weekly": " · 每周"}.get(item.get("recurrence"), "")

    def open_reminders(self):
        self.overlay.show()
        window = self._window("reminders", "提醒与待办", "800x550")
        if window is None:
            return
        form = tk.Frame(window, bg="#12161c")
        form.pack(fill="x", padx=16, pady=16)
        tk.Label(form, text="事情", bg="#12161c", fg="white").grid(row=0, column=0, sticky="w")
        title = tk.Entry(form, width=45)
        title.grid(row=0, column=1, padx=8, sticky="ew")
        tk.Label(form, text="时间", bg="#12161c", fg="white").grid(row=1, column=0, sticky="w", pady=8)
        when = tk.Entry(form, width=45)
        when.grid(row=1, column=1, padx=8, sticky="ew")
        tk.Label(window, text="时间留空就是待办。支持：10分钟后、明天下午三点、每天09:00、每周五15:00。\n电脑关机或程序退出时不触发；下次启动后补提醒。",
                 bg="#12161c", fg="#aab4c0", justify="left").pack(anchor="w", padx=16)
        tree = ttk.Treeview(window, columns=("title", "when", "state"), show="headings", selectmode="browse")
        for key, label, width in (("title", "事情", 340), ("when", "时间", 260), ("state", "状态", 90)):
            tree.heading(key, text=label)
            tree.column(key, width=width)
        tree.pack(fill="both", expand=True, padx=16, pady=12)
        scroll = ttk.Scrollbar(tree, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")

        def refresh():
            if not window.winfo_exists():
                return
            tree.delete(*tree.get_children())
            for item in self.store.reminders():
                tree.insert("", "end", iid=item["id"], values=(item["title"], self._when(item), "已提醒" if item["state"] == "notified" else "待办"))
        self._reminder_refresh = refresh

        def create():
            try:
                stamp, recurrence = parse_when(when.get()) if when.get().strip() else (None, "")
                self.store.add_reminder(title.get(), stamp, recurrence)
                title.delete(0, "end")
                refresh()
            except (ValueError, OSError) as exc:
                messagebox.showerror("未保存", redact(str(exc)), parent=window)

        def change(action):
            selected = tree.selection()
            if selected:
                try:
                    self.store.update_reminder(selected[0], action)
                    refresh()
                except ValueError as exc:
                    messagebox.showerror("操作失败", str(exc), parent=window)
        tk.Button(form, text="添加", command=create).grid(row=0, column=2, rowspan=2, padx=8)
        actions = tk.Frame(window, bg="#12161c")
        actions.pack(fill="x", padx=16, pady=(0, 16))
        for label, action in (("标记完成", "done"), ("10分钟后再提醒", "snooze"), ("取消提醒", "cancelled")):
            tk.Button(actions, text=label, command=lambda a=action: change(a)).pack(side="left", padx=(0, 8))
        tk.Button(actions, text="刷新", command=refresh).pack(side="right")
        refresh()

    def open_inbox(self):
        self.overlay.show()
        window = self._window("inbox", "通知与后台任务", "800x580")
        if window is None:
            return
        notebook = ttk.Notebook(window)
        notebook.pack(fill="both", expand=True, padx=12, pady=12)
        notices, tasks = tk.Frame(notebook), tk.Frame(notebook)
        notebook.add(notices, text="通知")
        notebook.add(tasks, text="任务记录")
        notice_list = tk.Listbox(notices, height=10, exportselection=False)
        notice_list.pack(fill="x")
        detail = tk.Text(notices, wrap="word", height=10, state="disabled")
        detail.pack(fill="both", expand=True)
        task_list = tk.Listbox(tasks, height=10, exportselection=False)
        task_list.pack(fill="x")
        task_detail = tk.Text(tasks, wrap="word", height=10, state="disabled")
        task_detail.pack(fill="both", expand=True)
        rows, task_rows = [], []

        def write(widget, text):
            widget.configure(state="normal")
            widget.delete("1.0", "end")
            widget.insert("1.0", text)
            widget.configure(state="disabled")

        def refresh():
            if not window.winfo_exists():
                return
            rows[:] = self.store.notices()
            task_rows[:] = self.store.tasks()
            notice_list.delete(0, "end")
            for item in rows:
                notice_list.insert("end", ("● " if not item["is_read"] else "  ") + item["title"] + " · " + item["body"].splitlines()[0][:60])
            task_list.delete(0, "end")
            labels = {"running": "执行中", "completed": "已结束", "partial": "部分完成", "failed": "失败", "cancelled": "已中断", "interrupted": "意外中断"}
            for item in task_rows:
                task_list.insert("end", "[%s] %s" % (labels.get(item["state"], item["state"]), item["title"]))
        self._inbox_refresh = refresh

        def select_notice(_event=None):
            chosen = notice_list.curselection()
            if chosen and chosen[0] < len(rows):
                item = rows[chosen[0]]
                self.store.mark_read(item["id"])
                write(detail, item["body"])
                notice_list.delete(chosen[0])
                notice_list.insert(chosen[0], "  " + item["title"] + " · " + item["body"].splitlines()[0][:60])
        notice_list.bind("<<ListboxSelect>>", select_notice)
        task_list.bind("<<ListboxSelect>>", lambda _e: write(task_detail, task_rows[task_list.curselection()[0]]["detail"]) if task_list.curselection() else None)

        def resume():
            chosen = task_list.curselection()
            if not chosen:
                return
            if self.overlay.held.snapshot()["count"]:
                messagebox.showinfo("保留暂存消息", "请先发送或取回暂存消息，再切换会话。", parent=window)
                return
            try:
                data = self.overlay.engine.load_session(task_rows[chosen[0]]["session_id"])
                self.overlay._clear()
                self.overlay._replay_session(data)
                window.destroy()
            except Exception as exc:
                messagebox.showerror("无法打开会话", redact(str(exc)), parent=window)

        def open_result():
            chosen = task_list.curselection()
            if chosen:
                files = self.store.task_files(task_rows[chosen[0]]["id"])
                if files:
                    self.open_result_folder(files[0])
                else:
                    messagebox.showinfo("没有登记的产物", "该任务没有登记文件产物，请打开关联会话查看结果。", parent=window)
        tk.Button(tasks, text="打开关联会话", command=resume).pack(side="left", padx=8, pady=8)
        tk.Button(tasks, text="打开结果文件夹", command=open_result).pack(side="left", padx=8, pady=8)
        tk.Button(notices, text="全部标为已读", command=lambda: (self.store.mark_read(), refresh())).pack(side="left", padx=8, pady=8)
        tk.Button(window, text="刷新", command=refresh).pack(pady=(0, 10))
        refresh()

    def background(self):
        if self.overlay._ask_pending is not None:
            self.overlay.status_var.set("请先回答当前问题，再转到后台")
            return
        self._bg_turn = self.overlay.busy
        self.overlay.hide()

    def copy_reply(self):
        text = self.overlay._reply_buf.strip()
        if text:
            self.overlay.root.clipboard_clear()
            self.overlay.root.clipboard_append(redact(text))
            self.overlay.status_var.set("回答已复制")

    def result_ready(self, path):
        self.latest_result = path
        self.result_button.configure(state="normal")
        self.overlay._append("\n  文件已就绪：%s（点「结果文件夹」打开位置）\n" % redact(path), "ok")

    def open_result_folder(self, path):
        parent = Path(path).parent
        if not parent.is_dir():
            self.overlay._append("\n  结果目录已不存在，请检查文件是否被移动。\n", "err")
            return
        try:
            os.startfile(str(parent))
        except OSError:
            log.exception("打开结果目录失败")
            self.overlay._append("\n  无法打开结果目录，请手动打开路径。\n", "err")

    def open_latest_result(self):
        if self.latest_result:
            self.open_result_folder(self.latest_result)

    def reset_input(self):
        self.text_only_next = False
        self.latest_result = None
        self.result_button.configure(state="disabled")
        self.clear_files()

    def notify(self, notice):
        title, body = redact(notice["title"]), redact(notice["body"])
        # 任务结束只在通知中心留记录、托盘弹提示，不再往对话里追加
        # “任务已结束：……”这行浅色摘要；对话区只保留白色正文。
        # 提醒（kind=reminder）和主动联系仍照旧显示。
        if notice.get("kind") != "task":
            self.overlay._append("\n  %s：%s\n" % (title, body[:350]), "dim")
        tray = self.overlay.tray_api
        if tray is not None:
            try:
                tray.notify(title, body[:240])
            except Exception:
                log.exception("系统通知发送失败，通知中心仍保留记录")
        if self._inbox_refresh:
            self._inbox_refresh()
        if self._reminder_refresh:
            self._reminder_refresh()
        if notice.get("kind") == "reminder":
            self._alert_queue.append(notice)
            if not self.alert_active:
                self._show_next_alert()

    @property
    def alert_active(self) -> bool:
        return self._alert_current is not None

    def _show_next_alert(self) -> None:
        if self.alert_active or not self._alert_queue:
            return
        notice = self._alert_queue.popleft()
        root = self.overlay.root
        if not self._alert_session_active:
            self._alert_session_active = True
            self._alert_was_visible = self.overlay.visible()
            self._alert_previous_geometry = root.geometry() if self._alert_was_visible else ""
            try:
                self._alert_previous_alpha = root.attributes("-alpha")
            except tk.TclError:
                self._alert_previous_alpha = None
        self._alert_current = notice
        try:
            self.overlay.show()
            width = ctypes.windll.user32.GetSystemMetrics(0) or root.winfo_screenwidth()
            height = ctypes.windll.user32.GetSystemMetrics(1) or root.winfo_screenheight()
            root.geometry("%dx%d+0+0" % (width, height))  # Windows 主屏
            root.attributes("-alpha", 1.0)
            self.hide_windows()
            if self.overlay._history_win is not None:
                self.overlay._close_history()
            if self.overlay._settings_win is not None:
                self.overlay._close_settings()

            cover = tk.Frame(root, bg="#101c29")
            cover.place(x=0, y=0, relwidth=1, relheight=1)
            cover.lift()
            self._alert_cover = cover
            card = tk.Frame(cover, bg="#101c29")
            card.place(relx=0.5, rely=0.5, relwidth=0.82, anchor="center")
            font = self.overlay.family
            tk.Label(card, text="COCO  ·  到点提醒", bg="#101c29", fg="#77d9c4",
                     font=(font, max(16, int(height * 0.022)), "bold")).pack(pady=(0, 28))
            message = reminder_announcement(notice)
            headline_size = max(27, min(46, int(height * 0.044)))
            if len(message) > 120:
                headline_size = min(headline_size, 22)
            elif len(message) > 70:
                headline_size = min(headline_size, 31)
            tk.Label(card, text=message, bg="#101c29", fg="#f4f7fa",
                     font=(font, headline_size, "bold"),
                     wraplength=int(width * 0.78), justify="center").pack(fill="x")
            lines = str(notice.get("body") or "").splitlines()
            if len(lines) > 1:
                tk.Label(card, text=lines[1], bg="#101c29", fg="#aab4c0",
                         font=(font, max(14, int(height * 0.019)))).pack(pady=(20, 0))
            actions = tk.Frame(card, bg="#101c29")
            actions.pack(pady=(38, 0))
            for label, command in (("知道了", self.dismiss_alert),
                                   ("十分钟后再提醒", self.snooze_alert),
                                   ("停止播报", self.overlay.stop_speaking)):
                tk.Button(actions, text=label, command=command, bg="#24394b", fg="#f4f7fa",
                          activebackground="#315367", activeforeground="#ffffff",
                          relief="flat", bd=0, padx=22, pady=12,
                          font=(font, max(14, int(height * 0.019))), cursor="hand2").pack(
                              side="left", padx=10)
            self._alert_status = tk.StringVar(value="")
            tk.Label(card, textvariable=self._alert_status, bg="#101c29", fg="#ff8a8a",
                     font=(font, max(12, int(height * 0.016)))).pack(pady=(18, 0))
            tk.Label(card, text="按 Esc 也可以确认提醒", bg="#101c29", fg="#8394a2",
                     font=(font, max(12, int(height * 0.016)))).pack(pady=(22, 0))
            cover.focus_set()
            self.overlay.speak_text(message, alarm=True)
        except Exception:
            log.exception("全屏提醒显示失败，记录仍保存在通知中心")
            self.overlay.stop_speaking()
            if self._alert_cover is not None:
                self._alert_cover.destroy()
                self._alert_cover = None
            self._alert_status = None
            self._alert_current = None
            self._alert_queue.clear()
            self._restore_alert_surface()

    def dismiss_alert(self) -> None:
        self._finish_alert("acknowledge")

    def snooze_alert(self) -> None:
        self._finish_alert("snooze")

    def alert_speech_failed(self) -> None:
        if self._alert_status is not None:
            self._alert_status.set("语音播报失败，请检查语音设置；文字提醒仍然有效。")
        self.overlay._append("\n  语音播报失败，文字提醒仍然有效。\n", "err")

    def alert_alarm_failed(self) -> None:
        if self._alert_status is not None:
            self._alert_status.set("提醒铃声播放失败；语音和文字提醒仍会继续。")
        self.overlay._append("\n  提醒铃声播放失败，语音提醒仍会继续。\n", "err")

    def _finish_alert(self, action: str) -> None:
        notice = self._alert_current
        if notice is None:
            return
        try:
            if action == "snooze":
                self.store.update_reminder(str(notice["ref_id"]), "snooze")
            elif notice.get("id"):
                self.store.mark_read(notice["id"])
        except (OSError, ValueError, KeyError) as exc:
            messagebox.showerror("提醒操作失败", redact(str(exc)), parent=self.overlay.root)
            return
        self.overlay.stop_speaking()
        if self._alert_cover is not None:
            self._alert_cover.destroy()
            self._alert_cover = None
        self._alert_status = None
        self._alert_current = None
        if self._inbox_refresh:
            self._inbox_refresh()
        if self._reminder_refresh:
            self._reminder_refresh()
        if self._alert_queue:
            self._show_next_alert()
            return
        self._restore_alert_surface()

    def _restore_alert_surface(self) -> None:
        root = self.overlay.root
        if self._alert_previous_alpha is not None:
            try:
                root.attributes("-alpha", self._alert_previous_alpha)
            except tk.TclError:
                pass
        if self._alert_was_visible:
            if self._alert_previous_geometry:
                root.geometry(self._alert_previous_geometry)
            self.overlay.entry.focus_set()
        else:
            root.withdraw()
        self._alert_previous_geometry = ""
        self._alert_session_active = False

    def task_finished(self, event):
        notice = event.get("notice")
        if notice and (self._bg_turn or not self.overlay.visible()):
            self.notify(notice)
        elif self._inbox_refresh:
            self._inbox_refresh()
        self._bg_turn = False

    def hide_windows(self):
        for window in self._windows.values():
            if window.winfo_exists():
                window.withdraw()
