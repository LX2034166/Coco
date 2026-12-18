"""Coco 设置中的性格、情感与默契、决策偏好和期望角色（v2.0 + 本地版支持）。"""
import math
import queue
import threading
import tkinter as tk
from tkinter import ttk

from .engine import OWNER
from .logsetup import redact
from .phase1_ui import ACCENT, BG, DIM, FG, PANEL
from .portrait_adapter import chart_snapshot, set_learning
from .preferences import read_settings

ALL = "全部场景"
STATES = {
    "explicit": "本人明确", "repeated": "跨场合支持", "evolving": "近期趋稳",
    "inferred": "语境推断", "temp": "仅当前会话与当天",
    "candidate": "待验证", "mixed": "证据有分歧", "game": "游戏内线索",
}
FILLED = {"explicit", "repeated", "evolving", "inferred", "temp"}
LINE = "#3b4758"
SELECTED = "#223141"
WARM = "#e9b17e"
FONT = "Microsoft YaHei UI"
RINGS = {-1: 0.32, 0: 0.66, 1: 1.0}
COVERAGE_RINGS = {1: 0.57, 2: 1.0}
TRAIT_LEGEND = "内圈  一类场景有线索　 外圈  两类及以上　 空轴  待观察"
PREFERENCE_LEGEND = "● 可用（含推断/趋稳）  ○ 待验证或游戏线索  × 分歧  空轴 待观察"


