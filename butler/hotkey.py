"""全局热键：直接用 Win32 RegisterHotKey，不装第三方库。

现在支持同时注册多个全局热键（每个动作一个 id、一个消息循环线程）：
- toggle（唤出/收起）：启动时同步注册，必须可靠；
- voice（语音输入）：启动后延迟注册，避免拖慢启动路径。

热键回调发生在各自的热键线程里，界面那边只能往队列里塞消息，不能直接碰 tkinter。
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

# 每个动作一个 id。RegisterHotKey 的 id 是按线程算的，分开写只是便于排查。
HOTKEY_IDS = {"toggle": 0xA1, "voice": 0xA2, "selection": 0xA4,
              "stop_speech": 0xA5, "emergency_stop": 0xA6, "hold_toggle": 0xA7}
_DEFAULT_ID = 0xA3

_VK_NAMES = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08,
    "`": 0xC0, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD,
    ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC,
}

_MOD_NAMES = {
    "ctrl": MOD_CONTROL, "control": MOD_CONTROL,
    "alt": MOD_ALT, "shift": MOD_SHIFT,
    "win": MOD_WIN, "windows": MOD_WIN, "meta": MOD_WIN,
}


def parse_combo(combo: str):
    """'ctrl+alt+space' -> (mods, vk)；解析失败返回 (0, None)。"""
    mods = 0
    key = None
    for raw in (combo or "").lower().replace(" ", "").split("+"):
        if not raw:
            continue
        if raw in _MOD_NAMES:
            mods |= _MOD_NAMES[raw]
        elif raw in _VK_NAMES:
            key = _VK_NAMES[raw]
        elif len(raw) == 1 and raw.isalnum():
            key = ord(raw.upper())
        elif raw.startswith("f") and raw[1:].isdigit() and 1 <= int(raw[1:]) <= 24:
            key = 0x70 + int(raw[1:]) - 1
    if key is None:
        return 0, None
    return mods, key


class HotkeyThread(threading.Thread):
    """注册一个系统级热键，按下时回调 on_fire()。"""

    def __init__(self, combo: str, on_fire, on_error=None, hotkey_id: int = _DEFAULT_ID):
        super().__init__(daemon=True, name="hotkey-%s" % (combo or "?"))
        self.combo = combo
        self.on_fire = on_fire
        self.on_error = on_error
        self.hotkey_id = hotkey_id
        self._tid = None
        self._stop = threading.Event()
        self.registered = threading.Event()

    # ── 线程体 ──────────────────────────────────────────────────────────────

    def run(self) -> None:
        mods, vk = parse_combo(self.combo)
        if vk is None:
            self._error("热键格式看不懂：%s" % self.combo)
            return
        user32 = ctypes.windll.user32
        try:
            ok = user32.RegisterHotKey(None, self.hotkey_id, mods | MOD_NOREPEAT, vk)
        except Exception as exc:  # noqa: BLE001
            self._error("热键注册异常：%s" % exc)
            return
        if not ok:
            self._error("热键 %s 注册失败（可能已被其它程序占用）" % self.combo)
            return

        self._tid = ctypes.windll.kernel32.GetCurrentThreadId()
        self.registered.set()
        msg = wintypes.MSG()
        try:
            while not self._stop.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret in (0, -1):
                    break
                if msg.message == WM_HOTKEY and msg.wParam == self.hotkey_id:
                    try:
                        self.on_fire()
                    except Exception:  # noqa: BLE001  回调不能弄死消息循环
                        pass
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            user32.UnregisterHotKey(None, self.hotkey_id)
            self.registered.clear()

    # ── 控制 ────────────────────────────────────────────────────────────────

    def stop(self) -> None:
        self._stop.set()
        if self._tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            except Exception:  # noqa: BLE001
                pass

    def _error(self, text: str) -> None:
        if self.on_error:
            try:
                self.on_error(text)
            except Exception:  # noqa: BLE001
                pass


class HotkeyManager:
    """管着若干个全局热键，支持「停掉旧的 → 注册新的 → 失败则回滚」。

    启动时如果某个热键已经被别的程序占了，会按各自的备选列表换一个，
    并把结果记在 notice 里告诉界面——总比一声不吭唤不出来强。
    """

    FALLBACKS = {
        "toggle": ("ctrl+alt+j", "ctrl+shift+space", "ctrl+alt+k", "ctrl+alt+/"),
        "voice": ("ctrl+alt+v", "ctrl+alt+f2", "ctrl+alt+m"),
        "selection": ("ctrl+alt+f8", "ctrl+shift+f8", "ctrl+alt+u"),
        "stop_speech": ("ctrl+shift+f9", "ctrl+shift+x", "ctrl+alt+x"),
        "emergency_stop": ("ctrl+shift+f12", "ctrl+alt+f10"),
        "hold_toggle": ("ctrl+f9", "alt+f9", "ctrl+shift+f9"),
    }

    # 注册成功/失败的最长等待；成功时事件会立刻被置位，只有失败才等满
    SPAWN_WAIT = 0.6

    def __init__(self, combos: dict, on_fire, on_error=None, fmt=None):
        """combos: {"toggle": "alt+f11", "voice": "alt+f2"}
        on_fire: callable(action)，在热键线程里被调用，只能往队列塞东西。
        """
        self.combos = {str(k): (v or "").strip().lower()
                       for k, v in (combos or {}).items() if v}
        self.on_fire = on_fire
        self.on_error = on_error
        self._fmt = fmt or (lambda s: s or "")
        self._threads: dict = {}
        self._notices: dict = {}
        self._lock = threading.Lock()      # start_async 与 rebind 可能同时动这张表
        self.notice = ""

    # ── 生命周期 ────────────────────────────────────────────────────────────

    def start(self, actions=("toggle",)) -> None:
        """同步注册指定动作（默认只有唤出键，最快恢复可用状态）。"""
        for action in actions:
            self._start_one(action)
        self._refresh_notice()

    def start_async(self, actions, report=None) -> None:
        """在后台线程里补注册其余热键，不阻塞启动路径。

        report(action, ok, message) 在后台线程里回调，调用方负责回到界面线程。
        """
        def work() -> None:
            for action in actions:
                ok = self._start_one(action)
                if report is not None:
                    try:
                        report(action, ok, self._notices.get(action, ""))
                    except Exception:  # noqa: BLE001
                        pass
            self._refresh_notice()

        threading.Thread(target=work, daemon=True, name="hotkey-setup").start()

    def stop(self) -> None:
        for action in list(self._threads):
            self.stop_one(action)

    def stop_one(self, action: str) -> None:
        thread = self._threads.pop(action, None)
        if thread is not None:
            thread.stop()

    def alive_of(self, action: str) -> bool:
        thread = self._threads.get(action)
        return bool(thread is not None and thread.registered.is_set())

    def alive(self) -> bool:
        return self.alive_of("toggle")

    def combo_of(self, action: str) -> str:
        """当前**真的注册上**的组合键；没注册上就返回配置里想要的那个。"""
        thread = self._threads.get(action)
        if thread is not None and thread.registered.is_set():
            return thread.combo
        return self.combos.get(action, "")

    def combo_in_use(self, combo: str, exclude: str = "") -> str:
        """这个组合键**此刻真的被哪个动作占着**？返回动作名，没有就返回空串。

        只认注册成功的线程——config 里写着但没注册上的不算占用，
        否则两个动作配同一个键时，谁都注册不了。
        """
        combo = (combo or "").strip().lower()
        if not combo:
            return ""
        for action, thread in self._threads.items():
            if action == exclude or thread is None:
                continue
            if thread.registered.is_set() and thread.combo == combo:
                return action
        return ""

    @property
    def combo(self) -> str:
        """兼容旧调用：等同 combo_of('toggle')。"""
        return self.combo_of("toggle")

    # ── 改键 ────────────────────────────────────────────────────────────────

    def rebind(self, action: str, combo: str):
        """返回 (ok, message)。失败时会把旧热键装回去，不会让你失去唤出手段。"""
        with self._lock:
            return self._rebind_locked(action, combo)

    def _rebind_locked(self, action: str, combo: str):
        combo = (combo or "").strip().lower()
        if not combo:
            return False, "组合键是空的"
        other = self.combo_in_use(combo, exclude=action)
        if other:
            return False, "%s 已经给「%s」用了，换一个" % (self._fmt(combo), other)
        if combo == self.combo_of(action) and self.alive_of(action):
            return True, ""

        old = self.combo_of(action) or self.combos.get(action, "")
        self.stop_one(action)
        time.sleep(0.25)          # 等系统把旧热键注销完，否则新注册可能冲突

        fresh = self._spawn(action, combo)
        if fresh.registered.is_set():
            self._threads[action] = fresh
            self.combos[action] = combo
            self._notices.pop(action, None)
            self._refresh_notice()
            self._persist(action, combo)
            return True, ""

        fresh.stop()
        time.sleep(0.15)
        restored = None
        if old:
            back = self._spawn(action, old)
            restored = back if back.registered.is_set() else None
        self._threads[action] = restored
        return False, "新快捷键 %s 注册不上（可能被别的程序占用），已恢复 %s" % (
            self._fmt(combo), self._fmt(old) if restored else "（无）")

    # ── 内部 ────────────────────────────────────────────────────────────────

    def _start_one(self, action: str) -> bool:
        with self._lock:
            return self._start_one_locked(action)

    def _start_one_locked(self, action: str) -> bool:
        wanted = self.combos.get(action) or ""
        if not wanted:
            return False
        if self.alive_of(action) and self.combo_of(action) == wanted:
            return True

        # 两个动作配了同一个键：先注册的那个赢，这个直接走备选
        dup = self.combo_in_use(wanted, exclude=action)
        first = None if dup else self._spawn(action, wanted)
        if first is not None:
            if first.registered.is_set():
                self._threads[action] = first
                self._notices.pop(action, None)
                return True
            first.stop()

        for alt in self.FALLBACKS.get(action, ()):
            if alt == wanted or self.combo_in_use(alt, exclude=action):
                continue
            thread = self._spawn(action, alt)
            if thread.registered.is_set():
                self._threads[action] = thread
                self.combos[action] = alt
                # 只在本次运行生效，**不写回 config.json**：悄悄改掉用户配的键，
                # 会让人以为原来那个还灵（老 bug：按 Alt+F11 没反应，其实早被换成 Ctrl+Alt+J）。
                reason = "和「%s」配重了" % dup if dup else "被别的程序占用了"
                self._notices[action] = (
                    "%s %s，这次先用 %s（配置没改，按 Ctrl+, 可永久换）"
                    % (self._fmt(wanted), reason, self._fmt(alt)))
                return True
            thread.stop()

        self._notices[action] = "%s 没抢到，请在设置里换一个" % (
            self._fmt(wanted) or "热键")
        return False

    def _spawn(self, action: str, combo: str) -> HotkeyThread:
        thread = HotkeyThread(combo, lambda: self.on_fire(action), self.on_error,
                              hotkey_id=HOTKEY_IDS.get(action, _DEFAULT_ID))
        thread.start()
        thread.registered.wait(self.SPAWN_WAIT)
        return thread

    def _refresh_notice(self) -> None:
        self.notice = "；".join(m for m in self._notices.values() if m)

    def _persist(self, action: str, combo: str) -> None:
        """把生效的组合键写回 config.json（keys.<action>，toggle 另写 hotkey）。"""
        try:
            from .engine import load_local_config, save_local_config
            cfg = load_local_config()
            keys = dict(cfg.get("keys") or {})
            keys[action] = combo
            patch: dict = {"keys": keys}
            if action == "toggle":
                patch["hotkey"] = combo
            save_local_config(patch)
        except OSError:
            pass             # 本次会话能用就行，下次启动还是旧的
