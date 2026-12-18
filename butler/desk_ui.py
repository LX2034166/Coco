"""一张可以随时回来看的原生书桌，不替换聊天窗口。"""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, simpledialog, ttk

from .desk_player import DeskPlayer
from .ui_jobs import LatestJob

PAPER = "#f1ede5"
CARD = "#fcfaf5"
INK = "#363d39"
MUTED = "#69756e"
ACCENT = "#496653"
LINE = "#d8ddd2"


def duration(seconds):
    return "%d:%02d" % divmod(round(seconds), 60)


class DeskUI:
    def __init__(self, overlay, store):
        self.o, self.store = overlay, store
        self.window = None
        self.state = None
        self.player = DeskPlayer(overlay.events)
        self.job = LatestJob(overlay.events, "coco-desk")
        self.status = None
        self.displayed_ids = []
        self.background_error = ""

    def button(self, parent, text, command, primary=False):
        return tk.Button(parent, text=text, command=command, relief="flat", bd=0,
                         bg=ACCENT if primary else LINE, fg="white" if primary else INK,
                         activebackground="#c8d4c7", padx=12, pady=7, cursor="hand2",
                         font=(self.o.family, 10))

    def open(self):
        if self.window is not None and self.window.winfo_exists():
            self.window.deiconify()
            self.window.lift()
            self.refresh()
            return
        window = self.window = tk.Toplevel(self.o.root)
        window.title("Coco 的书桌")
        width = min(1120, max(850, window.winfo_screenwidth() - 100))
        height = min(760, max(650, window.winfo_screenheight() - 100))
        window.geometry(f"{width}x{height}")
        window.minsize(850, 650)
        window.configure(bg=PAPER)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(2, weight=1)
        window.protocol("WM_DELETE_WINDOW", self.hide)
        window.bind("<Escape>", lambda _e: self.hide())
        head = tk.Frame(window, bg=PAPER)
        head.grid(row=0, column=0, sticky="ew", padx=26, pady=(22, 12))
        tk.Label(head, text="COCO / 小电台", bg=PAPER, fg=MUTED,
                 font=(self.o.family, 10)).pack(anchor="w")
        tk.Label(head, text="留一小段时间", bg=PAPER, fg=INK,
                 font=(self.o.family, 25, "bold")).pack(anchor="w", pady=(3, 5))
        self.activity = tk.StringVar(value="正在打开书桌…")
        tk.Label(head, textvariable=self.activity, bg=PAPER, fg=MUTED,
                 anchor="w", wraplength=950, font=(self.o.family, 11)).pack(fill="x")
        toolbar = tk.Frame(window, bg=PAPER)
        toolbar.grid(row=1, column=0, sticky="ew", padx=26, pady=(0, 14))
        self.button(toolbar, "＋ 放入本地音乐", self.pick, True).pack(side="left")
        self.autonomous = tk.BooleanVar(value=True)
        tk.Checkbutton(toolbar, text="让 Coco 慢慢整理", variable=self.autonomous,
                       command=self.toggle_auto, bg=PAPER, fg=INK,
                       activebackground=PAPER, font=(self.o.family, 10)).pack(side="left", padx=16)
        self.button(toolbar, "刷新", self.refresh).pack(side="right")
        body = tk.Frame(window, bg=PAPER)
        body.grid(row=2, column=0, sticky="nsew", padx=26)
        for column, weight in enumerate((34, 35, 31)):
            body.columnconfigure(column, weight=weight, uniform="desk")
        body.rowconfigure(0, weight=1)
        panels = []
        for column, (title, subtitle) in enumerate((("桌上的曲目", "只放你愿意带来的音乐"),
                                                   ("她正在排的一期", "草稿和成品都留在这里"),
                                                   ("留给对方", "不用马上回，碰见了再听"))):
            panel = tk.Frame(body, bg=CARD, padx=14, pady=14)
            panel.grid(row=0, column=column, sticky="nsew", padx=(0 if column == 0 else 8, 0))
            tk.Label(panel, text=title, bg=CARD, fg=INK, font=(self.o.family, 14, "bold")).pack(anchor="w")
            tk.Label(panel, text=subtitle, bg=CARD, fg=MUTED, font=(self.o.family, 9)).pack(anchor="w", pady=(4, 14))
            panels.append(panel)
        style = ttk.Style(window)
        style.configure("Desk.Treeview", background=CARD, fieldbackground=CARD, foreground=INK,
                        rowheight=32, font=(self.o.family, 10), borderwidth=0)
        style.configure("Desk.Treeview.Heading", font=(self.o.family, 9))
        self.library = self.tree(panels[0], ("song", "time"), ("曲目", "时长"))
        self.library.column("time", width=52, stretch=False)
        self.library.bind("<Double-1>", lambda _e: self.play_selected())
        self.library_empty = tk.StringVar(value="")
        tk.Label(panels[0], textvariable=self.library_empty, bg=CARD, fg=MUTED,
                 wraplength=245, justify="left").pack(fill="x", pady=8)
        row = tk.Frame(panels[0], bg=CARD)
        row.pack(fill="x", pady=(6, 0))
        self.button(row, "听这首", self.play_selected).pack(side="left")
        self.button(row, "留给她", self.leave).pack(side="right")
        self.button(panels[0], "加入这一期", self.add_to_draft).pack(fill="x", pady=(8, 0))
        self.editions = ttk.Combobox(panels[1], state="readonly", font=(self.o.family, 10))
        self.editions.pack(fill="x", pady=(0, 10))
        self.editions.bind("<<ComboboxSelected>>", lambda _e: self.show_edition())
        self.playlist = self.tree(panels[1], ("song",), ("播放顺序",))
        self.reason = tk.StringVar(value="")
        self.reason_view = tk.Text(panels[1], height=3, width=10, wrap="char", bg=CARD, fg=MUTED,
                                   relief="flat", bd=0, font=(self.o.family, 10), state="disabled")
        self.reason_view.pack(fill="x", pady=12)
        row = tk.Frame(panels[1], bg=CARD)
        row.pack(fill="x")
        self.button(row, "↑", lambda: self.move(-1)).pack(side="left")
        self.button(row, "↓", lambda: self.move(1)).pack(side="left", padx=6)
        self.button(row, "移出", self.remove_from_draft).pack(side="left")
        self.button(row, "定稿", self.publish).pack(side="right")
        self.button(panels[1], "从头听这一期", self.play_edition, True).pack(fill="x", pady=(8, 0))
        self.letters = tk.Listbox(panels[2], bg=CARD, fg=INK, relief="flat", bd=0,
                                  selectmode="browse", exportselection=False,
                                  activestyle="none", font=(self.o.family, 10), height=6)
        self.letters.pack(fill="both", expand=True)
        self.letters.bind("<<ListboxSelect>>", lambda _e: self.show_letter())
        self.letter_note = tk.StringVar(value="你可以从左边选一首，留在她的桌角。")
        self.letter_view = tk.Text(panels[2], height=4, width=10, wrap="char", bg=CARD, fg=MUTED,
                                  relief="flat", bd=0, font=(self.o.family, 10), state="disabled")
        self.letter_view.pack(fill="x", pady=12)
        self.write_text(self.letter_view, self.letter_note.get())
        self.button(panels[2], "听这份留歌", self.play_letter).pack(fill="x")
        # 列表承担窗口缩小时的高度变化，操作按钮与说明始终留在可见区域。
        for panel, flexible_row in zip(panels, (2, 3, 2)):
            panel.columnconfigure(0, weight=1)
            panel.rowconfigure(flexible_row, weight=1)
            children = [(widget, widget.pack_info()) for widget in panel.pack_slaves()]
            for widget, _ in children:
                widget.pack_forget()
            for row_number, (widget, options) in enumerate(children):
                if row_number < 2:
                    widget.configure(anchor="w")
                widget.grid(row=row_number, column=0, sticky="nsew" if row_number == flexible_row else "ew",
                            pady=options.get("pady", 0))
        footer = tk.Frame(window, bg=PAPER)
        footer.grid(row=3, column=0, sticky="ew", padx=26, pady=(14, 18))
        self.status = tk.StringVar(value="音乐由你点开时播放。关闭书桌会停止播放。")
        if self.background_error:
            self.status.set(self.background_error)
        self.button(footer, "停止", self.player.stop).pack(side="right")
        self.button(footer, "暂停 / 继续", self.pause).pack(side="right", padx=8)
        tk.Label(footer, textvariable=self.status, bg=PAPER, fg=INK, anchor="w", justify="left",
                 wraplength=560, font=(self.o.family, 10)).pack(side="left", fill="x", expand=True)
        self.refresh()

    def tree(self, parent, columns, titles):
        frame = tk.Frame(parent, bg=CARD)
        frame.pack(fill="both", expand=True)
        widget = ttk.Treeview(frame, columns=columns, show="headings", style="Desk.Treeview",
                              selectmode="browse", height=6)
        for key, title in zip(columns, titles):
            widget.heading(key, text=title)
            widget.column(key, width=130, minwidth=40)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        widget.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        widget.pack(side="left", fill="both", expand=True)
        return widget

    @staticmethod
    def write_text(widget, text):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", text)
        widget.configure(state="disabled")

    def run(self, work, message=""):
        if self.job.busy:
            if self.status:
                self.status.set("正在处理上一步，请稍候。")
            return
        def done(result, error):
            if self.window is None or not self.window.winfo_exists():
                return
            if error:
                self.status.set(str(error))
                return
            self.render(result["state"])
            if result.get("message") or message:
                self.status.set(result.get("message") or message)
        def perform():
            result = work()
            return {"state": self.store.snapshot(), "message": result if isinstance(result, str) else message}
        self.job.submit(perform, done)

    def refresh(self):
        self.run(lambda: None)

    def render(self, state):
        self.state = state
        self.activity.set(state["activity"] if self.store.enabled else "书桌已停用；已有曲目和记录仍保留。可在设置 → 插件中重新开启。")
        self.autonomous.set(state["autonomous"])
        selected = self.library.selection()
        self.library.delete(*self.library.get_children())
        for track in state["tracks"]:
            self.library.insert("", "end", iid=track["id"], values=(track["title"], duration(track["seconds"])))
        if selected and self.library.exists(selected[0]):
            self.library.selection_set(selected)
        self.library_empty.set("先放两首音乐进来。它们会成为第一期的起点。" if len(state["tracks"]) < 2
                               else "%d 首 · 基于曲目信息整理，尚未分析音频" % len(state["tracks"]))
        self.edition_data = ([state["draft"]] if state["draft"] else []) + list(reversed(state["episodes"]))
        # 当前定稿在历史中已有一份，界面只呈现一次。
        seen, editions = set(), []
        for item in self.edition_data:
            if item["id"] not in seen:
                editions.append(item)
                seen.add(item["id"])
        self.edition_data = editions
        self.editions["values"] = [x["title"] + (" · 草稿" if x["status"] == "draft" else " · 成品") for x in editions]
        if editions:
            self.editions.current(0)
        else:
            self.editions.set("还没有歌单")
        self.show_edition()
        self.letters.delete(0, "end")
        self.visible_letters = list(reversed(state["letters"][-30:]))
        names = {t["id"]: t["title"] for t in state["tracks"]}
        for item in self.visible_letters:
            self.letters.insert("end", ("她 → 你  " if item["sender"] == "coco" else "你 → 她  ") + names[item["track_id"]])
        if self.visible_letters:
            self.letters.selection_set(0)
            self.show_letter()

    def show_edition(self):
        self.playlist.delete(*self.playlist.get_children())
        index = self.editions.current()
        edition = self.edition_data[index] if 0 <= index < len(self.edition_data) else None
        self.displayed_ids = list(edition["track_ids"]) if edition else []
        names = {t["id"]: t["title"] for t in self.state["tracks"]}
        for position, key in enumerate(self.displayed_ids):
            self.playlist.insert("", "end", iid=key, values=(f"{position + 1:02}  {names[key]}",))
        self.reason.set(edition["note"] if edition else "有两首音乐后，她会先排一个草稿。你也可以选一首加入这一期。")
        self.write_text(self.reason_view, self.reason.get())

    def show_letter(self):
        selection = self.letters.curselection()
        if selection:
            letter = self.visible_letters[selection[0]]
            self.letter_note.set(letter["note"] or "只留了一首歌，没附上话。")
            self.write_text(self.letter_view, self.letter_note.get())

    def pick(self):
        if self.job.busy:
            self.status.set("正在导入或保存，请稍候。")
            return
        paths = filedialog.askopenfilenames(parent=self.window, title="放入你愿意带来的音乐",
                                           filetypes=[("音乐", "*.mp3 *.wav *.flac *.ogg *.m4a *.aac *.opus")])
        if paths:
            self.status.set("正在读取曲目信息…")
            def work():
                result = self.store.import_files(paths)
                self.store.advance()
                failures = result["failures"]
                return "放入 %d 首，重复 %d 首，失败 %d 首。%s" % (
                    len(result["added"]), result["duplicates"], len(failures),
                    "；".join(x["file"] + "：" + x["error"] for x in failures[:3]))
            self.run(work)

    def selected_track(self):
        selected = self.library.selection()
        if not selected:
            self.status.set("先从左边选一首音乐。")
            return None
        return selected[0]

    def leave(self):
        key = self.selected_track()
        if key is None:
            return
        note = simpledialog.askstring("留在她的桌角", "想附上一句话吗？也可以留空。", parent=self.window)
        if note is not None:
            self.run(lambda: self.store.leave(key, note), "已经留在她的桌角。")

    def add_to_draft(self):
        key = self.selected_track()
        if key is None:
            return
        draft = self.state["draft"]
        ids = list(draft["track_ids"]) if draft else []
        if key in ids:
            self.status.set("这首已经在这一期里。")
            return
        ids.append(key)
        revision = self.state["revision"]
        self.run(lambda: self.store.arrange(ids, draft["title"] if draft else "一起留的一期",
                                            "这一版也放进了你选的歌。", revision), "已保存新的草稿。")

    def move(self, step):
        selected = self.playlist.selection()
        if not selected or not self.displayed_ids:
            self.status.set("先选中歌单里的一首。")
            return
        draft = self.state["draft"]
        index = self.editions.current()
        if not draft or index < 0 or self.edition_data[index]["id"] != draft["id"]:
            self.status.set("旧歌单保留原来的顺序，请选择当前这一期。")
            return
        ids = list(self.displayed_ids)
        old = ids.index(selected[0])
        new = old + step
        if not 0 <= new < len(ids):
            return
        ids[old], ids[new] = ids[new], ids[old]
        revision = self.state["revision"]
        self.run(lambda: self.store.arrange(ids, draft["title"], "你调整了这一版的顺序，先把它留下。", revision),
                 "顺序已保存；先前的成品仍在。")

    def publish(self):
        if self.state:
            index = self.editions.current()
            draft = self.state["draft"]
            if not draft or index < 0 or self.edition_data[index]["id"] != draft["id"]:
                self.status.set("请先选择当前草稿，再定稿。")
                return
            revision = self.state["revision"]
            self.run(lambda: self.store.publish(revision), "这一期已保存为成品。")

    def remove_from_draft(self):
        selected = self.playlist.selection()
        if not selected or not self.state:
            self.status.set("先选中歌单里的一首。")
            return
        draft = self.state["draft"]
        index = self.editions.current()
        if not draft or index < 0 or self.edition_data[index]["id"] != draft["id"]:
            self.status.set("旧歌单保留原样，请选择当前这一期。")
            return
        ids = [key for key in draft["track_ids"] if key != selected[0]]
        if not ids:
            self.status.set("一期至少保留一首；可以先加入另一首再移出。")
            return
        revision = self.state["revision"]
        self.run(lambda: self.store.arrange(ids, draft["title"], "这一版先把这些留下。", revision),
                 "已从当前草稿移出，桌上的曲目和旧成品仍保留。")

    def toggle_auto(self):
        value = self.autonomous.get()
        if self.job.busy:
            self.autonomous.set(self.state["autonomous"] if self.state else True)
        self.run(lambda: self.store.set_autonomous(value), "自动整理已开启。" if value else "先保持现在的样子，自动整理已暂停。")

    def play(self, ids):
        try:
            self.player.play(self.store.playback_tracks(ids))
            self.status.set("正在准备播放…")
        except (OSError, ValueError) as exc:
            self.status.set(str(exc))

    def play_selected(self):
        key = self.selected_track()
        if key:
            self.play([key])

    def pause(self):
        if self.player.active:
            self.player.pause()
            self.status.set("音乐已暂停。" if self.player.paused.is_set() else "继续播放。")

    def play_edition(self):
        self.play(self.displayed_ids)

    def play_letter(self):
        selected = self.letters.curselection()
        if selected:
            self.play([self.visible_letters[selected[0]]["track_id"]])

    def handle(self, event):
        if event.get("type") == "desk_background_error":
            self.background_error = "后台整理遇到读写错误，已暂停；已有记录保留。请重启 Coco 后重试。"
            if self.status:
                self.status.set(self.background_error)
            return
        if event.get("type") == "desk_playback" and event.get("generation") == self.player.generation and self.status:
            state = event.get("state")
            self.status.set("正在播放 · " + event.get("title", "") if state == "playing" else
                            event.get("message", "播放已停止。") if state == "error" else "播放已结束。")
        elif event.get("type") in ("desk_changed", "done") and self.window is not None and self.window.winfo_exists():
            if self.window.state() != "withdrawn" and not self.job.busy:
                self.refresh()

    def hide(self):
        self.player.stop()
        if self.window is not None and self.window.winfo_exists():
            self.window.withdraw()

    def close(self):
        self.player.stop()
        self.job.close()
        if self.window is not None and self.window.winfo_exists():
            self.window.destroy()
        self.window = None