class PortraitChart:
    def __init__(self, phase, page):
        self.phase = phase
        self.page = page
        self.data = {}
        self.group = tk.StringVar(page, "personality")
        self.scope = tk.StringVar(page, ALL)
        self.notice = tk.StringVar(page)
        self.index = 0
        self.learning_status = False
        self.refresh_job = None
        page.configure(bg=BG)
        page.bind("<Map>", self.page_mapped, add="+")
        page.bind("<Destroy>", self.page_destroyed, add="+")

        controls = tk.Frame(page, bg=BG)
        controls.pack(fill="x", padx=12, pady=(12, 8))
        for key, label in (
            ("personality", "我的性格"),
            ("affective", "情感与默契"),
            ("user", "我的决策偏好"),
            ("companion", "我希望 Coco 怎样相处"),
        ):
            tk.Radiobutton(
                controls, text=label, value=key, variable=self.group, command=self.change_group,
                indicatoron=False, bg=PANEL, fg=FG, selectcolor=SELECTED, activebackground=SELECTED,
                activeforeground=FG, relief="flat", borderwidth=0, padx=10, pady=6,
                font=(FONT, 9),
            ).pack(side="left", padx=(0, 6))
        self.refresh_button = phase.button(controls, "刷新", self.refresh)
        self.refresh_button.pack(side="right")
        self.scopes = ttk.Combobox(controls, state="readonly", textvariable=self.scope, width=12)
        self.scopes.pack(side="right")
        self.scopes.bind("<<ComboboxSelected>>", lambda event: self.draw())
        tk.Label(controls, text="场景", bg=BG, fg=DIM, font=(FONT, 9)).pack(side="right", padx=8)

        learning_row = tk.Frame(page, bg=BG)
        learning_row.pack(fill="x", padx=12, pady=(0, 8))
        self.learning_button = phase.button(learning_row, "开启自然学习", self.toggle_learning)
        self.learning_button.configure(state="disabled")
        self.learning_button.pack(side="left")
        self.rel_var = tk.StringVar(page, "用当前模型理解日常对话、情绪节奏与相处边界，线索保存在本机。")
        tk.Label(learning_row, textvariable=self.rel_var, bg=BG, fg=DIM, font=(FONT, 9)).pack(side="left", padx=8)

        main = tk.Frame(page, bg=BG)
        main.pack(fill="both", expand=True, padx=12)
        main.columnconfigure(0, weight=3, uniform="portrait-column")
        main.columnconfigure(1, weight=2, uniform="portrait-column")
        main.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(main, bg=PANEL, highlightthickness=0, width=1, height=1,
                                takefocus=True, cursor="hand2")
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.canvas.bind("<Configure>", lambda event: self.draw())
        self.canvas.bind("<Button-1>", self.click_axis)
        self.canvas.bind("<Left>", lambda event: self.move_selection(-1))
        self.canvas.bind("<Right>", lambda event: self.move_selection(1))

        detail = tk.Frame(main, bg=BG)
        detail.grid(row=0, column=1, sticky="nsew", padx=(16, 0))
        self.detail_title = tk.Label(detail, text="线索", bg=BG, fg=FG, anchor="w", justify="left",
                                     font=(FONT, 11, "bold"))
        self.detail_title.pack(fill="x", pady=(8, 8))
        detail.bind("<Configure>", lambda event: self.detail_title.configure(wraplength=max(1, event.width)))
        body = tk.Frame(detail, bg=BG)
        body.pack(fill="both", expand=True)
        self.details = tk.Text(body, width=1, height=1, wrap="word", state="disabled", relief="flat",
                               bg=BG, fg=DIM, font=(FONT, 9), padx=0, pady=3)
        self.details.tag_configure("direction", foreground=FG, spacing3=5)
        self.details.tag_configure("evidence", spacing1=10, foreground=ACCENT)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.details.yview)
        self.details.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.details.pack(side="left", fill="both", expand=True)
        footer = tk.Frame(page, bg=BG)
        footer.pack(fill="x", padx=12, pady=8)
        self.legend = tk.StringVar(page, TRAIT_LEGEND)
        tk.Label(footer, textvariable=self.legend, bg=BG, fg=DIM, font=(FONT, 9)).pack(side="left")
        tk.Label(footer, textvariable=self.notice, bg=BG, fg=DIM, font=(FONT, 9)).pack(side="right")

    def page_mapped(self, event):
        if event.widget is self.page:
            self.refresh()

    def page_destroyed(self, event):
        if event.widget is self.page and self.refresh_job is not None:
            self.page.after_cancel(self.refresh_job)
            self.refresh_job = None

    def toggle_learning(self):
        self.refresh(change_learning=not self.learning_status)

    def refresh(self, *, change_learning=None):
        if str(self.refresh_button.cget("state")) == "disabled":
            return
        engine = self.phase.engine
        current = engine.session or {}
        session = {"id": current.get("id"), "user_id": current.get("user_id", OWNER["id"])}
        state_dir = engine.state_dir
        preferences = engine.preferences.path
        result = queue.Queue(maxsize=1)
        self.notice.set("正在读取本机画像")
        self.refresh_button.configure(state="disabled")
        self.learning_button.configure(state="disabled")

        def read():
            settings = read_settings(preferences)
            disabled = not (settings.get("learning_enabled", True) and settings.get("jianji_portrait_enabled", False))
            changed = True
            if change_learning is not None and not disabled:
                changed = bool(set_learning(state_dir, session, change_learning).get("local_reply"))
            result.put((chart_snapshot(state_dir, session), disabled, changed))

        threading.Thread(target=read, name="jianji-chart", daemon=True).start()
        self.refresh_job = self.page.after(40, self.finish_refresh, result, 100)

    def finish_refresh(self, result, remaining):
        self.refresh_job = None
        try:
            data, disabled, changed = result.get_nowait()
        except queue.Empty:
            if remaining:
                self.refresh_job = self.page.after(40, self.finish_refresh, result, remaining - 1)
                return
            data, disabled, changed = {}, False, False
        self.data = data
        self.learning_status = bool(data.get("learning_enabled"))
        self.learning_button.configure(
            text="暂停自然学习" if self.learning_status else "开启自然学习",
            state="normal" if data and not disabled else "disabled",
        )
        self.refresh_button.configure(state="normal")
        rel = data.get("relationship") or {}
        if rel.get("stage_label"):
            trust = int(round(float(rel.get("trust_score", 0.15)) * 100))
            anchors_count = len(data.get("anchors") or [])
            self.rel_var.set(f"关系阶段：{rel['stage_label']}（信任度 {trust}% · 互动 {rel.get('turns', 0)} 轮 · 生活锚点 {anchors_count} 条）")
        self.notice.set("宿主学习已暂停" if data and disabled else "" if data and changed else "画像暂不可用 · 可重试")
        self.change_group()

    def axes(self):
        if self.group.get() == "personality":
            return [(axis["axis"], axis["label"], axis["facet"], "")
                    for axis in self.data.get("personality", {}).get("axes", [])]
        return self.data.get("axes", {}).get(self.group.get(), [])

    def change_group(self):
        group = self.group.get()
        if group == "personality":
            character = self.data.get("personality", {})
            rows = [row for axis in character.get("axes", []) for row in axis["evidence"]]
            rows += character.get("relationship", []) + character.get("conditional", [])
            scenes = {row["scene"] for row in rows}
            scenes.update(scene for axis in character.get("axes", []) for scene in axis["scenes"])
        else:
            scenes = {entry["scope"] for entry in self.data.get(group, [])}
        scopes = [ALL, *sorted(scenes)]
        self.scopes.configure(values=scopes)
        if self.scope.get() not in scopes:
            self.scope.set(ALL)
        self.draw()

    def click_axis(self, event):
        axes = self.axes()
        if not axes:
            return
        dx = event.x - self.canvas.winfo_width() / 2
        dy = self.canvas.winfo_height() / 2 - event.y
        if math.hypot(dx, dy) < 10:
            return
        self.canvas.focus_set()
        index = round(math.atan2(dx, dy) * len(axes) / math.tau) % len(axes)
        self.select(index)

    def move_selection(self, delta):
        if self.axes():
            self.select((self.index + delta) % len(self.axes()))

    def select(self, index):
        if 0 <= index < len(self.axes()):
            self.index = index
            self.draw()

    def draw(self):
        self.canvas.delete("all")
        group = self.group.get()
        chosen_scope = self.scope.get()
        axes = self.axes()
        if self.index >= len(axes):
            self.index = 0
        self.legend.set(TRAIT_LEGEND if group == "personality" else PREFERENCE_LEGEND)
        if group == "personality":
            self.draw_personality(axes, chosen_scope)
            return
        entries = [entry for entry in self.data.get(group, []) if chosen_scope in (ALL, entry["scope"])]
        observations = [[entry for entry in entries if entry["axis"] == axis] for axis, *_ in axes]
        if axes:
            self.draw_radar(axes, observations, ACCENT if group == "user" else WARM)
        self.draw_evidence(axes, observations, entries)

    def draw_radar(self, axes, observations, accent, coverage=None):
        ink = self.canvas
        width, height = ink.winfo_width(), ink.winfo_height()
        if min(width, height) < 120:
            return
        cx, cy = width / 2, height / 2
        label_width = min(123, max(53, (width - 130) // 4))
        radius = min((width - 2 * label_width - 32) / 2, (height - 88) / 2, 205)
        if radius < 22:
            return
        angles = [math.tau * index / len(axes) for index in range(len(axes))]

        def point(index, distance):
            angle = angles[index]
            return cx + math.sin(angle) * distance, cy - math.cos(angle) * distance

        rings = RINGS if coverage is None else COVERAGE_RINGS
        for fraction in rings.values():
            ring = [coordinate for index in range(len(axes)) for coordinate in point(index, radius * fraction)]
            ink.create_polygon(*ring, fill="", outline=LINE, tags=("radar-grid",))

        scopes = ({entry["scope"] for seen in observations for entry in seen} if coverage is None else ())
        if len(scopes) == 1:
            vertices = [
                point(index, radius * RINGS[seen[0]["direction"]])
                if len(seen) == 1 and seen[0]["direction"] and seen[0]["status"] in FILLED else None
                for index, seen in enumerate(observations)
            ]
            for start, end in zip(vertices, vertices[1:] + vertices[:1]):
                if start is not None and end is not None:
                    ink.create_line(*start, *end, fill=accent, width=2, tags=("profile-edge",))

        for index, (axis, label, left, right) in enumerate(axes):
            selected = index == self.index
            x, y = point(index, radius)
            ink.create_line(cx, cy, x, y, fill=accent if selected else LINE, width=2 if selected else 1)
            label_x, label_y = point(index, radius + 14)
            sine = math.sin(angles[index])
            anchor = "s" if abs(sine) < 0.1 else "w" if sine > 0 else "e"
            ink.create_text(label_x, label_y, text=label, anchor=anchor, width=label_width,
                            justify="center", fill=accent if selected else FG if observations[index] else DIM,
                            font=(FONT, 9, "bold" if selected else "normal"), tags=(f"label-{axis}",))
            if coverage is not None:
                count = coverage[index]
                if count:
                    x, y = point(index, radius * COVERAGE_RINGS[count])
                    ink.create_oval(x - 5, y - 5, x + 5, y + 5, fill=accent, outline=BG, width=2,
                                    tags=(f"coverage-{axis}-{count}",))
                continue
            markers = {}
            for item in observations[index]:
                markers.setdefault(item["direction"], set()).add(item["status"])
            for direction, states in markers.items():
                x, y = point(index, radius * RINGS[direction])
                tag = f"marker-{axis}-{direction}"
                if direction == 0:
                    ink.create_line(x - 4, y - 4, x + 4, y + 4, fill=accent, width=2, tags=(tag,))
                    ink.create_line(x - 4, y + 4, x + 4, y - 4, fill=accent, width=2, tags=(tag,))
                else:
                    fill = accent if states & FILLED else PANEL
                    ink.create_oval(x - 4.5, y - 4.5, x + 4.5, y + 4.5, fill=fill, outline=accent,
                                    width=2, tags=(tag,))

    def draw_personality(self, axes, scope):
        character = self.data.get("personality", {})
        dimensions = character.get("axes", [])
        observations = [[row for row in spec["evidence"] if scope in (ALL, row["scene"])]
                        for spec in dimensions]
        coverage = [spec["coverage"] if scope == ALL else int(scope in spec["scenes"])
                    for spec in dimensions]
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        if not axes:
            self.detail_title.configure(text="性格线索")
            self.details.configure(state="disabled")
            return
        self.draw_radar(axes, observations, ACCENT, coverage=coverage)
        _, title, facet, _ = axes[self.index]
        self.detail_title.configure(text=title)
        self.details.insert("end", facet + "\n", "direction")
        if coverage[self.index]:
            scenes = dimensions[self.index]["scenes"] if scope == ALL else [scope]
            self.details.insert("end", "有线索的场景  " + "、".join(scenes) + "\n")
        else:
            self.details.insert("end", "这条轴仍待观察。\n")
        for row in observations[self.index]:
            self.insert_character_clue(row)
        conditional = [row for row in character.get("conditional", []) if scope in (ALL, row["scene"])]
        if conditional:
            self.details.insert("end", "\n情境与取舍\n", "direction")
            for row in conditional[:12]:
                self.insert_character_clue(row)
        relationship = [row for row in character.get("relationship", []) if scope in (ALL, row["scene"])]
        if relationship:
            self.details.insert("end", "我的关系需求\n", "evidence")
            for row in relationship:
                self.details.insert("end", redact(row["quote"]) + "\n")
        self.details.insert("end", "\n在主对话发送「综合性格画像」或「画像推演」看解读。"
                            "使用「撤回性格线索 编号」移除指定记录。")
        self.details.configure(state="disabled")

    def insert_character_clue(self, row):
        source = "假设 · 仅供参考" if row["source"] == "假设" else row["source"]
        origin = " · 自然对话" if row.get("automatic") else ""
        self.details.insert("end", f"#{row['id']} · {row['scene']} · {source}{origin}\n", "evidence")
        self.details.insert("end", redact(row["quote"]) + "\n")

    def draw_evidence(self, axes, observations, entries):
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        group = self.group.get()
        if axes:
            _, title, inside, outside = axes[self.index]
            self.details.insert("end", f"内圈  {inside}\n外圈  {outside}\n", "direction")
            notes = observations[self.index]
        else:
            title, notes = "线索", []
        if group == "companion":
            notes = notes + [entry for entry in entries if entry["axis"] == "agreement"]
        self.detail_title.configure(text=title)
        if notes:
            for entry in notes:
                kind = "相处约定 · " if entry["axis"] == "agreement" else ""
                st = STATES.get(entry["status"], entry["status"])
                conf = f" · 置信度 {int(round(entry['confidence'] * 100))}%" if entry.get("confidence") is not None and entry["status"] in ("inferred", "evolving") else ""
                self.details.insert("end", f"{kind}{entry['scope']} · {st}{conf}\n", "evidence")
                for quote in entry["evidence"]:
                    self.details.insert("end", redact(quote) + "\n")
        elif axes:
            self.details.insert("end", "\n这个维度在所选场景还没有留下线索。\n")
        elif self.data:
            self.details.insert("end", "暂无可显示的画像维度。\n")

        if group == "affective":
            boundaries = self.data.get("boundaries") or []
            if boundaries:
                self.details.insert("end", "\n相处约定与硬边界（最高优先级）\n", "direction")
                for b in boundaries[:8]:
                    self.details.insert("end", f"{b['scope']} · {STATES.get(b['status'], b['status'])}\n", "evidence")
                    self.details.insert("end", redact(b["evidence"][0]) + "\n")
            anchors = self.data.get("anchors") or []
            if anchors:
                self.details.insert("end", "\n近期生活锚点\n", "direction")
                for a in anchors[:8]:
                    tag = "待自然回访" if a.get("status") == "followup_due" else "近期关注"
                    due = f" · {a['due_day']}" if a.get("due_day") else ""
                    self.details.insert("end", f"[{tag}] {a['subject']}{due}\n", "evidence")
                    self.details.insert("end", redact(a["detail"]) + "\n")
            self.details.insert("end", "\n提示：可在对话中用「记录相处约定 场景｜内容」「查看生活锚点」「开启无痕画像」管理。")
        self.details.configure(state="disabled")
