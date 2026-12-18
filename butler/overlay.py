"""全屏覆盖层：热键唤出，输入指令，流式显示结果。

只用 tkinter（Python 自带）。窗口无边框、置顶、半透明，看起来像系统自带的
命令面板，而不是浏览器页面。

快捷键可以在界面里直接改：按 Ctrl+,（或点右上角齿轮），再按一次新组合键即可，
不需要重启，也不需要手改 JSON。
"""
from __future__ import annotations

import json
import queue
import re
import threading
import time
from datetime import datetime
from pathlib import Path
import tkinter as tk
import tkinter.font as tkfont
from tkinter import ttk

from .keyfmt import pretty_combo
from .paths import ROOT
from .engine import split_reply_line
from .logsetup import get_logger

log = get_logger("overlay")

BG = "#0a0c0f"
PANEL = "#12161c"
CARD = "#171d25"
FG = "#e6e9ee"
DIM = "#7d8794"
ACCENT = "#6cb6ff"
OK = "#3ddc84"
ERR = "#ff6b6b"
TOOL = "#c9a3ff"

FONT_CANDIDATES = ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "TkDefaultFont")

# 念之前先剔掉表情符号：TTS 会把它们读成"笑脸""勾"之类的噪音
_EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"   # 各类 emoji、图形符号
    "\U00002600-\U000027BF"   # 杂项符号、装饰符号（✓ ✗ 等）
    "\U00002190-\U000021FF"   # 箭头
    "\U00002B00-\U00002BFF"   # 额外符号
    "\U0000FE00-\U0000FE0F"   # 变体选择符
    "\U0000200D"              # 零宽连接符
    "\U000020E3"              # 组合键盘帽
    "\U00003030"              # 日语便利贴
    "]+"
)


def speech_text(text: str) -> str:
    """只给 TTS 用的文本：去掉表情和多余空白，屏幕上的文字不受影响。"""
    cleaned = _EMOJI_RE.sub("", text)
    cleaned = re.sub(r"[ \t]+", " ", cleaned)
    cleaned = re.sub(r"\n{2,}", "\n", cleaned)
    return cleaned.strip()


_MODIFIER_KEYSYMS = {
    "Control_L", "Control_R", "Alt_L", "Alt_R", "Shift_L", "Shift_R",
    "Super_L", "Super_R", "Win_L", "Win_R", "Caps_Lock", "Num_Lock",
}


def _pick_font(root: tk.Tk) -> str:
    try:
        available = set(tkfont.families(root))
    except Exception:  # noqa: BLE001
        available = set()
    for name in FONT_CANDIDATES:
        if name in available:
            return name
    return "Segoe UI"


def monitor_rect_at_cursor() -> tuple[int, int, int, int]:
    """光标所在那块屏的 (left, top, width, height)。

    多显示器时面板要出现在你正在看的那块屏，而不是永远铺主屏。
    失败（接口不可用）返回 (0,0,0,0)，调用方退回主屏尺寸。
    """
    try:
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD),
                        ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.windll.user32
        point = wintypes.POINT()
        if not user32.GetCursorPos(ctypes.byref(point)):
            return 0, 0, 0, 0
        handle = user32.MonitorFromPoint(point, 2)      # MONITOR_DEFAULTTONEAREST
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not handle or not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            return 0, 0, 0, 0
        rect = info.rcMonitor
        return (int(rect.left), int(rect.top),
                int(rect.right - rect.left), int(rect.bottom - rect.top))
    except Exception:  # noqa: BLE001
        return 0, 0, 0, 0


def human_ago(mtime: float) -> str:
    """'3 小时前' 这种粗粒度时间，够用就行。"""
    delta = max(0.0, time.time() - float(mtime or 0))
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return "%d 分钟前" % (delta // 60)
    if delta < 86400:
        return "%d 小时前" % (delta // 3600)
    return "%d 天前" % (delta // 86400)


def parse_ask_input(text: str, options: list, multi_select: bool = False):
    """把用户在输入框里敲的东西，变成 ask_user_question 的答案。

    "2"        -> 第 2 个选项的 label
    "1,3"      -> [label1, label3]（多选）
    "随便吧"    -> 原样当作自由回答
    看不懂（比如只有 3 个选项却输入 "9"）返回 None。
    """
    text = (text or "").strip()
    if not text:
        return None
    if not options:
        return text

    picked: list = []
    for part in re.split(r"[,，、\s]+", text):
        if not part:
            continue
        if part.isdigit():
            index = int(part) - 1
            if not 0 <= index < len(options):
                return None
            label = str((options[index] or {}).get("label") or "").strip()
            picked.append(label or part)
        else:
            picked.append(part)
    if not picked:
        return None
    return picked if multi_select else picked[0]


DEFAULT_KEYS = {
    "selection": "ctrl+alt+s",  # 全局：复制当前选区，预览后选择处理方式
    "toggle": "f11",          # 全局：唤出 / 收起
    "voice": "f2",            # 全局：语音输入
    "stop_speech": "ctrl+alt+f9",  # 全局：只停止朗读
    "emergency_stop": "ctrl+alt+f12",  # 全局：停止电脑操作和当前任务
    "hold_toggle": "f9",          # 全局：开关「等我说完」
    "hold_finish": "enter",       # 面板内：暂存结束，统一回复
    "history": "ctrl+shift+h",  # 面板内：历史会话（不能用 Alt+H，Tk 收不到）
    "abort": "ctrl+period",   # 面板内：中断当前轮
    "new": "ctrl+n",          # 面板内：新会话
    "clear": "ctrl+l",        # 面板内：清屏
    "quit": "ctrl+q",         # 面板内：退出
}

ACTION_LABELS = {
    "toggle": "唤出 / 收起",
    "voice": "语音输入",
    "stop_speech": "停止朗读",
    "emergency_stop": "停止电脑操作",
    "selection": "处理选中文字",
    "history": "历史会话",
    "abort": "中断当前轮",
    "new": "新会话",
    "clear": "清屏",
    "quit": "退出",
    "hold_toggle": "等我说完",
    "hold_finish": "发完了，回复",
}

_KEY_ALIASES = {
    ".": "period", ",": "comma", "/": "slash", ";": "semicolon", "'": "apostrophe",
    "[": "bracketleft", "]": "bracketright", "\\": "backslash", "-": "minus",
    "=": "equal", "`": "grave", "enter": "return", "esc": "escape",
}

# 修饰键统一顺序。不统一的话 "shift+ctrl+h" 和 "ctrl+shift+h" 会被当成两个键，
# 手改配置时写反顺序就永远匹配不上（2026-10-23 修）。
_MOD_ORDER = ("ctrl", "alt", "shift", "win")

# Windows 的 Tk 用 0x20000 表示 Alt（tkInt.h 的 ALT_MASK）。
# 0x0008 是 X11 的 Mod1，在 Windows 上普通按键的 state 里也带着它——
# 以前把 0x8 当 Alt，结果输入框里打个 h 就被判成 Alt+H 弹历史面板、
# 打个 q 直接退出。这里只认 0x20000。
_CTRL_MASK = 0x0004
_ALT_MASK = 0x20000
_SHIFT_MASK = 0x0001

# 打开「快捷键设置」用的固定组合键，任何动作都不许占它，否则面板再也打不开
SETTINGS_COMBO = "ctrl+comma"


def _canonical(mods, key: str) -> str:
    """修饰键按固定顺序排好，再拼上主键。"""
    picked = [m for m in _MOD_ORDER if m in mods]
    return "+".join(picked + [key])


def is_modifier_keysym(keysym: str) -> bool:
    return keysym in _MODIFIER_KEYSYMS


def normalize_binding(text: str) -> str:
    """统一成 'ctrl+alt+f5' 这种形式，方便比较。"""
    parts = [p.strip().lower() for p in (text or "").split("+") if p.strip()]
    if not parts:
        return ""
    key = _KEY_ALIASES.get(parts[-1], parts[-1])
    return _canonical(parts[:-1], key)


def event_binding(event) -> str:
    """把 tkinter 事件转成和 normalize_binding 同格式的字符串。"""
    key = _KEY_ALIASES.get(event.keysym.lower(), event.keysym.lower())
    state = int(event.state)
    mods = []
    if state & _CTRL_MASK:
        mods.append("ctrl")
    if state & _ALT_MASK:
        mods.append("alt")
    if state & _SHIFT_MASK:
        mods.append("shift")
    return _canonical(mods, key)


def binding_allowed(combo: str, panel: bool = True) -> bool:
    """这个组合键能不能绑给某个动作。

    panel=True（面板内动作）：必须带 Ctrl。Windows 的 tkinter 根本不把
    Alt+键送进 <KeyPress>（2026-10-23 实测：Alt+逗号 / Alt+Q / Alt+F2 /
    Alt+句点 / Alt+斜杠 / Alt+空格 一个事件都收不到，Ctrl 组合正常），
    绑成 Alt 等于这个动作不存在。

    panel=False（全局热键，走 RegisterHotKey）：允许 Ctrl / Alt / Win，
    也允许单个 F1–F24。
    """
    parts = [p for p in (combo or "").split("+") if p]
    if not parts:
        return False
    key, mods = parts[-1], parts[:-1]
    if key in ("escape", "esc", "return", "enter"):
        return False                    # Esc/Enter 留着收起和执行
    if panel:
        return "ctrl" in mods
    if key.startswith("f") and key[1:].isdigit():
        return True
    return any(m in ("ctrl", "alt", "win") for m in mods)



class Overlay:
    def __init__(self, engine, events: "queue.Queue[dict]", commands: "queue.Queue[str]",
                 settings: dict, hotkey_api=None, tray_api=None, voice_settings=None, plugin_settings=None, mobile_settings=None):
        self.engine = engine
        from .held_messages import HeldMessages
        self.held = HeldMessages(engine.daily.path)
        self.events = events
        self.commands = commands
        self.settings = settings or {}
        self._compact = self.interaction_options()["compact"]
        self._phase_status = "思考中"
        self._last_result = "待命"
        self._draft_signature = None
        self._draft_check_at = 0.0
        from .ui_jobs import LatestJob
        self._draft_job = LatestJob(events, "draft-save")
        self._closing = False
        self._quit_pending = False
        self.hotkey_api = hotkey_api
        self.tray_api = tray_api
        self.voice_settings = voice_settings or {}
        from .plugins import PluginManager
        self.plugins = PluginManager(events, plugin_settings, desk=getattr(self.engine, "desk", None))
        from .mobile import MobileBridge, MobileService
        self.mobile_settings = mobile_settings or {}
        self.mobile_bridge = MobileBridge(commands)
        from .mobile_media import MobileMedia
        from .mobile_sessions import MobileSessions
        self.mobile_sessions = MobileSessions(self.engine)
        self._mobile_session_id = None
        self.mobile_service = MobileService(self.mobile_bridge, self.plugins.recorder.output_dir,
                                             public_url=self.mobile_settings.get("public_url", ""),
                                             media=MobileMedia(lambda: dict(self.voice_settings, rate=int(self.voice_settings.get("rate", 0)) + self.interaction_options()["voice_rate"])))
        self._mobile_status_var = None
        self._mobile_url_var = None
        self._mobile_code_var = None
        self._mobile_configuring = False
        self._plugin_vars = {}
        self._plugin_status_var = None
        self._voice_setting_var = None
        self._recording = False
        self._voice_cancel = threading.Event()
        self._voice_generation = 0
        self._speech_remaining = ""
        self._last_spoken = ""
        self._last_voice_ts = 0.0     # 语音热键防抖
        self._speak_gen = 0           # 朗读代次：变了就说明该停了
        self._speaking = False
        self._speak_reply = False
        self._reply_buf = ""
        self.busy = False
        self._cur = None
        self._turn_seq = 0
        self._held_marks = []         # 聊天区里暂存消息的 (start, end) 标记，取回时据此撤回
        self._held_seq = 0
        self._proc_tag = None
        self._proc_start = None
        self._tool_count = 0
        self._last_time_day = ""      # 聊天区上一条时间行的日期：同一天只显示时分
        self._msg_seq = 0             # 聊天区消息编号，右键「回复这条」按它定位
        self._msg_meta = {}           # msg tag -> {"role": user/assistant, "time": 显示用时间}
        self._msg_tag = None          # 本轮助手消息 tag：流式各段共用一个
        self._turn_time_shown = False  # 本轮助手时间行只画一次
        self._reply_target = None     # 待回复的上文 (time_text, snippet, role)
        self._stream_rest = ""
        self._stream_tag = "assistant"
        self._stream_step = 2
        self._stream_delay = 24
        self._stream_job = None
        self._input_ready = True      # 开屏交接期间先关掉输入，避免空格漏进输入框
        self._last_touch = time.time()
        self._auto_hide_after = float(self.settings.get("auto_hide_seconds", 120))
        self._welcome_hide_at = 0.0
        self._thinking_tick = 0
        self._thinking_job = None
        self._capturing = False
        self._skip_next = False
        self._settings_win = None
        self._capture_action = None
        self._row_vars = {}
        self._selfcheck_text = None
        self._selfcheck_btn = None
        self._selfcheck_running = False
        self._selfcheck_rows: list = []
        self._ask_pending = None     # 正在等用户回答的提问（见 ask_questions）
        self._history_win = None     # 历史会话面板
        self.tray_ok = None          # app 把托盘创建结果塞进来，供自检显示
        self._keys = self._load_keys()
        self._key_notes = self._sanitize_keys()   # 修掉会失灵 / 会误触的键位
        if self._key_notes:
            self._save_keys()                     # 顺手把 config.json 里的坏键位纠正掉
        self._rebuild_keymap()

        # 把"能问用户"这件事接给引擎；引擎线程会回调 ask_questions
        try:
            self.engine.set_ask_handler(self.ask_questions)
        except AttributeError:
            pass

        self.root = tk.Tk()
        self.root.withdraw()
        icon = ROOT / "assets" / "coco.ico"
        if icon.exists():
            try:
                self.root.iconbitmap(default=str(icon))
            except tk.TclError:
                pass
        self.root.overrideredirect(True)
        self.root.configure(bg=BG)
        self.root.attributes("-topmost", True)
        try:
            self.root.attributes("-alpha", float(self.settings.get("alpha", 0.97)))
        except tk.TclError:
            pass

        self.family = _pick_font(self.root)
        self._size = int(self.settings.get("font_size", 18))
        self._build()
        self._bind()
        self._fit_screen()
        self._refresh_key_hint()
        from .workspace_ui import WorkspaceUI
        self.workspace = WorkspaceUI(self)
        self.phase1 = None
        from .knowledge import KnowledgeStore
        if isinstance(getattr(self.engine, "knowledge", None), KnowledgeStore):
            from .phase1_ui import Phase1UI
            self.phase1 = Phase1UI(self)
        self.phase2 = None
        if self.phase1 is not None:
            from .phase2_ui import Phase2UI
            self.phase2 = Phase2UI(self)

    def interaction_settings_path(self):
        candidate = getattr(getattr(self.engine, "preferences", None), "path", None)
        return candidate if isinstance(candidate, (str, Path)) else ROOT / "settings.json"

    def interaction_options(self):
        from .interaction import options
        return options(self.interaction_settings_path())

    def _save_draft(self):
        if self._draft_job.busy:
            raise ValueError("草稿正在保存，请稍后再取回暂存消息")
        from .interaction import InteractionStore
        store = getattr(self.engine, "interaction", None)
        if not isinstance(store, InteractionStore):
            return
        text = self._ask_pending.get("draft", "") if self._ask_pending is not None else self.entry.get()
        paths = [str(p) for p in self.workspace.paths]
        signature = (text, tuple(paths), self.workspace.text_only_next)
        if signature != self._draft_signature:
            store.save_draft(text, paths, self.workspace.text_only_next)
            self._draft_signature = signature

    def _schedule_draft(self, done=None):
        """只在 Tk 线程取控件值，数据库写入串行放到后台。"""
        from .interaction import InteractionStore
        store = getattr(self.engine, "interaction", None)
        if not isinstance(store, InteractionStore):
            if done:
                done(None, None)
            return
        text = self._ask_pending.get("draft", "") if self._ask_pending is not None else self.entry.get()
        paths = tuple(str(p) for p in self.workspace.paths)
        text_only = self.workspace.text_only_next
        signature = (text, paths, text_only)
        if done is None and signature == self._draft_signature:
            return
        self._draft_signature = signature

        def saved(result, error):
            if error is not None:
                self._draft_signature = None
            if done:
                done(result, error)

        self._draft_job.submit(lambda: store.save_draft(text, paths, text_only), saved)

    def _restore_draft(self):
        from .interaction import InteractionStore
        store = getattr(self.engine, "interaction", None)
        if isinstance(store, InteractionStore) and not self.entry.get() and not self.workspace.paths:
            draft = store.load_draft()
            self.entry.insert(0, draft.get("text", ""))
            existing = [p for p in draft.get("paths", []) if Path(p).exists()]
            if existing:
                self.workspace.add_files(existing)
            self.workspace.text_only_next = bool(draft.get("text_only", False))

    def open_interaction(self):
        from .interaction_ui import InteractionUI
        if not hasattr(self, "interaction_ui"):
            self.interaction_ui = InteractionUI(self)
        self.interaction_ui.open()

    # ── 布局 ────────────────────────────────────────────────────────────────

    def _build(self) -> None:
        f = self.family
        root = self.root

        header = tk.Frame(root, bg=BG)
        header.pack(fill="x", padx=26, pady=(18, 6))

        tk.Label(header, text="COCO", bg=BG, fg=ACCENT,
                 font=(f, max(12, self._size - 6), "bold")).pack(side="left")
        tk.Label(header, text="  本机管家", bg=BG, fg=DIM,
                 font=(f, max(10, self._size - 8))).pack(side="left", padx=(6, 0))

        self.status_var = tk.StringVar(value="待命")
        tk.Label(header, textvariable=self.status_var, bg=BG, fg=DIM,
                 font=(f, max(10, self._size - 8))).pack(side="right", padx=(0, 14))

        close = tk.Label(header, text="×", bg=BG, fg=DIM, font=(f, 14), cursor="hand2")
        close.pack(side="right", padx=(0, 8))
        close.bind("<Button-1>", lambda _e: self.hide())

        gear = tk.Label(header, text="⚙ 设置", bg=BG, fg=ACCENT, font=(f, 11), cursor="hand2")
        self.settings_btn = gear
        gear.pack(side="right", padx=(0, 10))
        gear.bind("<Button-1>", lambda _e: self.open_settings())
        tk.Button(header, text="相处与交流", command=self.open_interaction, bg=PANEL, fg=ACCENT, relief="flat").pack(side="right", padx=8)
        speech = tk.Menubutton(header, text="历史 / 朗读 ▾", bg=PANEL, fg=ACCENT)
        speech.pack(side="right", padx=6)
        menu = tk.Menu(speech, tearoff=False)
        menu.add_command(label="重读最近回答", command=lambda: self.speak_text(self._last_spoken or self._reply_buf))
        menu.add_command(label="从刚才的段落继续", command=lambda: self.speak_text(self._speech_remaining))
        menu.add_command(label="历史会话", command=self.open_history)
        speech.configure(menu=menu)

        # 语音输出开关（右上角，点一下切换）
        self._voice_output = bool(self.voice_settings.get("output", False))
        self.voice_btn = tk.Label(header, text="", bg=BG, fg=DIM,
                                  font=(f, max(9, self._size - 9)), cursor="hand2")
        self.voice_btn.pack(side="right", padx=(0, 14))
        self.voice_btn.bind("<Button-1>", lambda _e: self._toggle_voice_output())
        self._refresh_voice_btn()
        self.stop_speech_btn = tk.Button(header, text="■ 停止朗读", bg=PANEL, fg=ACCENT,
                                         activebackground=PANEL, activeforeground=FG,
                                         relief="flat", bd=0, cursor="hand2",
                                         font=(f, max(9, self._size - 9)),
                                         command=self.stop_speaking)
        self.recording_btn = tk.Button(header, text="", bg=PANEL, fg=ERR,
                                        activebackground=PANEL, activeforeground=FG,
                                        relief="flat", bd=0, cursor="hand2",
                                        font=(f, max(9, self._size - 9)),
                                        command=self._stop_screen_recording)

        # 输入条
        bar = tk.Frame(root, bg=PANEL)
        bar.pack(fill="x", padx=26, pady=(6, 10), ipady=10)
        self.input_bar = bar

        tk.Label(bar, text="❯", bg=PANEL, fg=ACCENT,
                 font=(f, self._size, "bold")).pack(side="left", padx=(18, 8))
        from .composer import Composer
        self.entry = Composer(bar, bg=PANEL, fg=FG, insertbackground=ACCENT,
                              relief="flat", bd=0, font=(f, self._size),
                              highlightthickness=0)
        self.entry.pack(side="left", fill="x", expand=True, pady=6, padx=(0, 12))
        tk.Button(bar, text="发送", command=self.submit, bg=PANEL, fg=ACCENT, relief="flat").pack(side="right", padx=12)
        from .realtime_voice_call_ui import VoiceCallUI
        self.voice_call = VoiceCallUI(self, bar)

        # 右键「回复这条」后，输入条上方出现这一行引用提示，发送时随消息带给 Coco
        self.reply_bar = tk.Frame(root, bg=PANEL)
        self.reply_label = tk.Label(self.reply_bar, text="", bg=PANEL, fg=DIM, anchor="w",
                                    justify="left", wraplength=420,
                                    font=(f, max(9, self._size - 8)))
        self.reply_label.pack(side="left", fill="x", expand=True, padx=(18, 4))
        tk.Button(self.reply_bar, text="取消回复", command=self._cancel_reply,
                  bg=PANEL, fg=DIM, relief="flat",
                  font=(f, max(9, self._size - 8))).pack(side="right", padx=10)

        # 「等我说完」的开关已改为全局热键（默认 F9），这里只留状态和两个动作按钮，
        # 未开启时整行收起，不占对话框的位置。
        self.hold_bar = tk.Frame(root, bg=PANEL)
        self.hold_bar.pack(fill="x", padx=26, pady=(0, 6))
        self.hold_var = tk.BooleanVar(value=self.held.snapshot()["enabled"])
        self.hold_label = tk.Label(self.hold_bar, text="", bg=PANEL, fg=DIM, anchor="w", justify="left")
        self.hold_label.pack(side="left", fill="x", expand=True)
        tk.Button(self.hold_bar, text="取回输入框", command=self._take_back_hold, bg=PANEL, fg=DIM, relief="flat").pack(side="right")
        self.hold_finish = tk.Button(self.hold_bar, text="发完了，回复", command=self._finish_hold_ui,
                                     bg=PANEL, fg=ACCENT, relief="flat")
        self.hold_finish.pack(side="right", padx=10)
        self._hold_bar_shown = True

        # 结果区
        body = tk.Frame(root, bg=BG)
        self.body = body          # 暂存行收起后要靠它放回原位
        body.pack(fill="both", expand=True, padx=26, pady=(0, 6))
        self._refresh_hold()      # 放在结果区之后：收起/放回这行要靠 body 定位
        self.text = tk.Text(body, bg=BG, fg=FG, relief="flat", bd=0,
                            wrap="word", font=(f, max(11, self._size - 4)),
                            insertwidth=0, highlightthickness=0,
                            spacing1=3, spacing3=7, padx=6, pady=6)
        self.text.pack(side="left", fill="both", expand=True)
        self.text.configure(state="disabled")
        # 双方的消息都可以右键「回复这条」；点在空白处不弹菜单
        self.text.bind("<Button-3>", self._chat_menu)

        self.text.tag_configure("user", foreground=ACCENT, font=(f, max(11, self._size - 4), "bold"))
        # 她说的话段与段之间贴紧些；双方消息之间的空行靠消息尾部的空行保留
        self.text.tag_configure("assistant", foreground=FG, spacing1=1, spacing2=1, spacing3=1)
        # 时间行：上方留开距离、下面贴着它所属的那条消息，一眼看出归属
        self.text.tag_configure("time", foreground=DIM,
                                font=(f, max(9, self._size - 9)), spacing1=6, spacing3=0)
        self.text.tag_configure("quote", foreground=DIM, spacing1=0, spacing3=0)
        self.text.tag_configure("tool", foreground=TOOL)
        self.text.tag_configure("ok", foreground=OK)
        self.text.tag_configure("err", foreground=ERR)
        self.text.tag_configure("ask", foreground=ACCENT)
        self.text.tag_configure("dim", foreground=DIM)

        from .chat_history import ChatHistory
        self.chat_history = ChatHistory(self)
        scroll = tk.Scrollbar(body, command=self.chat_history.yview, width=10)
        scroll.pack(side="right", fill="y")
        self.text.configure(yscrollcommand=scroll.set)

        footer = tk.Frame(root, bg=BG)
        footer.pack(fill="x", padx=26, pady=(0, 14))
        self.footer_var = tk.StringVar(value="")
        tk.Label(footer, textvariable=self.footer_var, bg=BG, fg=DIM,
                 font=(f, max(9, self._size - 10))).pack(side="left")
        self.hint_var = tk.StringVar(value="")
        tk.Label(footer, textvariable=self.hint_var, bg=BG, fg=DIM,
                 font=(f, max(9, self._size - 10))).pack(side="right", padx=(0, 18))
        self.keys_var = tk.StringVar(value="")
        tk.Label(footer, textvariable=self.keys_var, bg=BG, fg=DIM,
                 font=(f, max(9, self._size - 10))).pack(side="right")

    def _refresh_footer(self) -> None:
        k = self._keys
        self.footer_var.set(
            "Enter 执行   ·   %s 说话   ·   %s 停朗读   ·   Esc 收起   ·   %s 中断   ·   %s 新会话"
            "   ·   %s 等我说完   ·   Ctrl+, 改快捷键   ·   %s 退出"
            % (self._key_text("voice"), self._key_text("stop_speech"),
               pretty_combo(k.get("abort", "")),
               pretty_combo(k.get("new", "")), self._key_text("hold_toggle"),
               pretty_combo(k.get("quit", ""))))

    def refresh_key_hints(self) -> None:
        """热键注册结果变化后（例如语音键换成了备选组合），把提示同步一遍。"""
        self._refresh_footer()
        self._refresh_key_hint()
        if hasattr(self, "workspace") and not self.workspace.paths:
            self.workspace.summary.set("可拖入文件或文件夹；%s 处理选中文字" % self._key_text("selection"))

    def _key_text(self, action: str) -> str:
        """显示用的组合键：优先取**真的注册上**的那个，避免提示与实际不一致。"""
        combo = self._keys.get(action, "")
        api = self.hotkey_api
        if api is not None and action in getattr(api, "combos", {}):
            try:
                combo = api.combo_of(action) or combo
            except Exception:  # noqa: BLE001
                pass
        return pretty_combo(combo)

    # ── 键位 ────────────────────────────────────────────────────────────────

    def _load_keys(self) -> dict:
        try:
            data = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        stored = data.get("keys") if isinstance(data.get("keys"), dict) else {}
        keys = dict(DEFAULT_KEYS)
        keys.update({k: v for k, v in stored.items() if isinstance(v, str) and v})
        if not stored.get("toggle") and data.get("hotkey"):
            keys["toggle"] = data["hotkey"]
        return {k: normalize_binding(v) for k, v in keys.items()}

    def _save_keys(self) -> None:
        from .engine import save_local_config
        try:
            save_local_config({"keys": dict(self._keys), "hotkey": self._keys.get("toggle", "")})
        except OSError:
            pass

    def _rebuild_keymap(self) -> None:
        self._key_actions = {normalize_binding(combo): action
                             for action, combo in self._keys.items() if action not in self.GLOBAL_ACTIONS}

    PANEL_ACTIONS = ("history", "abort", "new", "clear", "quit")
    GLOBAL_ACTIONS = ("toggle", "voice", "selection", "stop_speech", "emergency_stop", "hold_toggle")
    BIND_ORDER = ("toggle", "voice", "selection", "stop_speech", "emergency_stop", "hold_toggle",
                  "history", "abort", "new", "clear", "quit", "hold_finish")

    def _sanitize_keys(self) -> list:
        """把会失灵、会误触的键位搬回默认值，返回给用户看的说明。

        两类老毛病：
        1. 面板内动作绑了不带 Ctrl 的组合（以前是 Alt+H / Alt+, 那一套）——
           Windows 的 tkinter 收不到 Alt+键，按了必然没反应；
        2. 两个动作绑了同一个组合键——后一个永远抢不到，按下时执行的是别的动作。
        """
        notes = []
        for action in self.PANEL_ACTIONS:
            combo = self._keys.get(action, "")
            if not combo:
                continue
            if binding_allowed(combo, panel=True) and combo != SETTINGS_COMBO:
                continue
            fixed = DEFAULT_KEYS.get(action, "")
            self._keys[action] = fixed
            notes.append("%s 原来绑的是 %s，Windows 下面板收不到 Alt 组合键，已改回 %s"
                         % (ACTION_LABELS.get(action, action), pretty_combo(combo),
                            pretty_combo(fixed)))

        seen: dict = {}
        for action in self.BIND_ORDER:
            combo = self._keys.get(action, "")
            if not combo:
                continue
            other = seen.get(combo)
            if other:
                fixed = DEFAULT_KEYS.get(action, "")
                if fixed and fixed not in seen and fixed != SETTINGS_COMBO:
                    self._keys[action] = fixed
                    notes.append("%s 和「%s」撞在 %s 上，已把前者改回 %s"
                                 % (ACTION_LABELS.get(action, action),
                                    ACTION_LABELS.get(other, other), pretty_combo(combo),
                                    pretty_combo(fixed)))
                    combo = fixed
                else:
                    notes.append("%s 和「%s」都绑了 %s，按下去只会触发一个，请在设置里改一个"
                                 % (ACTION_LABELS.get(action, action),
                                    ACTION_LABELS.get(other, other), pretty_combo(combo)))
            seen.setdefault(combo, action)
        return notes

    def _conflict_of(self, action: str, combo: str) -> str:
        """combo 已经被哪个动作占着？没有就返回空串。"""
        for other, bound in self._keys.items():
            if other != action and normalize_binding(bound) == combo:
                return other
        return ""

    def _run_action(self, action: str) -> None:
        if action == "new":
            self._new_session()
        elif action == "abort":
            self._abort()
        elif action == "clear":
            self._clear()
        elif action == "quit":
            self.quit()
        elif action == "voice":
            self.trigger_voice()
        elif action == "stop_speech":
            self.stop_speaking()
        elif action == "emergency_stop" and getattr(self, "phase2", None) is not None:
            self.phase2.stop()
        elif action == "history":
            self.open_history()
        elif action == "hold_finish":
            self._finish_hold_key()
        elif action == "hold_toggle":
            self._toggle_hold_hotkey()

    def _on_keypress(self, event):
        # 焦点不在输入框时（比如点过聊天区），Enter 同样表示「发完了，回复」；
        # 没资格就往下走，绝不吞掉别人的 Enter。
        if not self._capturing and event_binding(event) == normalize_binding(self._keys.get("hold_finish", "")):
            if self._finish_hold_key():
                return "break"
        if getattr(self, "phase1", None) is not None:
            widget = str(event.widget)
            if self._capturing and self._capture_action is None and event.keysym != "Escape":
                return None  # 设置中的文字编辑器保留正常输入、复制和粘贴。
            if not self._capturing and widget != str(self.entry) and isinstance(event.widget, (tk.Entry, tk.Text, ttk.Combobox)):
                return None
        if self._capturing:
            return self._capture_key(event)
        combo = event_binding(event)
        if combo == "escape":
            if self._history_win is not None:
                self._close_history()
                return "break"
            if self._ask_pending is not None:
                self._cancel_ask("你取消了")
                return "break"
            self.hide()
            return "break"
        action = self._key_actions.get(combo)
        if action:
            if action == "hold_finish":
                return "break" if self._finish_hold_key() else None
            self._run_action(action)
            return "break"
        return None

    def _bind(self) -> None:
        def send(_event):
            # 等我说完开着、输入框空着再按 Enter，就是「说完了，统一回复」
            if not self._finish_hold_key():
                self.submit()
            return "break"
        self.entry.bind("<Return>", send)
        self.entry.bind("<KeyPress>", self._guard_entry, add="+")
        # 所有动作都走同一个分发器，键位来自 config.json，改完立刻生效
        self.root.bind_all("<KeyPress>", self._on_keypress, add="+")
        self.root.bind_all("<Control-comma>", lambda _e: self.open_settings(from_key=True))
        self.root.bind_all("<Key>", self._on_any_key, add="+")
        # 鼠标动一动也算"还在用"，否则读长回答时到点就被收起了
        self.root.bind_all("<Motion>", self._on_any_key, add="+")
        self.root.bind_all("<Button-1>", self._on_any_key, add="+")
        self._refresh_footer()

    def _on_escape(self, _event=None):
        if self._capturing:
            if self._close_settings():
                self._append("\n  设置已关闭，已保存的修改继续生效。\n", "dim")
            return "break"
        self.hide()
        return "break"

    def _fit_screen(self) -> None:
        """铺到光标所在那块屏；拿不到就退回主屏。"""
        self.root.update_idletasks()
        left, top, width, height = monitor_rect_at_cursor()
        if width <= 0 or height <= 0:
            left, top = 0, 0
            width = self.root.winfo_screenwidth()
            height = self.root.winfo_screenheight()
        if self._compact:
            width, height = min(980, width - 40), min(780, height - 60)
            self.root.overrideredirect(False)
            self.root.title("Coco · 随时接着聊")
            self.root.minsize(820, 460)
            self.root.protocol("WM_DELETE_WINDOW", self.hide)
        else:
            self.root.overrideredirect(True)
        # 用绝对屏幕坐标移动，支持位于主屏左侧或上方的显示器。
        self.root.geometry("%dx%d+0+0" % (width, height))
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            user32.GetAncestor.restype = wintypes.HWND
            user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
            user32.SetWindowPos.restype = wintypes.BOOL
            hwnd = user32.GetAncestor(self.root.winfo_id(), 2)
            user32.SetWindowPos(hwnd, 0, left + (20 if self._compact else 0), top + (30 if self._compact else 0), 0, 0, 0x0015)
        except Exception:
            pass

    # ── 快捷键设置 ──────────────────────────────────────────────────────────

    def current_hotkey(self) -> str:
        api = self.hotkey_api
        if api is None:
            return ""
        try:
            combo_of = getattr(api, "combo_of", None)
            if callable(combo_of):
                return combo_of("toggle") or ""
            return api.combo or ""
        except Exception:  # noqa: BLE001
            return ""

    def _refresh_key_hint(self) -> None:
        combo = self.current_hotkey()
        self.keys_var.set(("唤出：%s" % pretty_combo(combo)) if combo else "")
        if not self.busy:
            self._tray_status("Coco 管家 · 运行中 · %s 唤出" % (pretty_combo(combo) or "热键"))

    def _tray_status(self, text: str) -> None:
        try:
            if self.plugins.recorder.active:
                text = "● 录屏中 · " + text
            if self.tray_api is not None:
                self.tray_api.set_tooltip(text)
        except Exception:  # noqa: BLE001
            pass

    def open_settings(self, from_key: bool = False) -> None:
        """统一设置：常规、快捷键、插件与自检。"""
        if self._settings_win is not None:
            self._settings_win.lift()
            return
        f = self.family
        size = max(10, self._size - 7)

        win = tk.Frame(self.root, bg=CARD, highlightthickness=1,
                       highlightbackground="#2a3441")
        win.place(relx=0.5, rely=0.5, anchor="center",
                  width=min(1100, self.root.winfo_screenwidth() - 64),
                  height=min(650, self.root.winfo_screenheight() - 64))
        self._settings_win = win
        self._row_vars = {}

        title = tk.Frame(win, bg=CARD)
        title.pack(fill="x", padx=24, pady=(18, 12))
        tk.Label(title, text="Coco 设置", bg=CARD, fg=FG,
                 font=(f, size + 3, "bold")).pack(side="left")
        tk.Button(title, text="关闭", command=self._close_settings, bg=PANEL, fg=DIM,
                  relief="flat", bd=0, padx=12, cursor="hand2").pack(side="right")
        from .vertical_tabs import VerticalTabs
        notebook = VerticalTabs(win, bg=CARD, width=12)
        notebook.pack(fill="both", expand=True, padx=24)
        pages = {}
        for label in ("常规", "快捷键", "插件", "手机连接", "自检"):
            page = tk.Frame(notebook, bg=CARD)
            notebook.add(page, text=label)
            pages[label] = page
        self._settings_tabs = notebook
        notebook.bind("<<NotebookTabChanged>>", self._settings_tab_changed)
        self._build_mobile_settings(pages["手机连接"], size)
        if getattr(self, "phase1", None) is not None:
            page = tk.Frame(notebook, bg=CARD)
            notebook.add(page, text="能力与管理")
            self.phase1.build(page)

        from .portrait_adapter import WORKER
        if WORKER.is_file() and getattr(self, "phase1", None) is not None:
            from .portrait_chart import PortraitChart
            portrait_page = tk.Frame(notebook, bg=CARD)
            notebook.add(portrait_page, text="画像")
            PortraitChart(self.phase1, portrait_page)

        general = pages["常规"]
        self._voice_setting_var = tk.BooleanVar(value=self._voice_output)
        tk.Checkbutton(general, text="普通回复使用语音播报", variable=self._voice_setting_var,
                       command=self._toggle_voice_output, bg=CARD, fg=FG, selectcolor=PANEL,
                       activebackground=CARD, activeforeground=FG, font=(f, size)).pack(
                           anchor="w", pady=(20, 10))
        from . import startup
        self._autostart_setting_var = tk.BooleanVar(value=startup.is_enabled())
        tk.Checkbutton(general, text="开机启动 Coco", variable=self._autostart_setting_var,
                       command=self._toggle_autostart, bg=CARD, fg=FG, selectcolor=PANEL,
                       activebackground=CARD, activeforeground=FG, font=(f, size)).pack(anchor="w")
        tk.Label(general, text="快捷键修改和插件开关保存后立即生效。\n到点提醒的铃声和播报独立于普通回复语音开关。",
                 bg=CARD, fg=DIM, justify="left", font=(f, size)).pack(anchor="w", pady=20)

        from .plugins import PLUGIN_INFO
        plugin_page = pages["插件"]
        self._plugin_vars = {}
        for name, (label, description) in PLUGIN_INFO.items():
            var = tk.BooleanVar(value=self.plugins.enabled[name])
            self._plugin_vars[name] = var
            tk.Checkbutton(plugin_page, text=label, variable=var,
                           command=lambda key=name: self._set_plugin_enabled(key),
                           bg=CARD, fg=FG, selectcolor=PANEL, activebackground=CARD,
                           activeforeground=FG, font=(f, size + 1, "bold")).pack(anchor="w", pady=(20, 4))
            tk.Label(plugin_page, text=description, bg=CARD, fg=DIM,
                     font=(f, size), wraplength=650, justify="left").pack(anchor="w", padx=24)
        tk.Label(plugin_page, text="输入「开始录屏」启动；输入「结束录屏」或录制期间说「结束」停止。\n"
                                  "默认 12 帧/秒；单次最长两小时，达到上限自动保存。\n关闭插件会结束并保存当前录屏。",
                 bg=CARD, fg=DIM, font=(f, size), justify="left", wraplength=650).pack(anchor="w", pady=18)
        self._plugin_status_var = tk.StringVar()
        tk.Label(plugin_page, textvariable=self._plugin_status_var, bg=CARD, fg=ACCENT,
                 font=(f, size)).pack(anchor="w")
        actions = tk.Frame(plugin_page, bg=CARD)
        actions.pack(anchor="w", pady=14)
        for label, command in (("打开录屏文件夹", self._open_recordings_folder),
                               ("结束录屏", self._stop_screen_recording)):
            tk.Button(actions, text=label, command=command, bg=PANEL, fg=FG,
                      relief="flat", bd=0, padx=14, pady=8, cursor="hand2").pack(side="left", padx=(0, 12))
        tk.Label(plugin_page, text="保存位置：%s" % self.plugins.recorder.output_dir,
                 bg=CARD, fg=DIM, font=(f, size - 1), wraplength=650, justify="left").pack(anchor="w")
        self._refresh_recording_indicator()

        key_page = pages["快捷键"]
        tk.Label(key_page, text="点「改」，再按新组合键。面板内动作需带 Ctrl；全局热键支持 Ctrl / Alt / F1–F24。",
                 wraplength=650, justify="left", bg=CARD, fg=DIM,
                 font=(f, size - 1)).pack(anchor="w", pady=(16, 12))

        for action in self.BIND_ORDER:
            row = tk.Frame(key_page, bg=CARD)
            row.pack(fill="x", pady=5)
            tk.Label(row, text=ACTION_LABELS[action], width=10, anchor="w",
                     bg=CARD, fg=FG, font=(f, size)).pack(side="left")
            var = tk.StringVar(value=pretty_combo(self._keys.get(action, "")))
            self._row_vars[action] = var
            tk.Label(row, textvariable=var, width=16, anchor="w", bg=CARD, fg=ACCENT,
                     font=(f, size)).pack(side="left")
            btn = tk.Label(row, text="改", bg=CARD, fg=DIM, cursor="hand2", font=(f, size))
            btn.pack(side="left", padx=(6, 0))
            btn.bind("<Button-1>", lambda _e, a=action: self._begin_capture(a))

        head = tk.Frame(pages["自检"], bg=CARD)
        head.pack(fill="x", pady=(16, 0))
        tk.Label(head, text="自检", bg=CARD, fg=FG,
                 font=(f, size + 1, "bold")).pack(side="left")
        copy_btn = tk.Label(head, text="复制", bg=CARD, fg=DIM, cursor="hand2",
                            font=(f, size))
        copy_btn.pack(side="right", padx=(12, 0))
        copy_btn.bind("<Button-1>", lambda _e: self._copy_selfcheck())
        self._selfcheck_btn = tk.Label(head, text="运行", bg=CARD, fg=ACCENT,
                                       cursor="hand2", font=(f, size))
        self._selfcheck_btn.pack(side="right")
        self._selfcheck_btn.bind("<Button-1>", lambda _e: self.run_selfcheck())

        wrap = tk.Frame(pages["自检"], bg=CARD)
        wrap.pack(fill="both", expand=True, pady=(6, 0))
        self._selfcheck_text = tk.Text(wrap, height=13, width=66, bg=BG, fg=DIM,
                                       relief="flat", bd=0, font=(f, size - 2),
                                       wrap="word", padx=10, pady=8,
                                       highlightthickness=0)
        scroll = tk.Scrollbar(wrap, command=self._selfcheck_text.yview, width=8)
        self._selfcheck_text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self._selfcheck_text.pack(side="left", fill="both", expand=True)
        self._selfcheck_text.tag_configure("ok", foreground=OK)
        self._selfcheck_text.tag_configure("bad", foreground=ERR)
        self._selfcheck_text.tag_configure("warn", foreground=TOOL)
        self._selfcheck_text.tag_configure("dim", foreground=DIM)
        self._selfcheck_text.configure(state="disabled")
        self._selfcheck_hint()

        tk.Label(win, text="Esc 关闭", bg=CARD, fg=DIM,
                 font=(f, size - 1)).pack(anchor="w", padx=24, pady=(10, 16))

        self._capturing = True
        self._capture_action = None
        self._skip_next = from_key
        self.root.focus_force()
        self.entry.configure(state="disabled")
        self.root.after(30, lambda: self.root.focus_set())

    def _settings_tab_changed(self, _event=None) -> None:
        if self._capture_action:
            var = self._row_vars.get(self._capture_action)
            if var is not None:
                var.set(self._key_text(self._capture_action))
        self._capture_action = None

    def _build_mobile_settings(self, page, size):
        import webbrowser
        f = self.family
        self._mobile_enabled_var = tk.BooleanVar(value=self.mobile_settings.get("enabled", False))
        tk.Checkbutton(page, text="允许手机连接 Coco", variable=self._mobile_enabled_var,
                       command=self._toggle_mobile_service, bg=CARD, fg=FG, selectcolor=PANEL,
                       activebackground=CARD, activeforeground=FG, font=(f, size + 1, "bold")).pack(anchor="w", pady=(15, 5))
        tk.Label(page, text="1. 手机和电脑安装 Tailscale，登录同一账号并保持连接。\n"
                            "2. 点「启用安全连接」，用手机扫描安装地址。\n"
                            "3. 输入电脑显示的配对码，再点手机页面「安装到桌面」。",
                 bg=CARD, fg=DIM, justify="left", font=(f, size), wraplength=700).pack(anchor="w", pady=5)
        row = tk.Frame(page, bg=CARD)
        row.pack(fill="x", pady=7)
        for label, command in (("下载 Tailscale", lambda: webbrowser.open("https://tailscale.com/download")),
                               ("启用安全连接", self._configure_mobile_network),
                               ("本机预览", self._preview_mobile)):
            tk.Button(row, text=label, command=command, bg=PANEL, fg=FG, relief="flat", bd=0,
                      padx=12, pady=7, cursor="hand2").pack(side="left", padx=(0, 10))
        self._mobile_status_var = tk.StringVar(value="本机接口已启动" if self.mobile_service.running else "接口将在启用或预览时启动")
        tk.Label(page, textvariable=self._mobile_status_var, bg=CARD, fg=ACCENT,
                 font=(f, size - 1), wraplength=700, justify="left").pack(anchor="w", pady=4)
        self._mobile_url_var = tk.StringVar(value=self.mobile_service.public_url)
        url_row = tk.Frame(page, bg=CARD)
        url_row.pack(fill="x", pady=7)
        tk.Entry(url_row, textvariable=self._mobile_url_var, state="readonly", readonlybackground=PANEL,
                 fg=FG, relief="flat", font=(f, size - 1)).pack(side="left", fill="x", expand=True, ipady=5)
        tk.Button(url_row, text="复制安装地址", command=self._copy_mobile_url, bg=PANEL, fg=ACCENT,
                  relief="flat", padx=10, pady=6).pack(side="right", padx=(8, 0))
        pairing = tk.Frame(page, bg=CARD)
        pairing.pack(fill="both", expand=True, pady=5)
        self._mobile_qr_label = tk.Label(pairing, bg=CARD, text="启用安全连接后\n显示安装二维码", fg=DIM)
        self._mobile_qr_label.pack(side="right", padx=15)
        left = tk.Frame(pairing, bg=CARD)
        left.pack(side="left", fill="both", expand=True)
        self._mobile_code_var = tk.StringVar(value="尚未生成配对码")
        tk.Label(left, textvariable=self._mobile_code_var, bg=CARD, fg=FG,
                 font=(f, size + 5, "bold")).pack(anchor="w", pady=(12, 6))
        tk.Button(left, text="生成 / 刷新配对码", command=self._new_mobile_code, bg=PANEL, fg=ACCENT,
                  relief="flat", padx=12, pady=7).pack(anchor="w")
        tk.Label(left, text="配对码 5 分钟有效，成功使用后失效。\n手机授权默认保留 30 天。",
                 bg=CARD, fg=DIM, justify="left", font=(f, size - 1)).pack(anchor="w", pady=8)
        tk.Button(left, text="撤销全部手机授权", command=self._revoke_mobile, bg=PANEL, fg=ERR,
                  relief="flat", padx=12, pady=7).pack(anchor="w")
        if self.mobile_service.public_url:
            self._render_mobile_qr()

    def _start_mobile_service(self):
        if not self.mobile_settings.get("enabled", False):
            return False
        ok = self.mobile_service.start()
        if self._mobile_status_var is not None:
            self._mobile_status_var.set("本机接口已启动，等待手机安全连接" if ok else "手机接口启动失败（%s）" % self.mobile_service.error)
        return ok

    def _toggle_mobile_service(self):
        from .engine import load_local_config, save_local_config
        enabled = bool(self._mobile_enabled_var.get())
        try:
            config = dict(load_local_config().get("mobile") or {})
            config["enabled"] = enabled
            save_local_config({"mobile": config})
        except (OSError, ValueError, TypeError):
            self._mobile_enabled_var.set(self.mobile_settings.get("enabled", False))
            self._mobile_status_var.set("设置保存失败，开关未改变")
            return
        self.mobile_settings["enabled"] = enabled
        if enabled:
            self._start_mobile_service()
        else:
            self.mobile_service.stop()
            self._mobile_status_var.set("手机连接已关闭")

    def _preview_mobile(self):
        import webbrowser
        if self._start_mobile_service():
            webbrowser.open("http://127.0.0.1:%d" % self.mobile_service.port)

    def _new_mobile_code(self):
        if self._start_mobile_service() and self._mobile_code_var is not None:
            self._mobile_code_var.set(self.mobile_service.auth.new_code())
            self._mobile_status_var.set("配对码已刷新，五分钟内有效；请只在你自己的手机中输入")

    def _revoke_mobile(self):
        if self._start_mobile_service():
            try:
                self.mobile_service.auth.revoke()
                self._mobile_code_var.set("授权已撤销")
                self._mobile_status_var.set("全部手机授权已撤销；重新连接需新配对码")
            except (OSError, ValueError):
                self._mobile_status_var.set("撤销未完成，请检查 settings.json 写入权限")

    def _copy_mobile_url(self):
        url = self.mobile_service.public_url
        if url:
            self.root.clipboard_clear()
            self.root.clipboard_append(url)
            self._mobile_status_var.set("安装地址已复制；手机需保持 Tailscale 已连接")

    def _render_mobile_qr(self):
        try:
            import qrcode
            from PIL import ImageTk
            image = qrcode.make(self.mobile_service.public_url).resize((145, 145))
            self._mobile_qr = ImageTk.PhotoImage(image)
            self._mobile_qr_label.configure(image=self._mobile_qr, text="")
        except ImportError:
            self._mobile_qr_label.configure(text="二维码依赖缺失\n可复制安装地址")

    def _configure_mobile_network(self):
        if self._mobile_configuring or not self._start_mobile_service():
            return
        self._mobile_configuring = True
        self._mobile_status_var.set("正在检查 Tailscale 与 HTTPS 配置…")
        def worker():
            from .mobile_network import enable
            try:
                result = enable(self.mobile_service.port)
            except Exception:  # noqa: BLE001
                result = {"ready": False, "message": "安全连接配置失败，请检查 Tailscale 状态后重试"}
            self.events.put({"type": "mobile_network", "result": result})
        threading.Thread(target=worker, daemon=True, name="mobile-network").start()

    def _mobile_network_ready(self, result):
        self._mobile_configuring = False
        authorization_url = result.get("authorization_url", "")
        if authorization_url:
            from urllib.parse import urlsplit
            parsed = urlsplit(authorization_url)
            if parsed.scheme == "https" and parsed.netloc == "login.tailscale.com":
                import webbrowser
                webbrowser.open(authorization_url)
        if result.get("ready"):
            try:
                from .engine import load_local_config, save_local_config
                url = result["url"]
                self.mobile_service.set_public_url(url)
                config = dict(load_local_config().get("mobile") or {})
                config["public_url"] = url
                save_local_config({"mobile": config})
                self.mobile_settings.update(config)
                if self._mobile_url_var is not None:
                    self._mobile_url_var.set(url)
                    self._render_mobile_qr()
            except (OSError, ValueError, TypeError):
                result = {"message": "连接已配置，但安装地址未能保存，请重试"}
        if self._mobile_status_var is not None:
            self._mobile_status_var.set(result.get("message", "请检查手机连接设置"))

    def _set_plugin_enabled(self, name: str) -> None:
        var = self._plugin_vars[name]
        enabled = bool(var.get())
        try:
            from .engine import load_local_config, save_local_config
            config = dict(load_local_config().get("plugins") or {})
            config[name] = enabled
            save_local_config({"plugins": config})
        except (OSError, ValueError, TypeError):
            var.set(self.plugins.enabled[name])
            self._append("\n  插件设置保存失败，未更改开关。\n", "err")
            return
        self.plugins.set_enabled(name, enabled)
        self._refresh_recording_indicator()

    def _open_recordings_folder(self) -> None:
        import os
        try:
            folder = self.plugins.recorder.output_dir
            folder.mkdir(parents=True, exist_ok=True)
            os.startfile(str(folder))
        except OSError:
            self._append("\n  无法打开录屏文件夹，请手动打开 data/recordings。\n", "err")

    def _handle_recording_command(self, text: str) -> bool:
        try:
            reply = self.plugins.handle_text(text)
        except RuntimeError:
            reply = "录屏未能启动，请等待当前录制保存完成后重试。"
        if reply is None:
            return False
        self.entry.delete(0, "end")
        self._append("\n  你  %s\n\n  %s\n" % (text, reply), "dim")
        self.mobile_bridge.note("user", text)
        self.mobile_bridge.note("assistant", reply)
        self._refresh_recording_indicator()
        return True

    def _stop_screen_recording(self) -> None:
        if self.plugins.recorder.request_stop():
            self._append("\n  正在结束录屏并保存视频，请稍候。\n", "dim")
        else:
            self._append("\n  当前没有正在进行的录屏。\n", "dim")
        self._refresh_recording_indicator()

    def _refresh_recording_indicator(self) -> None:
        recorder = self.plugins.recorder
        state = recorder.state
        if state != "idle":
            seconds = int(recorder.elapsed)
            label = {"starting": "准备录屏 · 停止", "stopping": "正在保存录屏…"}.get(
                state, "● 录屏 %02d:%02d · 停止" % (seconds // 60, seconds % 60))
            self.recording_btn.configure(text=label, state="disabled" if state == "stopping" else "normal")
            if not self.recording_btn.winfo_manager():
                self.recording_btn.pack(side="right", padx=(0, 12))
        else:
            self.recording_btn.pack_forget()
        if self._plugin_status_var is not None:
            labels = {"idle": "当前未录屏", "starting": "正在准备录屏", "recording": "正在录屏", "stopping": "正在保存视频"}
            self._plugin_status_var.set(labels[state])

    def _handle_recording_event(self, event: dict) -> None:
        state = event.get("state")
        if state == "started":
            self._append("\n  全屏录制已开始（%s × %s）。输入「结束录屏」停止。\n"
                         % (event.get("width"), event.get("height")), "ok")
            self._tray_status("Coco 管家 · 输入「结束录屏」或右键托盘停止")
        elif state in ("saved", "error"):
            if event.get("saved"):
                label = "录屏达到两小时上限，已自动保存" if event.get("reason") == "limit" else "录屏已结束并保存"
                if state == "error":
                    label = "录屏发生错误，已保存可播放的已有片段"
                self._append("\n  %s（%s 秒）。\n" % (label, event.get("seconds", 0)),
                             "err" if state == "error" else "ok")
                self.workspace.result_ready(event["path"])
            else:
                self._append("\n  录屏失败（%s），未生成可确认的视频。\n" % event.get("error", "未知错误"), "err")
                if event.get("partial"):
                    self._append("  中间文件保留在：%s\n" % event["path"], "dim")
            self._refresh_key_hint()
            if self.tray_api is not None:
                try:
                    self.tray_api.notify("Coco 录屏", "视频已保存，可在面板查看位置。" if event.get("saved") else "录屏失败，请在面板查看详情。")
                except Exception:  # noqa: BLE001
                    self._append("\n  系统通知未发送，录屏结果已保留在面板。\n", "dim")
        self._refresh_recording_indicator()

    def _begin_capture(self, action: str) -> None:
        self._capture_action = action
        self._skip_next = False
        var = self._row_vars.get(action)
        if var is not None:
            var.set("按新键…")

    # ── 自检 ────────────────────────────────────────────────────────────────

    def _selfcheck_hint(self, text: str | None = None) -> None:
        box = self._selfcheck_text
        if box is None:
            return
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("end", text or "点「运行」检查语音链路、热键、模型和内核对不对。\n"
                                  "SAPI 那一项会起一次 PowerShell，慢一两秒是正常的。", ("dim",))
        box.configure(state="disabled")

    def run_selfcheck(self) -> None:
        """在后台线程跑检查，结果回 Tk 线程渲染（不能在线程里碰控件）。"""
        if self._selfcheck_running:
            return
        self._selfcheck_running = True
        if self._selfcheck_btn is not None:
            try:
                self._selfcheck_btn.configure(text="运行中…", fg=DIM)
            except tk.TclError:
                pass
        self._selfcheck_hint("正在检查…")
        hotkey_api = self.hotkey_api
        tray_ok = self.tray_ok

        def worker() -> None:
            try:
                from . import selfcheck
                rows = selfcheck.collect(hotkey_api=hotkey_api, tray_ok=tray_ok)
            except Exception as exc:  # noqa: BLE001
                rows = [{"label": "自检", "ok": False, "level": "bad",
                         "detail": "%s: %s" % (type(exc).__name__, exc)}]
            self.events.put({"type": "selfcheck", "rows": rows})

        threading.Thread(target=worker, daemon=True, name="selfcheck").start()

    def _render_selfcheck(self, rows: list) -> None:
        self._selfcheck_rows = rows
        self._selfcheck_running = False
        if self._selfcheck_btn is not None:
            try:
                self._selfcheck_btn.configure(text="运行", fg=ACCENT)
            except tk.TclError:
                pass
        box = self._selfcheck_text
        if box is None:
            return
        marks = {"ok": "✓", "warn": "!", "bad": "✗"}
        box.configure(state="normal")
        box.delete("1.0", "end")
        for row in rows:
            level = row.get("level") or ("ok" if row.get("ok") else "bad")
            box.insert("end", "%s %s\n" % (marks.get(level, "?"), row.get("label", "")), (level,))
            detail = row.get("detail") or ""
            if detail:
                box.insert("end", "    %s\n" % detail, ("dim",))
        box.configure(state="disabled")
        bad = sum(1 for r in rows if (r.get("level") or "ok") == "bad")
        if self.tray_api is not None:
            self._tray_status("自检：%d 项，%d 项失败" % (len(rows), bad))

    def _copy_selfcheck(self) -> None:
        if not self._selfcheck_rows:
            return
        from . import selfcheck
        text = "\n".join(selfcheck.format_lines(self._selfcheck_rows))
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self._append("\n  自检结果已复制到剪贴板。\n", "dim")
        except tk.TclError:
            pass

    def _close_settings(self) -> bool:
        if getattr(self, "phase1", None) is not None and not self.phase1.can_close():
            return False
        self._capturing = False
        self._capture_action = None
        self._selfcheck_btn = None
        self._selfcheck_text = None
        self._plugin_status_var = None
        self._plugin_vars = {}
        self._voice_setting_var = None
        self._mobile_status_var = None
        self._mobile_url_var = None
        self._mobile_code_var = None
        if self._settings_win is not None:
            self._settings_win.destroy()
            self._settings_win = None
        try:
            self.entry.configure(state="normal")
            self.entry.focus_set()
        except tk.TclError:
            pass
        return True

    # ── 历史会话 ────────────────────────────────────────────────────────────

    def open_history(self) -> None:
        """列出本机最近的会话，点一行就接回来。"""
        if self._history_win is not None:
            self._close_history()
            return
        win = self._history_win = tk.Frame(self.root, bg=CARD)
        win.place(relx=0.5, rely=0.5, anchor="center", width=min(720, self.root.winfo_width()-40), height=min(540, self.root.winfo_height()-50))
        tk.Label(win, text="历史会话 · 含归档", bg=CARD, fg=FG, font=(self.family, 15)).pack(anchor="w", padx=18, pady=12)
        query = tk.StringVar()
        search = tk.Entry(win, textvariable=query, bg=BG, fg=FG, insertbackground=FG)
        search.pack(fill="x", padx=18)
        tk.Label(win, text="按标题筛选；选择后打开，完整原文可在上下文页查看。", bg=CARD, fg=DIM).pack(anchor="w", padx=18, pady=6)
        rows = tk.Listbox(win, bg=BG, fg=FG, exportselection=False)
        rows.pack(fill="both", expand=True, padx=18)
        items = []
        def refresh(*_):
            try:
                found = self.engine.list_sessions(limit=500, query=query.get().strip())
            except Exception:
                log.exception("历史列表读取失败")
                found = []
            items[:] = found
            rows.delete(0, "end")
            for item in items:
                rows.insert("end", "%s · %s" % (item.get("title", "未命名"), human_ago(item.get("mtime", 0))))
        def open_selected(_=None):
            selected = rows.curselection()
            if selected:
                self._load_history(items[selected[0]])
        query.trace_add("write", refresh)
        rows.bind("<Double-Button-1>", open_selected)
        tk.Button(win, text="打开所选会话", command=open_selected, bg=BG, fg=ACCENT).pack(side="left", padx=18, pady=12)
        tk.Button(win, text="关闭", command=self._close_history, bg=BG, fg=DIM).pack(side="right", padx=18, pady=12)
        refresh()
        search.focus_set()

    def _close_history(self) -> None:
        if self._history_win is not None:
            self._history_win.destroy()
            self._history_win = None

    def _load_history(self, item: dict) -> None:
        if getattr(self, "voice_call", None) is not None and self.voice_call.active:
            self.voice_call.stop()
        held = self.held.snapshot()
        if self.entry.get().strip() or self.workspace.paths or (held["count"] and item.get("id") != held["session_id"]):
            self._append("\n  请先处理草稿、附件或暂存消息；有暂存时可回到它的原会话。\n", "dim")
            return
        try:
            data = self.engine.load_session(str(item.get("id") or ""))
        except Exception as exc:  # noqa: BLE001
            self._append("\n  接不回来：%s\n" % exc, "err")
            self._close_history()
            return
        self._close_history()
        self._clear()
        self._replay_session(data)
        self.status_var.set("已接回「%s」" % (str(data.get("title") or "会话")[:24]))

    def _replay_session(self, data: dict) -> None:
        """把历史消息画回聊天区。工具输出太长，只留一行占位。"""
        self.chat_history.replay(data)
        self._cur = None
        self._replay_held(str(data.get("id") or ""))

    def _replay_held(self, session_id):
        """暂存消息不进会话历史，回放会话后按暂存表补画到聊天区，重启、切会话后仍可见。"""
        if not session_id:
            return
        try:
            state = self.held.snapshot()
        except Exception:  # noqa: BLE001
            return
        if not state["count"] or state["session_id"] != session_id:
            return
        for row in state["items"]:
            self._show_held_message(str(row.get("text") or ""), row.get("origin") or "desktop")
        if state["handed"]:
            self._append("  （以上 %d 条已交给 Coco，结果请核对任务记录；需要重发可取回输入框）\n"
                         % state["count"], "dim")

    def _capture_key(self, event):
        if self._skip_next:
            # 用来打开面板的那次按键，别把它当成新组合键
            self._skip_next = False
            return "break"
        if event.keysym == "Escape":
            if self._close_settings():
                self._append("\n  设置已关闭，已保存的修改继续生效。\n", "dim")
            return "break"
        if self._capture_action is None:
            return "break"          # 还没点「改」，忽略
        if is_modifier_keysym(event.keysym):
            return "break"          # 只按了修饰键，继续等

        action = self._capture_action
        panel = action not in self.GLOBAL_ACTIONS
        combo = event_binding(event)
        var = self._row_vars.get(action)

        # 「发完了，回复」默认就是 Enter：它只在暂存开启且输入框为空时生效，不抢正常发送
        if not (action == "hold_finish" and combo in ("return", "enter")) and not binding_allowed(combo, panel=panel):
            if var is not None:
                var.set("要带 Ctrl" if panel else "要带 Ctrl/Alt")
            return "break"
        if combo == SETTINGS_COMBO:
            if var is not None:
                var.set("Ctrl+, 已占用")
            return "break"
        other = self._conflict_of(action, combo)
        if other:
            if var is not None:
                var.set("和%s重复" % ACTION_LABELS.get(other, other))
            return "break"

        self._apply_binding(action, combo)
        return "break"

    def _apply_binding(self, action: str, combo: str) -> None:
        global_action = action in self.GLOBAL_ACTIONS
        if global_action and self.hotkey_api is not None:
            rebind = getattr(self.hotkey_api, "rebind", None)
            if callable(rebind):
                ok, message = rebind(action, combo)
                if not ok:
                    self._append("\n  %s\n" % (message or "改键失败"), "err")
                    var = self._row_vars.get(action)
                    if var is not None:
                        var.set(self._key_text(action))
                    return

        self._keys[action] = combo
        self._rebuild_keymap()
        self._save_keys()
        var = self._row_vars.get(action)
        if var is not None:
            var.set(pretty_combo(combo))
        self._capture_action = None
        self._refresh_footer()
        if action == "toggle":
            self._refresh_key_hint()
        self._append("\n  %s 已改为 %s\n"
                     % (ACTION_LABELS.get(action, action), pretty_combo(combo)), "ok")
        if global_action and "+" not in combo:
            self._append("  注意：它是全局热键，不带 Ctrl/Alt 会抢占系统里所有的 %s。\n"
                         % pretty_combo(combo), "dim")

    # ── 显示 ────────────────────────────────────────────────────────────────

    def show(self, welcome: bool = False) -> None:
        self._input_ready = True
        self._fit_screen()
        self.root.deiconify()
        self.root.update_idletasks()
        # 关键：全局热键触发的窗口拿不到前台权限，Esc 会被别的窗口吃掉
        self._force_foreground()
        self.root.lift()
        self.root.attributes("-topmost", True)
        try:
            self.root.focus_force()
        except tk.TclError:
            pass
        self.entry.focus_set()
        self.entry.select_range(0, "end")
        self._last_touch = time.time()
        if welcome:
            self._welcome()

    def reveal_passive(self) -> None:
        """开屏结束前一瞬把面板铺上：只映射窗口，不抢焦点、不接收输入。

        透明显示是故意的——浏览器还在最上层时，面板不能被看见，
        但窗口已经画好，浏览器一退场就能立刻显形。
        """
        self._input_ready = False
        try:
            self._fit_screen()
            self.root.attributes("-alpha", 0.0)
            self.root.deiconify()
            self.root.update_idletasks()
        except tk.TclError:
            pass

    def activate(self) -> None:
        """浏览器退场之后再接管前台和键盘。"""
        self._input_ready = True
        try:
            self.root.attributes("-alpha", float(self.settings.get("alpha", 0.97)))
        except tk.TclError:
            pass
        self._force_foreground()
        self.root.lift()
        self.root.attributes("-topmost", True)
        try:
            self.root.focus_force()
        except tk.TclError:
            pass
        self.entry.focus_set()
        self._last_touch = time.time()

    def _guard_entry(self, _event=None):
        """交接期间把按键吃掉，空格不会提前落进输入框。"""
        if getattr(self, "_input_ready", True):
            return None
        return "break"

    def _force_foreground(self) -> None:
        """请求前台，不把 Tk 输入队列绑定到其他程序的线程。"""
        try:
            import ctypes

            user32 = ctypes.windll.user32
            user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            user32.GetAncestor.restype = ctypes.c_void_p
            user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            user32.GetForegroundWindow.restype = ctypes.c_void_p
            user32.ShowWindowAsync.argtypes = [ctypes.c_void_p, ctypes.c_int]

            hwnd = int(self.root.winfo_id())
            root_hwnd = int(user32.GetAncestor(hwnd, 2) or hwnd)      # GA_ROOT
            if user32.GetForegroundWindow() == root_hwnd:
                return

            user32.ShowWindowAsync(root_hwnd, 5)         # SW_SHOW
            user32.SetForegroundWindow(root_hwnd)
        except Exception:  # noqa: BLE001
            pass

    def hide(self) -> None:
        if hasattr(self, "workspace") and self.workspace.alert_active:
            self.workspace.dismiss_alert()
            return
        if self._history_win is not None:
            self._close_history()
        if self._ask_pending is not None:
            self._cancel_ask("面板收起了")      # 别让引擎线程一直等着
        if self._capturing and not self._close_settings():
            return
        if hasattr(self, "workspace"):
            self.workspace.hide_windows()
        if hasattr(self, "interaction_ui") and self.interaction_ui.window is not None:
            if self.interaction_ui.window.winfo_exists():
                self.interaction_ui.window.withdraw()
        self.root.withdraw()

    def visible(self) -> bool:
        return self.root.state() != "withdrawn"

    def toggle(self) -> None:
        if self.visible():
            self.hide()
        else:
            self.show()

    def _hotkey_ok(self) -> bool:
        try:
            return bool(self.hotkey_api and self.hotkey_api.alive())
        except Exception:  # noqa: BLE001
            return True

    def _welcome(self) -> None:
        if self._key_notes:
            self._append("\n" + "".join("  %s\n" % note for note in self._key_notes), "dim")
            self._key_notes = []
        notice = ""
        try:
            notice = getattr(self.hotkey_api, "notice", "") or ""
        except Exception:  # noqa: BLE001
            notice = ""
        if notice:
            self.hint_var.set(notice)
            self._welcome_hide_at = 0.0
            return
        combo = pretty_combo(self.current_hotkey()) or "热键"
        self.hint_var.set("%s 随时唤出 · Ctrl+, 改快捷键" % combo)
        self._welcome_hide_at = time.time() + 2.5

    # ── 交互 ────────────────────────────────────────────────────────────────

    def _refresh_hold(self):
        state = self.held.snapshot()
        self._hold_state = state
        self.hold_var.set(state["enabled"])
        finish = self._key_text("hold_finish") or "Enter"
        toggle = self._key_text("hold_toggle") or "F9"
        if state["count"]:
            note = "已交给 Coco，先核对结果" if state["handed"] else "逐条显示在上方对话里，说完按 %s 统一回复" % finish
            text = "已暂存%d条 · %s" % (state["count"], note)
        elif state["enabled"]:
            text = "等我说完：消息先进对话里排队，说完按 %s 统一回复（%s 关闭）" % (finish, toggle)
        else:
            text = ""
        self.hold_label.configure(text=text, wraplength=420)
        self.hold_finish.configure(state="normal" if state["count"] and not state["handed"] else "disabled")
        self._sync_hold_bar(state)
        return state

    def _sync_hold_bar(self, state=None):
        """只在「等我说完」真的在用时显示这一行，其余时候收起。"""
        state = state or self.held.snapshot()
        visible = bool(state["enabled"] or state["count"])
        if not hasattr(self, "body"):
            return
        if visible and not self._hold_bar_shown:
            self.hold_bar.pack(fill="x", padx=26, pady=(0, 6), before=self.body)
            self._hold_bar_shown = True
        elif not visible and self._hold_bar_shown:
            self.hold_bar.pack_forget()
            self._hold_bar_shown = False

    def _toggle_hold(self):
        """切换「等我说完」。界面上的勾选框已撤掉，改由 F9 热键驱动。"""
        wanted = bool(self.hold_var.get())
        if wanted and getattr(self, "voice_call", None) is not None and self.voice_call.active:
            self.voice_call.stop()
        try:
            self.held.set_enabled(wanted)
            if wanted:
                self.engine.idle_memory.stop()
                self.engine.proactive.stop()
        except ValueError as exc:
            self.hold_var.set(self.held.snapshot()["enabled"])
            self._refresh_hold()
            self._append("\n  %s\n" % exc, "dim")
            return
        self._refresh_hold()
        if wanted:
            self._append("\n  已开启「等我说完」：你说的话逐条排进对话，说完按 %s 让 Coco 一次回复（%s 关闭）。\n"
                         % (self._key_text("hold_finish") or "Enter",
                            self._key_text("hold_toggle") or "F9"), "dim")
        else:
            self._append("\n  已关闭「等我说完」，此后逐条正常回复。\n", "dim")

    def _toggle_hold_hotkey(self):
        """全局热键（默认 F9）入口：翻转开关，不改焦点、不抢前台。"""
        self.hold_var.set(not self.held.snapshot()["enabled"])
        self._toggle_hold()

    def _hold_add(self, text, payload, text_only=False, paths=(), origin="desktop"):
        state = self.held.snapshot()
        previous_id = (self.engine.session or {}).get("id")
        session = self.engine.session if state["count"] else self.engine.ensure_session()
        self.held.add(session["id"], text, payload, text_only, paths, origin)
        if previous_id != session["id"]:
            self.mobile_bridge.clear()
            self._clear(reset_input=False)
            self._replay_session(session)   # 回放会补画暂存，含刚加的这条
        else:
            self._show_held_message(text, origin)
        self._refresh_hold()
        self.status_var.set("等你说完 · 已暂存%d条" % self.held.snapshot()["count"])

    # ── 消息时间与「回复这条」 ───────────────────────────────────────────────

    @staticmethod
    def _parse_stamp(value) -> datetime | None:
        if isinstance(value, datetime):
            return value
        try:
            return datetime.strptime(str(value or "")[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None

    def _time_text(self, value) -> str | None:
        """时间行的显示文本：同一天只显示时分，跨天带月日。"""
        when = self._parse_stamp(value)
        if when is None:
            return None
        day = when.strftime("%Y-%m-%d")
        shown = when.strftime("%H:%M") if day == self._last_time_day else when.strftime("%m-%d %H:%M")
        self._last_time_day = day
        return shown

    def _append_time_line(self, value) -> str | None:
        """每条消息上方一行小字时间（贴着它所属的消息，而不是悬在两条中间）。"""
        shown = self._time_text(value)
        if shown is not None:
            self._ensure_blank_before()
            self._append("  · %s\n" % shown, "time")
        return shown

    def _ensure_blank_before(self) -> None:
        """时间行（也就是一条新消息）之前保证有一个空行。

        用户消息结尾自带空行、她的流式回复结尾没有；不补的话「她说完 → 下一条」
        的间隔会比「你说完 → 下一条」小一截。统一在时间行前补齐。
        """
        history = getattr(self, "chat_history", None)
        end = history.insert_mark if history and history.insert_mark else "end-1c"
        content = self.text.get(end + "-2c", end)
        if content and not content.endswith("\n\n"):
            self._append("\n", "dim")

    def _new_msg_tag(self, role: str, time_text: str | None) -> str:
        """给聊天区一条消息发一个专属 tag，右键「回复这条」靠它找到消息和角色。"""
        self._msg_seq += 1
        tag = "msg%d" % self._msg_seq
        self._msg_meta[tag] = {"role": role, "time": time_text or ""}
        return tag

    def _echo_user(self, text: str, tag: str | None = None, tight: bool = False) -> None:
        """把一条用户消息画进聊天区：引用行（若有）单独一行小字，正文照常。

        tight=True 表示刚画过时间行，正文直接跟上，不再空一行。
        """
        quote, body = split_reply_line(text)
        if quote:
            self._append("  ↩ %s\n" % quote, "quote")
        self._append(("" if tight else "\n") + "  你  " + body + "\n\n", "user", extra=tag)

    def _begin_assistant_msg(self) -> bool:
        """本轮助手的第一段输出：画时间行、建消息 tag，之后的流式段都挂同一个 tag。

        返回 True 表示这次刚画了时间行——调用方就别再加空行，让正文贴着时间行。
        """
        if self._turn_time_shown:
            return False
        shown = self._append_time_line(datetime.now())
        self._msg_tag = self._new_msg_tag("assistant", shown)
        self._turn_time_shown = True
        return True

    def _chat_menu(self, event):
        index = self.text.index("@%d,%d" % (event.x, event.y))
        tag = None
        for name in self.text.tag_names(index):
            if name.startswith("msg") and name in self._msg_meta:
                tag = name
                break
        menu = tk.Menu(self.text, tearoff=0)
        if tag and self._msg_meta[tag]["role"] in ("user", "assistant"):
            menu.add_command(label="回复这条", command=lambda: self._set_reply_target(tag))
        if self._reply_target is not None:
            menu.add_command(label="取消回复", command=self._cancel_reply)
        if menu.index("end") is None:
            return          # 点在空白处：没有可选项就不弹菜单
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _set_reply_target(self, tag: str) -> None:
        meta = self._msg_meta.get(tag) or {}
        role = meta.get("role")
        if role not in ("user", "assistant"):
            return
        ranges = self.text.tag_ranges(tag)
        parts = []
        for i in range(0, len(ranges) - 1, 2):
            parts.append(self.text.get(str(ranges[i]), str(ranges[i + 1])))
        full = "".join(parts).strip()
        if role == "user":
            # 用户正文的tag含界面前缀，引用只携带原话。
            full = re.sub(r"^你(?: · 手机)?  ", "", full, count=1)
        if not full:
            return
        snippet = " ".join(full.split())
        if len(snippet) > 80:
            snippet = snippet[:80] + "…"
        self._reply_target = (meta.get("time") or "", snippet, role)
        self._refresh_reply_bar()
        self.entry.focus_set()

    def _cancel_reply(self) -> None:
        self._reply_target = None
        self._refresh_reply_bar()

    def _refresh_reply_bar(self) -> None:
        if self._reply_target is None:
            self.reply_bar.pack_forget()
            return
        when, snippet, role = self._reply_target
        speaker = "你自己" if role == "user" else "Coco"
        prefix = "回复 %s%s 说过的" % (speaker, (" " + when) if when else "")
        self.reply_label.configure(text="↩ %s：%s\n下一条消息将带上这句引用" % (prefix, snippet))
        self.reply_bar.pack(fill="x", padx=26, pady=(6, 0), before=self.input_bar)

    def _apply_reply(self, text: str):
        """发消息前把引用行接到正文头上；引用目标只随第一条消息消费一次。
        返回 (带引用的 text, 引用行——无引用时为空串)。"""
        if self._reply_target is None or not text:
            return text, ""
        when, snippet, role = self._reply_target
        self._reply_target = None
        self._refresh_reply_bar()
        speaker = "用户本人" if role == "user" else "Coco"
        lead = (" %s" % when) if when else ""
        quote = "（回复 %s%s 说过的：「%s」）" % (speaker, lead, snippet)
        return quote + "\n" + text, quote + "\n"

    def _show_held_message(self, text, origin="desktop"):
        """把暂存的消息按普通发送的样子画进聊天区，让用户感到 Coco 在等他说完。

        每条记录一对 Text 标记：取回时按标记撤回，移交成功后标记释放、内容留在对话里。
        """
        start = "held_s_%d" % self._held_seq
        end = "held_e_%d" % self._held_seq
        self._held_seq += 1
        label = "你" if origin != "mobile" else "你 · 手机"
        quote, body = split_reply_line(text)
        self.text.configure(state="normal")
        self.text.mark_set(start, "end-1c")
        self.text.mark_gravity(start, "left")
        shown = self._time_text(datetime.now())
        tag = self._new_msg_tag("user", shown)
        if shown:
            content = self.text.get("1.0", "end-1c")
            if content and not content.endswith("\n\n"):
                self.text.insert("end", "\n", "dim")
            self.text.insert("end", "  · %s\n" % shown, "time")
        if quote:
            self.text.insert("end", "  ↩ %s\n" % quote, "quote")
        lead = "" if shown else "\n"
        self.text.insert("end", lead + "  %s  %s\n\n" % (label, body), ("user", tag))
        self.text.mark_set(end, "end-1c")
        self.text.mark_gravity(end, "left")
        self.text.configure(state="disabled")
        self.text.see("end")
        self._held_marks.append((start, end))

    def _release_held_marks(self):
        """不再追踪暂存标记（内容保留）；marks 只是引用，unset 不动文本。"""
        for start, end in self._held_marks:
            for mark in (start, end):
                try:
                    self.text.mark_unset(mark)
                except tk.TclError:
                    pass
        self._held_marks = []

    def _remove_held_display(self):
        """取回暂存时，把聊天区里那几条消息一并撤回，不留"已发送"的假象。"""
        if not self._held_marks:
            return
        self.text.configure(state="normal")
        for start, end in self._held_marks:
            try:
                self.text.delete(start, end)
            except tk.TclError:
                pass
        self.text.configure(state="disabled")
        self._release_held_marks()

    def _finish_hold(self, batch_id=None, session_id=None):
        bundle = self.held.bundle()
        if ((batch_id is not None and batch_id != bundle["batch_id"])
                or (session_id is not None and session_id != bundle["session_id"])):
            raise ValueError("暂存批次或会话已变化，请刷新后再点击")
        if bundle["handed"]:
            raise ValueError("上次已经移交，结果请先核对；需要重发时在电脑取回输入框")
        if self.busy or self.engine.busy or self._ask_pending is not None:
            raise ValueError("当前任务还没结束，消息仍在暂存，请稍后点击")
        if self.entry.get().strip() or self.workspace.paths:
            raise ValueError("电脑输入框还有草稿或附件，请先发送到暂存区，再点击发完")
        if (self.engine.session or {}).get("id") != bundle["session_id"]:
            raise ValueError("请先回到暂存消息的原会话")
        # 跨天也明确接续原会话，不把这批话误送到新的一天。
        self.engine.load_session(bundle["session_id"])
        self.held.mark(bundle["batch_id"], True)
        try:
            # 聊天区里这批消息已逐条显示过，只把合并文本交给模型和手机端，不再回显一条长消息。
            accepted = self._submit_turn(bundle["text"], bundle["payload"], bundle["text_only"],
                                          origin=bundle["origin"], image_paths=bundle["paths"],
                                          echo_user=False)
        except Exception:
            # 是否启动未知时保持已移交状态，防止重启后无意重放。
            self._refresh_hold()
            raise
        if accepted:
            self.held.complete(bundle["batch_id"])
            self._release_held_marks()      # 消息留在对话里，成为正常聊天
        else:
            self.held.mark(bundle["batch_id"], False)
        self._refresh_hold()
        return {"ok": bool(accepted), "message": "已按顺序交给 Coco，统一回复" if accepted else "本次未送出，消息仍在暂存"}

    def _finish_hold_ui(self):
        try:
            self._finish_hold()
        except (ValueError, RuntimeError, OSError) as exc:
            from .logsetup import redact
            self._append("\n  %s\n" % redact(str(exc)), "dim")

    def _hold_finish_ready(self) -> bool:
        """有没有「可以说完了」的资格：暂存开着、有货、且没在等别的事。"""
        state = self.held.snapshot()
        if not state["count"] or state["handed"]:
            return False
        if self._ask_pending is not None:
            return False
        return not (self.entry.get().strip() or self.workspace.paths)

    def _finish_hold_key(self) -> bool:
        """Enter（等我说完开启 + 输入框为空）= 发完了，回复。"""
        if not self._hold_finish_ready():
            return False
        self._finish_hold_ui()
        return True

    def _take_back_hold(self):
        try:
            if self._draft_job.busy:
                raise ValueError("草稿正在保存，请稍后再取回暂存消息")
            if self.entry.get().strip() or self.workspace.paths or self._ask_pending is not None:
                raise ValueError("请先处理输入框中的草稿、附件或确认问题")
            bundle = self.held.bundle()
            if bundle["handed"]:
                from tkinter import messagebox
                if not messagebox.askyesno("先核对上次结果", "这批消息上次已移交，重发可能重复执行。已核对任务记录，仍要取回？", parent=self.root):
                    return
            self.entry.insert(0, bundle["text"])
            self.workspace.add_files([Path(p) for p in bundle["paths"]])
            self.workspace.text_only_next = bundle["text_only"]
            self._save_draft()
            self.held.complete(bundle["batch_id"])
            self._remove_held_display()
            self._refresh_hold()
        except (ValueError, OSError) as exc:
            self._append("\n  %s\n" % exc, "dim")

    def submit(self, from_voice: bool = False) -> None:
        if self._capturing:
            return
        if not getattr(self, "_input_ready", True):
            return
        text = self.entry.get().strip()
        if text:
            self.stop_speaking()        # 用户开始下一段消息，上一段朗读立即作废
        if text and not self._hold_state["enabled"] and self._handle_recording_command(text):
            return  # 即使模型正忙或正在等提问回答，也能停止录屏
        if self._ask_pending is not None:
            self._answer_ask(self.entry.get())      # 正在提问：这行字是回答
            return
        call = getattr(self, "voice_call", None)
        if text and call is not None and call.active:
            call.stop()
            text = self.entry.get().strip()
        if not text:
            return
        if self._hold_state["enabled"]:
            try:
                held_text, quote = self._apply_reply(text)
                self._hold_add(held_text, quote + self.workspace.prompt(text),
                               self.workspace.text_only_next, self.workspace.paths)
            except ValueError as exc:
                self._append("\n  %s\n" % exc, "dim")
                return
            self.entry.delete(0, "end")
            self.workspace.reset_input()
            return
        if getattr(self, "phase2", None) is not None and self.phase2.handle_local(text):
            return
        if self.busy:
            if getattr(self, "phase1", None) is not None:
                try:
                    queued_text, quote = self._apply_reply(text)
                    self.phase1.enqueue(queued_text, quote + self.workspace.prompt(text),
                                         self.workspace.text_only_next, self.workspace.paths)
                except Exception as exc:
                    from .logsetup import redact
                    self._append("\n  排队未完成：%s\n" % redact(str(exc)), "err")
                    return
                self.entry.delete(0, "end")
                self.workspace.reset_input()
                return
            self._append("\n  上一轮还在跑，按 %s 可以先中断。\n"
                         % (pretty_combo(self._keys.get("abort", "")) or "中断键"), "dim")
            return
        if self.workspace.handle_local(text):
            return
        sent_text, quote = self._apply_reply(text)
        payload = quote + self.workspace.prompt(text)
        self.entry.delete(0, "end")
        submitted = self._submit_turn(sent_text, payload, self.workspace.text_only_next)
        if not submitted:
            self.entry.insert(0, text)
        else:
            self.workspace.reset_input()

    def _submit_turn(self, text, payload, text_only=False, *, origin="desktop", image_paths=None, screen=False, echo_user=True, realtime_voice=False):
        if origin == "desktop" and self._handle_pet_command(text):
            return True
        self._turn_realtime_voice = realtime_voice
        if echo_user:
            shown = self._append_time_line(datetime.now())
            self._echo_user(text, self._new_msg_tag("user", shown), tight=bool(shown))
        self.mobile_bridge.note("user", text)
        self._cur = "user"
        self._turn_seq += 1
        self._proc_tag = "proc%d" % self._turn_seq
        self._proc_start = None
        self._tool_count = 0
        self._reply_buf = ""
        self._msg_tag = None          # 本轮助手消息的 tag，首段输出时创建
        self._turn_time_shown = False  # 本轮助手时间行只画一次
        self._set_busy(True)
        if getattr(self, "phase2", None) is not None:
            from .vision import IMAGE_SUFFIXES
            paths = self.workspace.paths if image_paths is None else image_paths
            pictures = [p for p in paths if Path(p).suffix.lower() in IMAGE_SUFFIXES] if origin == "desktop" else []
            submitted = self.engine.submit(payload, text_only=text_only, request_text=text,
                                           origin=origin, image_paths=pictures, screen=screen, trusted_feedback=origin == "mobile", background=True,
                                           realtime_voice=realtime_voice)
        else:
            submitted = (self.engine.submit(payload, text_only=True) if text_only else self.engine.submit(payload))
        if not submitted:
            self._append("  没送出去，稍后再试。\n", "dim")
            self._set_busy(False)
        return submitted

    def _mobile_snapshot(self):
        from .logsetup import redact
        recorder = self.plugins.recorder
        held = self._hold_state
        messages = self.mobile_bridge.messages()
        session = getattr(self.engine, "session", None)
        session_id = str((session or {}).get("id", ""))
        if session_id != self._mobile_session_id:
            self.mobile_bridge.clear()
            self._mobile_session_id = session_id
            messages = []
        if not messages and isinstance(session, dict):
            for message in (session.get("messages") or [])[-30:]:
                if message.get("role") in ("user", "assistant") and message.get("text"):
                    self.mobile_bridge.note(message["role"], message["text"])
            messages = self.mobile_bridge.messages()
        question = ""
        if self._ask_pending is not None:
            pending = self._ask_pending
            current = pending["questions"][pending["index"]] or {}
            question = str(current.get("question") or "请回答电脑上的问题")
            for index, option in enumerate(current.get("options") or []):
                if isinstance(option, dict):
                    question += "\n%d. %s" % (index + 1, option.get("label", ""))
        return {"busy": self.busy or self.engine.busy, "status": self.status_var.get(), "messages": messages, "question": question,
                "question_id": (self._ask_pending.get("id", "legacy") + ":" + str(self._ask_pending["index"])) if self._ask_pending else "",
                "session_id": session_id, "task_id": str(getattr(self.engine, "_task_id", "") or ""),
                "session_title": redact(str((session or {}).get("title", "")))[:100],
                "interaction": self.interaction_options(),
                "held": {**{k: v for k, v in held.items() if k != "items"},
                         "items": [{"text": r["text"], "origin": r["origin"]} for r in held["items"]]},
                "origin": getattr(self.engine, "_origin", "desktop") if isinstance(getattr(self.engine, "_origin", "desktop"), str) else "desktop",
                "queue_count": getattr(self.phase1, "queue_count", 0),
                "mobile_version": "1.1.0", "capabilities": {"history": True, "voice": True, "learning": True},
                "recording": {"enabled": self.plugins.enabled["screen_recording"], "active": recorder.active,
                              "state": recorder.state, "seconds": recorder.elapsed}}

    def _mobile_message(self, text, session_id="", question_id="", *, control=False):
        if question_id:
            current_question = (self._ask_pending.get("id", "legacy") + ":" + str(self._ask_pending["index"])) if self._ask_pending else ""
            if question_id != current_question:
                return {"ok": False, "error": "问题已变化，请刷新后回答；这条回答未执行"}
        current = str((self.engine.session or {}).get("id", ""))
        if session_id and session_id != current:
            if self.busy or self.engine.busy or self._ask_pending is not None:
                return {"ok": False, "error": "另一段对话仍在执行，请结束或中断后再继续历史会话"}
            held = self.held.snapshot()
            if self.entry.get().strip() or self.workspace.paths or (held["count"] and session_id != held["session_id"]):
                return {"ok": False, "error": "电脑有未发送草稿或附件，请先处理后再切换历史会话"}
            self.mobile_sessions.read(session_id)
            data = self.engine.load_session(session_id)
            self._clear()
            self._replay_session(data)
            self.mobile_bridge.clear()
            self._mobile_session_id = None
        self.stop_speaking()
        if self._ask_pending is None and not control and self.held.snapshot()["enabled"]:
            try:
                self._hold_add(text, text, origin="mobile")
                return {"ok": True, "held": True, "message": "已暂存，等你点击“发完了，回复”"}
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        reply = self.plugins.handle_text(text)
        if reply is not None:
            self.mobile_bridge.note("user", text)
            self.mobile_bridge.note("assistant", reply)
            self._append("\n  手机  %s\n  %s\n" % (text, reply), "dim")
            self._refresh_recording_indicator()
            return {"ok": True}
        if self._ask_pending is not None:
            draft, state = self.entry.get(), self.entry.cget("state")
            pending, index = self._ask_pending, self._ask_pending["index"]
            try:
                self.entry.configure(state="normal")
                self._answer_ask(text)
            finally:
                if self._ask_pending is pending:
                    self.entry.delete(0, "end")
                    self.entry.insert(0, draft)
                self.entry.configure(state=state)
            accepted = self._ask_pending is not pending or pending["index"] != index
            if accepted:
                self.mobile_bridge.note("user", text)
            return {"ok": accepted, "error": "请选择问题中的选项或按要求填写" if not accepted else ""}
        if self.busy:
            if self.phase1 is not None:
                self.phase1.enqueue(text, text, origin="mobile")
                return {"ok": True, "queued": True, "message": "已排队；当前任务结束后处理"}
            return {"ok": False, "error": "电脑上一个任务仍在执行；可以先中断任务"}
        from .personal import parse_reminder
        reminder = parse_reminder(text)
        if reminder is not None:
            self.workspace.store.add_reminder(**reminder)
            reply = "已保存：%s · %s" % (reminder["title"], self.workspace._when(reminder))
            self.mobile_bridge.note("user", text)
            self.mobile_bridge.note("assistant", reply)
            self._append("\n  手机  %s\n  %s\n" % (text, reply), "ok")
            return {"ok": True}
        submitted = self._submit_turn(text, text, origin="mobile")
        return {"ok": bool(submitted), "error": "电脑暂未接受任务，请稍后再试" if not submitted else ""}

    def _handle_mobile_request(self, command):
        future = command["future"]
        if not future.set_running_or_notify_cancel():
            return
        action = command.get("action")
        try:
            if not self.mobile_settings.get("enabled", False):
                result = {"ok": False, "error": "电脑已关闭手机连接"}
            elif action == "state":
                result = self._mobile_snapshot()
            elif action == "message":
                result = self._mobile_message(command["payload"]["text"], command["payload"].get("session_id", ""), command["payload"].get("question_id", ""))
            elif action == "sessions":
                result = self.mobile_sessions.list(command["payload"].get("offset", 0))
            elif action == "session":
                result = self.mobile_sessions.view(command["payload"]["session_id"], command["payload"].get("before"))
            elif action == "interaction":
                result = {"options": self.interaction_options(), "feedback": self.engine.interaction.feedback_items()}
            elif action == "inner":
                from .inner_state import snapshot
                result = snapshot(self.engine)
            elif action in ("growth_options", "growth_decide", "growth_edit", "growth_undo", "growth_request"):
                from .inner_state import manage
                result = manage(self.engine, action, command["payload"])
            elif action == "hold_set":
                self.held.set_enabled(command["payload"].get("enabled"))
                if command["payload"].get("enabled"):
                    self.engine.idle_memory.stop()
                    self.engine.proactive.stop()
                self._refresh_hold()
                result = {"ok": True}
            elif action == "hold_finish":
                result = self._finish_hold(command["payload"].get("batch_id", ""), command["payload"].get("session_id", ""))
            elif action == "interaction_quiet":
                from .interaction import quiet_today
                quiet_today(self.interaction_settings_path())
                self.engine.proactive.stop()
                result = {"ok": True, "message": "今天不主动打扰，原有到点提醒照常"}
            elif action == "interaction_save":
                from .interaction import save_options
                result = {"ok": True, "options": save_options(self.interaction_settings_path(), command["payload"].get("options", {}))}
            elif action == "interaction_feedback":
                payload = command["payload"]
                self.engine.interaction.feedback(str((self.engine.session or {}).get("id", "")), payload.get("category"), payload.get("note", ""))
                result = {"ok": True, "message": "反馈已记录，可在交流设置中撤回"}
            elif action == "interaction_undo":
                self.engine.interaction.dismiss_feedback(command["payload"].get("id"))
                result = {"ok": True}
            elif action == "learning":
                from .preferences import read_settings
                result = {"enabled": read_settings(self.engine.preferences.path).get("learning_enabled", True),
                          "items": self.engine.learning.items()[:150],
                          "memory": [{key: (str(item[key])[:1200] if key == "body" else item[key]) for key in ("id", "title", "category", "body")} for item in self.engine.knowledge.notes()[:60]]}
            elif action.startswith("personal_memory"):
                rag = self.engine.knowledge.rag
                if rag is None:
                    raise ValueError("个人记忆库未启用")
                payload = command["payload"]
                if action == "personal_memory_search":
                    # 嵌入推理在工作线程中执行，不能阻塞Tk的事件处理。
                    def search_job():
                        try:
                            value = rag.manage(action, payload)
                        except Exception:
                            value = {"ok": False, "error": "本机检索暂未完成，请稍后重试"}
                        future.set_result(value)
                    threading.Thread(target=search_job, daemon=True, name="phone-personal-search").start()
                    return
                else:
                    result = rag.manage(action, payload)
            elif action in ("learning_decide", "learning_revise", "learning_archive", "learning_undo", "learning_enabled"):
                payload = command["payload"]
                if action == "learning_enabled":
                    from .preferences import update_settings
                    if type(payload.get("enabled")) is not bool:
                        raise ValueError("学习开关无效")
                    update_settings({"learning_enabled": payload["enabled"]}, self.engine.preferences.path)
                else:
                    item_id = str(payload.get("id", ""))
                    item = self.engine.learning.get(item_id)
                    if action == "learning_revise":
                        if item["kind"] == "核心设定" and payload.get("confirmed_core") is not True:
                            raise ValueError("核心身份、关系和称呼需要单独确认")
                        self.engine.learning.revise(item_id, payload.get("body", ""), scope=payload.get("scope"),
                                                    condition=payload.get("condition"), valid_until=payload.get("valid_until", ""),
                                                    review_at=payload.get("review_at", ""))
                    elif action == "learning_decide":
                        if item["kind"] == "核心设定" and payload.get("approve") is True and payload.get("confirmed_core") is not True:
                            result = {"ok": False, "error": "核心身份、关系和称呼需要单独确认"}
                            future.set_result(result)
                            return
                        self.engine.learning.decide(item_id, payload.get("approve") is True)
                    elif action == "learning_archive":
                        self.engine.learning.archive(item_id)
                    else:
                        self.engine.learning.undo(item_id)
                result = {"ok": True, "message": "学习设置已更新，两端共用"}
            elif action in ("start_recording", "stop_recording"):
                result = self._mobile_message("开始录屏" if action == "start_recording" else "结束录屏", control=True)
            elif action == "abort":
                payload = command["payload"]
                current_session = str((self.engine.session or {}).get("id", ""))
                current_task = str(getattr(self.engine, "_task_id", "") or "")
                if ((payload.get("session_id") and payload["session_id"] != current_session)
                        or (payload.get("task_id") and payload["task_id"] != current_task)):
                    result = {"ok": False, "error": "当前任务已经变化，请刷新后重新中断"}
                else:
                    active = self.busy or self.engine.busy or self._ask_pending is not None
                    self._cancel_ask("已从手机中断")
                    self.engine.abort()
                    self._abort()
                    result = {"ok": True, "message": "已请求中断，正在停止后续操作" if active else "当前没有执行中的任务"}
            elif action == "stop_speech":
                self.stop_speaking()
                result = {"ok": True, "message": "电脑语音播报已停止"}
            elif action == "new_session":
                if self.busy or self._ask_pending is not None or self.entry.get().strip() or self.workspace.paths or self.held.snapshot()["count"]:
                    result = {"ok": False, "error": "请先处理当前任务、电脑草稿或附件再开新对话"}
                else:
                    self.engine.new_session()
                    self.mobile_bridge.clear()
                    self._clear()
                    result = {"ok": True, "message": "新对话已准备好"}
            else:
                result = {"ok": False, "error": "不支持的操作"}
        except ValueError as exc:
            from .logsetup import redact
            result = {"ok": False, "error": redact(str(exc)) if action in ("hold_set", "hold_finish") or action.startswith(("personal_memory", "learning_", "growth_")) else "电脑未能完成操作，请查看 Coco 状态后重试"}
        except Exception:  # noqa: BLE001  不把模型配置或凭据放入 HTTP 错误
            result = {"ok": False, "error": "电脑未能完成操作，请查看 Coco 状态后重试"}
        future.set_result(result)

    # ── 提问（ask_user_question） ───────────────────────────────────────────

    def ask_questions(self, questions: list):
        """engine 线程调用：把问题交给界面，阻塞等用户回答。

        跨线程只碰 events 队列和 box（dict + Event），不碰任何 tkinter 控件。
        超时、被中断、界面收起都会返回 None——内核会退回"按现有信息继续"。
        """
        if not questions:
            return None
        box = {"answers": None, "done": threading.Event()}
        self.events.put({"type": "ask", "questions": list(questions), "box": box})

        timeout = float((self.settings or {}).get("ask_timeout_seconds", 90) or 90)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if box["done"].wait(0.2):
                return box["answers"]
            if getattr(self.engine, "aborted", False):
                self.events.put({"type": "ask_cancel", "reason": "已中断"})
                return None
        self.events.put({"type": "ask_cancel", "reason": "等太久了，先按现有信息继续"})
        return None

    def _show_ask(self, questions: list, box: dict) -> None:
        if not self.visible():
            self.show()
        self._ask_pending = {"box": box, "questions": list(questions),
                             "index": 0, "answers": {}, "draft": self.entry.get(), "id": str(time.monotonic_ns())}
        self._ask_show_current()

    def _ask_show_current(self) -> None:
        pending = self._ask_pending
        if pending is None:
            return
        if pending["index"] >= len(pending["questions"]):
            self._resolve_ask(dict(pending["answers"]))
            return

        question = pending["questions"][pending["index"]] or {}
        text = str(question.get("question") or "").strip()
        header = str(question.get("header") or "").strip()
        options = [opt for opt in (question.get("options") or []) if isinstance(opt, dict)]
        multi = bool(question.get("multi_select"))
        detail_tag = "askdetail_%s_%d" % (pending["id"], pending["index"])
        pending["detail_tag"] = detail_tag
        pending["detail_header"] = header or "提问"

        prefix = "❓ %s\n" % header if header else "❓ "
        self._append("\n  " + prefix, "ask", extra=detail_tag)
        self._append("     %s\n" % text, "ask", extra=detail_tag)
        for index, option in enumerate(options, 1):
            label = str(option.get("label") or "").strip()
            desc = str(option.get("description") or "").strip()
            line = "     %d. %s" % (index, label)
            if desc:
                line += "　—　%s" % desc
            self._append(line + "\n", "dim", extra=detail_tag)

        if options:
            hint = "选 1-%d 后回车，也可直接输入" % len(options)
            if multi:
                hint = "可多选：1,3 这样写"
        else:
            hint = "直接输入回答"
        self.status_var.set("❓ %s（Esc 取消）" % hint)
        self.entry.delete(0, "end")
        self.entry.focus_set()

        if getattr(self, "voice_call", None) is not None:
            self.voice_call.question_shown(question)

    def _answer_ask(self, text: str) -> None:
        pending = self._ask_pending
        if pending is None:
            return
        question = pending["questions"][pending["index"]] or {}
        options = [opt for opt in (question.get("options") or []) if isinstance(opt, dict)]
        value = parse_ask_input(text, options, bool(question.get("multi_select")))
        if value is None:
            self._append("  看不懂这个选择，再试一次。\n", "dim", extra=pending.get("detail_tag"))
            self.entry.delete(0, "end")
            return

        if getattr(self, "voice_call", None) is not None:
            self.voice_call.question_answered()

        shown = value if isinstance(value, str) else "、".join(str(v) for v in value)
        self._append("  → %s\n" % shown, "ok", extra=pending.get("detail_tag"))
        self._collapse_ask(shown)
        qid = question.get("id") or question.get("question")
        pending["answers"][qid] = value
        pending["index"] += 1
        self.entry.delete(0, "end")
        self._ask_show_current()

    def _collapse_ask(self, result: str) -> None:
        """当前问题回答后立即收起明细，保留独立可展开的结果。"""
        pending = self._ask_pending
        tag = pending.get("detail_tag") if pending else None
        ranges = self.text.tag_ranges(tag) if tag else ()
        if not ranges:
            return
        summary_tag = "summary_" + tag
        answer = " ".join(str(result).split())
        if len(answer) > 70:
            answer = answer[:70] + "…"
        label = "  ▸ %s · %s（点击查看详情）\n" % (pending["detail_header"], answer)
        self.text.configure(state="normal")
        self.text.insert(ranges[0], label, ("dim", summary_tag))
        self.text.tag_configure(tag, elide=True)
        self.text.tag_bind(summary_tag, "<Button-1>", lambda _e, t=tag: self._toggle_elide(t))
        self.text.tag_bind(summary_tag, "<Enter>", lambda _e: self.text.configure(cursor="hand2"))
        self.text.tag_bind(summary_tag, "<Leave>", lambda _e: self.text.configure(cursor="xterm"))
        self.text.configure(state="disabled")

    def _resolve_ask(self, answers: dict) -> None:
        pending, self._ask_pending = self._ask_pending, None
        if pending is None:
            return
        pending["box"]["answers"] = answers or None
        pending["box"]["done"].set()
        self.entry.delete(0, "end")
        self.entry.insert(0, pending.get("draft", ""))
        self.status_var.set("继续处理中" if self.busy else "待命")

    def _cancel_ask(self, reason: str) -> None:
        pending, self._ask_pending = self._ask_pending, None
        if pending is None:
            return
        pending["box"]["answers"] = None
        pending["box"]["done"].set()
        self.entry.delete(0, "end")
        self.entry.insert(0, pending.get("draft", ""))
        self.status_var.set("继续处理中" if self.busy else "待命")
        self._append("\n  （%s，这一轮按现有信息继续）\n" % reason, "dim")

    # ── 语音 ────────────────────────────────────────────────────────────────

    def trigger_voice(self) -> None:
        """语音热键的统一入口：先把面板亮出来，再开录。

        Alt+F2 现在是全局热键，面板可能正收着；看不见状态就会显得"没反应"，
        所以先 show 再录。0.45 秒内的重复触发直接忽略（全局热键与窗口内绑定
        理论上不会同时生效，这里是保险，也顺带挡住手抖连按）。
        """
        now = time.monotonic()
        if now - getattr(self, "_last_voice_ts", 0.0) < 0.45:
            return
        self._last_voice_ts = now
        if not self.visible():
            self.show()
        self.start_voice()

    def start_voice(self) -> None:
        call = getattr(self, "voice_call", None)
        if call is not None and call.active:
            call.interrupt()
            return
        """从麦克风听一句，识别成文字后直接提交。"""
        if self._recording:
            self._voice_cancel.set()
            self._voice_generation += 1
            self._recording = False
            self.status_var.set("已取消本次录音，识别结果不会发送")
            return
        if self._ask_pending is not None:
            self.status_var.set("先回答上面的问题（Esc 可取消）")
            return
        from . import voice
        self.stop_speaking()
        seconds = int(self.voice_settings.get("record_seconds", 6))
        self._recording = True
        self._voice_cancel = threading.Event()
        self._voice_generation += 1
        voice_generation = self._voice_generation
        voice_cancel = self._voice_cancel
        self.status_var.set("🎤 正在听…说完停一下就行")
        self._tray_status("Coco 管家 · 正在听…")

        def worker() -> None:
            error = ""
            text = ""
            try:
                # UI 线程已取消整条朗读，再等音频设备静下来。
                time.sleep(0.12)
                text = voice.listen(seconds, on_status=self._voice_stage, should_stop=voice_cancel.is_set)
            except Exception as exc:  # noqa: BLE001
                error = "%s: %s" % (type(exc).__name__, exc)
            self.events.put({"type": "voice_text", "text": text, "error": error, "generation": voice_generation})

        threading.Thread(target=worker, daemon=True, name="asr").start()

    def _voice_stage(self, text: str) -> None:
        """识别链路的分段状态（听 → 上传 → 本地转写），来自 worker 线程。"""
        if text:
            self.events.put({"type": "voice_stage", "text": text})

    def _on_voice_text(self, text: str, error: str = "") -> None:
        self._recording = False
        if not self.busy:
            self._set_busy(False)
        else:
            self.status_var.set("正在执行任务…")
            self._tray_status("Coco 管家 · 正在执行…")
        if error:
            self._append("\n  ⚠ 语音识别失败：%s\n" % error, "err")
            return
        if not text:
            self._append("\n  没听清，再说一次？\n", "dim")
            return
        self._append("\n  🎤 " + text + "\n", "dim")
        if self._handle_pet_command(text):
            return
        if self._handle_recording_command(text):
            return
        if self._ask_pending is not None:
            draft = self._ask_pending.get("draft", "")
            self._ask_pending["draft"] = draft + ("\n" if draft else "") + text
            self._append("\n  识别文字已加入原草稿；请先处理当前问题。\n", "dim")
            return
        draft = self.entry.get()
        self.entry.delete(0, "end")
        self.entry.insert(0, draft + ("\n" if draft else "") + text)
        if draft or self.interaction_options()["voice_review"]:
            self.status_var.set("识别文字已保留，请校对后发送")
            self.entry.focus_set()
        else:
            self.submit(from_voice=True)

    def _speak_reply_now(self) -> None:
        """把整段回答排队读出来——按句子切分，边读边合成，不再截断 500 字。"""
        if getattr(self, "_turn_realtime_voice", False) or (getattr(self, "voice_call", None) and self.voice_call.active):
            return
        if self.workspace.alert_active:
            return  # 到点提醒优先；回答仍保留文字
        if not self._voice_output or not self._reply_buf.strip():
            return
        self.speak_text(self._reply_buf)

    def speak_text(self, content: str, alarm: bool = False) -> None:
        """朗读指定文字；到点提醒可先播放一次铃声。"""
        text = speech_text(content)
        if not text:
            return
        from . import voice

        self.stop_speaking()
        if not alarm:
            self._last_spoken = text
            self._speech_remaining = text
        generation = self._speak_gen
        self._speaking = True
        self._pet_audio_playing = False
        self._refresh_speech_btn()

        def cancelled() -> bool:
            # 只认"朗读代次"：stop_speaking / 新回答 / 中断都会把 _speak_gen 加一。
            # 别再碰 self._abort——它是同名方法，不是 Event（2026-10-23 踩过：
            # 这里一句 .is_set() 让整个 tts-synth 线程每轮都崩，表现成"静音"）。
            return self._speak_gen != generation

        def progress(remaining):
            if not alarm and not cancelled():
                self._speech_remaining = remaining

        def playback(active):
            if not cancelled():self._pet_audio_playing = bool(active)

        def worker() -> None:
            try:
                if cancelled():
                    return
                if alarm:
                    try:
                        voice.play_reminder_alarm(should_stop=cancelled)
                    except Exception:  # noqa: BLE001  提示音故障不妨碍语音提醒
                        if not cancelled():
                            self.events.put({"type": "reminder_alarm_error",
                                             "generation": generation})
                if cancelled():
                    return
                voice.speak_stream(
                    text,
                    voice_name=self.voice_settings.get("voice_name", ""),
                    rate=voice.conversation_rate(text, int(self.voice_settings.get("rate", 0)) + self.interaction_options()["voice_rate"]),
                    should_stop=cancelled, on_progress=progress, on_playback=playback,
                )
            except Exception:  # noqa: BLE001
                if not cancelled():
                    self.events.put({"type": "speech_error", "generation": generation})
            finally:
                self.events.put({"type": "speech_done", "generation": generation})

        threading.Thread(target=worker, daemon=True, name="tts").start()

    def stop_speaking(self) -> None:
        """只掐掉当前朗读，保留文字和正在执行的任务。"""
        was_speaking = self._speaking
        self._speak_gen += 1
        self._speaking = False
        self._pet_audio_playing = False
        self._refresh_speech_btn()
        if not was_speaking:
            return
        try:
            from . import voice
            voice.stop()
        except Exception:  # noqa: BLE001
            pass

    def _refresh_speech_btn(self) -> None:
        if self._speaking:
            self.stop_speech_btn.pack(side="right", padx=(0, 14))
        else:
            self.stop_speech_btn.pack_forget()

    def _refresh_voice_btn(self) -> None:
        on = getattr(self, "_voice_output", False)
        if self._voice_setting_var is not None:
            self._voice_setting_var.set(on)
        self.voice_btn.configure(text="🔊 语音输出" if on else "🔇 语音关闭",
                                 fg=ACCENT if on else DIM)

    def _toggle_voice_output(self) -> None:
        """开关只管"说不说"，回复永远照常显示文字。"""
        previous = self._voice_output
        self._voice_output = not self._voice_output
        if not self._voice_output:
            self.stop_speaking()
        self._refresh_voice_btn()
        try:
            from .engine import load_local_config, save_local_config
            cfg = dict(load_local_config().get("voice") or {})
            cfg["output"] = self._voice_output
            save_local_config({"voice": cfg})
        except OSError:
            self._voice_output = previous
            self._refresh_voice_btn()
            self._append("\n  语音开关保存失败，已恢复原设置。\n", "err")

    def _abort(self) -> None:
        call = getattr(self, "voice_call", None)
        if call is not None and call.active:
            call.stop()
        self._voice_cancel.set()
        self._voice_generation += 1
        self._recording = False
        self.stop_speaking()          # 中断就当"别念了"
        if getattr(self, "phase1", None) is not None:
            self.phase1.pause()
        if self.busy:
            self.engine.abort()
            self.status_var.set("正在中断…")

    def _toggle_autostart(self) -> None:
        from . import startup
        ok, message = startup.toggle()
        if self._settings_win is not None:
            self._autostart_setting_var.set(startup.is_enabled())
        self._append("\n  %s\n" % message, "ok" if ok else "err")
        try:
            if self.tray_api is not None:
                self.tray_api.notify("Coco 管家", message)
        except Exception:  # noqa: BLE001
            pass

    def _new_session(self) -> None:
        call = getattr(self, "voice_call", None)
        if call is not None and call.active:
            call.stop()
        if self.entry.get().strip() or self.workspace.paths or self.held.snapshot()["count"]:
            self._append("\n  请先处理当前草稿、附件或暂存消息，再开新会话。\n", "dim")
            return
        self.stop_speaking()
        try:
            self.engine.new_session()
            self.mobile_bridge.clear()
            self._clear()
            self._append("  已开一个新会话。\n", "dim")
        except RuntimeError as exc:
            self._append("  %s\n" % exc, "dim")

    def _clear(self, reset_input=True) -> None:
        phase1 = getattr(self, "phase1", None)
        if phase1 is not None and hasattr(phase1, "dispatch_panel"):
            phase1.dispatch_panel.clear()
        history = getattr(self, "chat_history", None)
        if history is not None:
            history.clear()
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self._release_held_marks()
        self._cur = None
        self._reply_buf = ""
        self._msg_meta = {}       # 消息标记随文本一起没了，登记表同步清空
        self._msg_tag = None
        self._last_time_day = ""
        if reset_input and hasattr(self, "workspace"):
            self.workspace.reset_input()

    def quit(self) -> bool:
        if self._quit_pending:
            return False
        if getattr(self, "voice_call", None) is not None and self.voice_call.active:
            self.voice_call.stop()  # 未提交的听写先回到草稿，再保存并退出。
        self._voice_cancel.set()
        if getattr(self, "phase1", None) is not None:
            if self._settings_win is not None and not self.phase1.can_close():
                return False
            self.phase1.closing = True
        if not self.plugins.close():
            if getattr(self, "phase1", None) is not None:
                self.phase1.closing = False
            self._append("\n  录屏仍在保存，Coco 暂未退出；请稍后再次退出。\n", "err")
            return False
        self._quit_pending = True
        text = self._ask_pending.get("draft", "") if self._ask_pending is not None else self.entry.get()
        signature = (text, tuple(str(p) for p in self.workspace.paths), self.workspace.text_only_next)

        def saved(result, error):
            self._quit_pending = False
            current = self._ask_pending.get("draft", "") if self._ask_pending is not None else self.entry.get()
            unchanged = signature == (current, tuple(str(p) for p in self.workspace.paths), self.workspace.text_only_next)
            if error is not None or not unchanged:
                if self.phase1 is not None:
                    self.phase1.closing = False
                self._append("\n  暂未退出：草稿保存失败或等待期间有新修改，请保留草稿后再次退出。\n", "err")
                return
            self._finish_quit()

        self._schedule_draft(saved)
        return False

    def _finish_quit(self):
        self._closing = True
        if getattr(self, "_pet_window", None) is not None:
            self._pet_window.hide()
        if getattr(self.engine, "pet", None) is not None:
            self.engine.pet.stop()
        if getattr(self, "voice_call", None) is not None:
            self.voice_call.stop()
        if self.phase1 is not None and hasattr(self.phase1, "agent_ui"):
            self.phase1.agent_ui.close()
        self._draft_job.close()
        if self.phase1 is not None:
            for job in (self.phase1.usage_job, self.phase1.queue_job, self.phase1.dispatch_job):
                job.close()
        watchdog = getattr(self, "_ui_watchdog", None)
        if watchdog is not None:
            watchdog.close()
        try:
            if getattr(self, "phase2", None) is not None:
                self.phase2.close()
            self.mobile_service.stop()
            self.stop_speaking()
            self.engine.abort()
        finally:
            self.workspace.close()
            self.root.destroy()
        return True

    # ── 输出 ────────────────────────────────────────────────────────────────

    def greet_after_splash(self) -> None:
        """开屏后接回当天选中的会话；空会话才展示欢迎语。"""
        try:
            session = self.engine.ensure_session()
        except Exception:  # noqa: BLE001
            self._append("  当天会话未能恢复，请稍后重试；历史记录仍保留。\n", "err")
            return
        self._clear()
        self.mobile_bridge.clear()
        if session.get("messages") or session.get("history_archive"):
            self._replay_session(session)
            return
        self._cur = "assistant"
        self._stream_text("欢迎回来，My Master！\nCoco已准备就绪，可以随时开始工作。")

    def _stream_text(self, text: str, tag: str = "assistant",
                     step: int = 2, delay: int = 24) -> None:
        self._stream_rest = text
        self._stream_tag = tag
        self._stream_step = step
        self._stream_delay = delay
        if self._stream_job:
            try:
                self.root.after_cancel(self._stream_job)
            except tk.TclError:
                pass
        self._stream_job = self.root.after(delay, self._stream_next)

    def _stream_next(self) -> None:
        rest = self._stream_rest
        if not rest:
            self._stream_job = None
            return
        piece, self._stream_rest = rest[:self._stream_step], rest[self._stream_step:]
        self._append(piece, self._stream_tag)
        self._stream_job = self.root.after(self._stream_delay, self._stream_next)

    def _append(self, chunk: str, tag: str, extra: str | None = None) -> None:
        if not chunk:
            return
        history = getattr(self, "chat_history", None)
        target = history.insert_mark if history and history.insert_mark else "end"
        at_bottom = True
        try:
            at_bottom = self.text.yview()[1] > 0.999
        except Exception:  # noqa: BLE001
            pass
        self.text.configure(state="normal")
        tags = (tag, extra) if extra else tag
        self.text.insert(target, chunk, tags)
        if at_bottom and target == "end":
            self.text.see("end")      # 你往上翻着看时，不要被流式输出拽回底部
        self.text.configure(state="disabled")

    def _append_proc(self, chunk: str, tag: str) -> None:
        """执行过程（工具调用/结果）：打上本轮专属标签，结束后整体折叠。"""
        if not chunk:
            return
        if self._proc_tag and self._proc_start is None:
            self._proc_start = self.text.index("end-1c")
        self._append(chunk, tag, extra=self._proc_tag)

    def _collapse_process(self) -> None:
        """一轮结束后，把执行过程收起来，只留一行摘要；点一下可以展开。"""
        tag, start = self._proc_tag, self._proc_start
        self._proc_tag, self._proc_start = None, None
        if not tag or start is None:
            return

        summary_tag = "sum" + tag[4:]
        if self._tool_count:
            label = "  ▸ 执行过程 %d 步（点击展开）" % self._tool_count
        else:
            label = "  ▸ 执行过程（点击展开）"

        self.text.configure(state="normal")
        self.text.insert(start, label + "\n", ("dim", summary_tag))
        self.text.configure(state="disabled")
        self.text.tag_configure(tag, elide=True)
        self.text.tag_bind(summary_tag, "<Button-1>",
                           lambda _e, t=tag: self._toggle_elide(t))
        self.text.tag_bind(summary_tag, "<Enter>",
                           lambda _e: self.text.configure(cursor="hand2"))
        self.text.tag_bind(summary_tag, "<Leave>",
                           lambda _e: self.text.configure(cursor="xterm"))
        self.text.see("end")

    def _toggle_elide(self, tag: str) -> None:
        hidden = str(self.text.tag_cget(tag, "elide")) in ("1", "True", "true")
        self.text.tag_configure(tag, elide=not hidden)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        if busy:
            self._phase_status = "正在回应"
            self.status_var.set("正在回应…")
            self._tray_status("Coco 管家 · 正在执行…")
            self._spin()
        else:
            if self._thinking_job:
                self.root.after_cancel(self._thinking_job)
                self._thinking_job = None
            self.status_var.set(getattr(self, "_last_result", "待命"))
            self._tray_status("Coco 管家 · 运行中 · %s 唤出"
                              % (pretty_combo(self.current_hotkey()) or "热键"))

    def _spin(self) -> None:
        if not self.busy:
            return
        if self._ask_pending is not None:
            # 等用户回答时状态栏要留着问题提示，别被"思考中"刷掉
            self._thinking_job = self.root.after(450, self._spin)
            return
        self._thinking_tick = (self._thinking_tick + 1) % 4
        self.status_var.set(self._phase_status + "." * self._thinking_tick)
        self._thinking_job = self.root.after(450, self._spin)

    # ── 事件 ────────────────────────────────────────────────────────────────

    def _mark_experience(self, ev, stage):
        marker = getattr(self.engine, "mark_experience", None)
        token = ev.get("_experience_id")
        if callable(marker) and isinstance(token, str):
            try:
                marker(token, stage)
            except Exception:
                pass  # 可选诊断不能打断 UI。

    def _handle(self, ev: dict) -> None:
        pet = getattr(self.engine, "pet", None)
        if pet is not None:
            pet.feed(ev)
        if ev.get("type") == "voice_call_event":
            self.voice_call.handle(ev)
            return
        if ev.get("type") == "ui_job_done":
            ev["job"].complete(ev)
            return
        if ev.get("type") == "turn_session":
            self.mobile_bridge.clear()
            self._mobile_session_id = str(ev["session"].get("id", ""))
            self._clear(reset_input=False)
            self._replay_session(ev["session"])
            shown = self._append_time_line(datetime.now())
            self._echo_user(ev["text"], self._new_msg_tag("user", shown), tight=bool(shown))
            self.mobile_bridge.note("user", ev["text"])
            self._cur = "user"
            return
        self.mobile_bridge.feed(ev)
        kind = ev.get("type")
        if getattr(self.workspace, "desk", None) is not None:
            self.workspace.desk.handle(ev)
        if kind == "desk_open":
            self.workspace.open_desk()
        elif kind == "desk_enabled" and getattr(self.workspace, "desk", None) is not None:
            if not ev.get("enabled"):
                self.workspace.desk.player.stop()
            self.workspace.desk.refresh()
        elif kind == "desk_background_error":
            self._append("\n  书桌后台整理失败，已暂停；已有记录保留，请重启 Coco 后重试。\n", "err")
        for helper in (getattr(self, "phase1", None), getattr(self, "phase2", None)):
            if helper is not None:
                try:
                    helper.handle(ev)
                except Exception:
                    log.exception("界面扩展事件处理失败：%s", type(helper).__name__)
        if kind == "mobile_network":
            self._mobile_network_ready(ev.get("result") or {})
        elif kind == "recording":
            self._handle_recording_event(ev)
            if ev.get("state") in ("saved", "error"):
                self.mobile_bridge.note("system", "录屏已保存，可在控制页下载。" if ev.get("saved") else "录屏失败，请检查电脑。")
        elif kind == "file_ready":
            self.workspace.result_ready(ev["path"])
        elif kind == "files_dropped":
            self.workspace.add_files(ev.get("paths") or [])
        elif kind == "selection_ready":
            self.workspace.show_selection(ev.get("text") or "", ev.get("error") or "")
        elif kind == "personal_notice":
            self.workspace.notify(ev["notice"])
        elif kind == "personal_poll_done":
            self.workspace.schedule_poll()
        elif kind == "personal_service_error":
            self._append("\n  提醒服务发生错误，请查看日志并重启；已有记录仍保存在本机。\n", "err")
        elif kind == "voice_text":
            if ev.get("generation", self._voice_generation) != self._voice_generation:
                return
            self._on_voice_text(ev.get("text") or "", ev.get("error") or "")
        elif kind == "ask":
            self._show_ask(ev.get("questions") or [], ev.get("box") or {})
        elif kind == "ask_cancel":
            self._cancel_ask(ev.get("reason") or "已取消")
        elif kind == "voice_stage":
            text = ev.get("text") or ""
            if text:
                self.status_var.set(text)
                self._tray_status("Coco 管家 · " + text)
        elif kind == "speech_done":
            if ev.get("generation") == self._speak_gen:
                self._speaking = False
                self._refresh_speech_btn()
        elif kind == "speech_error":
            if ev.get("generation") == self._speak_gen:
                if self.workspace.alert_active:
                    self.workspace.alert_speech_failed()
                else:
                    self._append("\n  语音播报失败，请检查语音设置。\n", "err")
        elif kind == "reminder_alarm_error":
            if ev.get("generation") == self._speak_gen and self.workspace.alert_active:
                self.workspace.alert_alarm_failed()
        elif kind == "hotkey_setup":
            message = ev.get("message") or ""
            if ev.get("ok"):
                if message:
                    self._append("\n  %s\n" % message, "dim")
            else:
                self._append("\n  %s 没注册上：%s\n"
                             % (ACTION_LABELS.get(ev.get("action"), "热键"),
                                message or "未知原因"), "err")
            self.refresh_key_hints()
        elif kind == "selfcheck":
            self._render_selfcheck(ev.get("rows") or [])
        elif kind == "work_ack":
            timed = self._begin_assistant_msg()
            lead = "" if timed else "\n"
            self._append(lead + ev["text"] + "\n\n", "assistant", extra=self._msg_tag)
            self._cur = "assistant"
        elif kind == "assistant":
            timed = self._begin_assistant_msg()
            if self._cur != "assistant" and not timed:
                self._append("\n" if self._cur else "", "assistant")
            piece = ev.get("text") or ""
            self._phase_status = "正在回复"
            self._append(piece, "assistant", extra=self._msg_tag)
            if piece.strip():
                self._mark_experience(ev, "ui_text_inserted")
            self._reply_buf += piece
            self._cur = "assistant"
        elif kind == "tool_call":
            name = ev.get("name") or "?"
            args = ev.get("args") or {}
            try:
                compact = json.dumps(args, ensure_ascii=False)
            except (TypeError, ValueError):
                compact = str(args)
            if len(compact) > 160:
                compact = compact[:160] + "…"
            self._tool_count += 1
            self._append_proc("\n  ⚙ %s %s\n" % (name, compact), "tool")
            self._cur = "tool"
            self._phase_status = "执行中 · %s" % name
            self.status_var.set(self._phase_status)
        elif kind == "tool_result":
            out = str(ev.get("output") or "").strip().replace("\n", " ")
            if len(out) > 240:
                out = out[:240] + " …"
            mark = "✓" if ev.get("ok") else "✗"
            self._append_proc("    %s %s\n" % (mark, out), "ok" if ev.get("ok") else "err")
        elif kind == "status":
            text = ev.get("text") or ""
            if text and self.busy:
                self._phase_status = text
                self.status_var.set(text)
                self._mark_experience(ev, "ui_status_applied")
        elif kind == "error":
            self._append("\n  ⚠ %s\n" % ev.get("message"), "err")
            if self.busy:
                self._phase_status = "遇到问题，正在收尾"
        elif kind == "memory_notice":
            self._append("\n  %s\n" % ev.get("message", ""), "dim")
        elif kind == "usage":
            tin, tout = ev.get("input_tokens"), ev.get("output_tokens")
            if tin or tout:
                self.hint_var.set("tokens  ↑%s ↓%s" % (tin or 0, tout or 0))
        elif kind == "done":
            self._cur = None
            self._collapse_process()
            state, failures = ev.get("state", "completed"), ev.get("tool_failures", 0)
            self._last_result = {"failed": "本轮未完成", "partial": "本轮部分完成，请核对结果", "cancelled": "已中断，请核对已执行步骤"}.get(state, "待命")
            if failures:
                self._last_result = "本轮有 %d 次工具失败，请核对结果" % failures
            if state != "completed" or failures:
                self._append("\n  " + self._last_result + "。详情可在通知 / 任务中查看。\n", "err")
            self._set_busy(False)
            self._speak_reply_now()
            self.workspace.task_finished(ev)
            if getattr(self, "phase1", None) is not None:
                self.phase1.finished(ev)
            if getattr(self, "voice_call", None) is not None:
                self.voice_call.turn_finished(ev)

    def _handle_pet_command(self, text):
        from .pet_local_commands import parse
        command = parse(text)
        if command is None:
            return False
        window = getattr(self, "_pet_window", None)
        # Bare action words remain ordinary chat outside full-screen mode.
        if command.startswith("action:") and (window is None or not window.service.fullscreen):
            return False
        if command == "action:spin":
            from .pet_service import FULLSCREEN_SPIN_UNAVAILABLE
            self._append("\n  " + FULLSCREEN_SPIN_UNAVAILABLE + "\n", "dim")
            return True
        if window is None:
            self._toggle_pet()
            window = getattr(self, "_pet_window", None)
            if window is None:
                return True
        elif not window.visible:
            window.show()
        if not window.service.request_native(command):
            self._append("\n  本地控制队列繁忙，请稍后再试。\n", "dim")
        else:
            self._append("\n  已交给本地桌宠控制，不调用对话模型。\n", "dim")
        return True

    def _toggle_pet(self):
        from .pet_service import PetService
        from .pet_window import PetWindow
        if getattr(self.engine, "pet", None) is None:
            self.engine.pet = PetService(integrated=True, on_open_chat=lambda: self.commands.put("show"))
        self.engine.pet.presence_provider = self._pet_presence
        self.engine.pet.on_open_desk = lambda: self.commands.put("desk")
        window = getattr(self, "_pet_window", None)
        if window is None:
            try:
                self._pet_window = PetWindow(self.root, self.engine.pet)
            except FileNotFoundError:
                from tkinter import messagebox

                messagebox.showinfo("桌宠素材", "请先在 pet/assets/ 中安装桌宠素材。", parent=self.root)
        elif window.visible:
            window.hide()
        else:
            window.show()

    def _pet_presence(self):
        call = getattr(self, "voice_call", None)
        if call is not None and call.active and call.call is not None:
            state = call.call.session.snapshot().get("state", "")
            if state in ("speaking", "listening"):
                return state
        if self._recording:
            return "listening"
        if self._speaking and getattr(self, "_pet_audio_playing", False):
            return "speaking"
        return "thinking" if self.busy else "idle"

    def _dispatch_command(self, cmd):
        if isinstance(cmd, dict):
            if cmd.get("source") == "mobile":
                self._handle_mobile_request(cmd)
            return
        if cmd == "pet":
            self._toggle_pet()
        elif cmd == "desk":
            self.workspace.open_desk()
        elif cmd == "toggle":
            self.toggle()
        elif cmd == "voice":
            self.trigger_voice()
        elif cmd == "stop_speech":
            self.stop_speaking()
        elif cmd == "emergency_stop" and getattr(self, "phase2", None) is not None:
            self.phase2.stop()
        elif cmd == "stop_recording":
            self._stop_screen_recording()
        elif cmd == "selection":
            self.workspace.selection_from_foreground()
        elif cmd == "hold_toggle":
            self._toggle_hold_hotkey()
        elif cmd == "reminders":
            self.workspace.open_reminders()
        elif cmd == "inbox":
            self.workspace.open_inbox()
        elif cmd == "show":
            self.show()
        elif cmd == "autostart":
            self._toggle_autostart()
        elif cmd == "settings":
            self.show()
            self.open_settings()
        elif cmd == "quit":
            if self.quit():
                return

    def _drain_ui_queue(self, source, handler, limit, seconds):
        deadline = time.monotonic() + seconds
        for _ in range(limit):
            if self._closing or time.monotonic() >= deadline:
                return
            try:
                item = source.get_nowait()
            except queue.Empty:
                return
            try:
                handler(item)
            except Exception:
                # 一条事件损坏也不能使后续热键、工具确认和回复永久停摆。
                log.exception("界面队列处理失败：%s", "命令" if source is self.commands else "事件")

    def _pump(self) -> None:
        if self._closing:
            return
        try:
            # 优先处理唤出和停止；流式输出每轮都有时间和数量上限。
            self._drain_ui_queue(self.commands, self._dispatch_command, 8, .006)
            self._drain_ui_queue(self.events, self._handle, 64, .008)
            if not self._closing:
                self._pump_housekeeping()
        except Exception:
            log.exception("界面定时任务失败，下一轮继续")
        finally:
            if not self._closing:
                backlog = not self.events.empty() or not self.commands.empty()
                self.root.after(10 if backlog else 60, self._pump)

    def _pump_housekeeping(self):
        self.engine.expire_pending_review()
        now = time.time()
        if not self._quit_pending and time.monotonic() >= self._draft_check_at:
            self._draft_check_at = time.monotonic() + 2
            try:
                self._schedule_draft()
            except Exception:
                log.exception("草稿保存失败")
        self._refresh_recording_indicator()
        if getattr(self, "phase2", None) is not None:
            self.phase2.tick()
        if self._welcome_hide_at and now > self._welcome_hide_at:
            self._welcome_hide_at = 0.0
            if not self.workspace.alert_active and not self.busy and not self.entry.get().strip() and not self._hold_state["count"]:
                self.hide()
        if (self.visible() and not self.busy and not self._capturing
                and not (getattr(self, "voice_call", None) and self.voice_call.active)
                and not self.workspace.alert_active
                and self._ask_pending is None and self._history_win is None
                and self._hotkey_ok()
                and now - self._last_touch > self._auto_hide_after
                and not self._hold_state["count"]
                and not self.entry.get().strip()):
            self.hide()


    def _on_any_key(self, _event=None) -> None:
        self._last_touch = time.time()
        self._welcome_hide_at = 0.0
        if _event is not None and getattr(_event, "widget", None) == self.entry and getattr(_event, "keysym", ""):
            self.stop_speaking()

    # ── 启动 ────────────────────────────────────────────────────────────────

    def run(self) -> None:
        from .ui_health import UIWatchdog
        self._ui_watchdog = UIWatchdog(threading.get_ident())
        self._ui_watchdog.start()

        def heartbeat():
            if self._closing:
                return
            self._ui_watchdog.beat()
            self.root.after(250, heartbeat)

        self.root.after(250, heartbeat)
        try:
            self._restore_draft()
        except Exception:
            log.exception("草稿未恢复，原记录保留")
        self.root.after(60, self._pump)
        try:
            self.root.mainloop()
        finally:
            self._ui_watchdog.close()
            self._draft_job.close()
