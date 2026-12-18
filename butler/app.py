"""装配层：引擎 + 覆盖层 + 全局热键（支持运行时改键）。"""
from __future__ import annotations

import ctypes
import os
import queue
import shutil
import sys
import threading
import time
import traceback
from pathlib import Path

from . import logsetup, startup
from .engine import Engine, load_local_config
from .hotkey import HotkeyManager
from .overlay import Overlay, pretty_combo
from .paths import ROOT, ensure_data_dir
from .tray import Tray


user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
user32.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
user32.MessageBoxW.restype = ctypes.c_int
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
kernel32.CreateMutexW.restype = ctypes.c_void_p

_MUTEX_NAME = "Local\\Coco_PublicDesktop_v1"
_MUTEX_HANDLE = None          # 进程活着就一直握着
ERROR_ALREADY_EXISTS = 183


def _sync_shortcut_icon(ico: Path) -> None:
    """桌面快捷方式读的是 %LOCALAPPDATA%\\CocoDesktop\\coco.ico，资产更新后跟着同步。"""
    try:
        if not ico.exists():
            return
        base = os.environ.get("LOCALAPPDATA")
        target = (Path(base) if base else Path.home()) / "CocoDesktop" / "coco.ico"
        if target.exists() and target.stat().st_size == ico.stat().st_size \
                and target.stat().st_mtime >= ico.stat().st_mtime:
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ico, target)
    except OSError:
        pass


def already_running() -> bool:
    """同名互斥体已存在，说明上一个进程还在跑。"""
    global _MUTEX_HANDLE
    handle = kernel32.CreateMutexW(None, 0, _MUTEX_NAME)
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        if handle:
            kernel32.CloseHandle(handle)
        return True
    _MUTEX_HANDLE = handle
    return False


def _enable_dpi_awareness() -> None:
    """不声明 DPI 感知的话，125% 缩放下整个界面会被系统拉伸变模糊。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass


def main(*, setup_only: bool = False) -> int:
    _enable_dpi_awareness()
    if already_running():
        user32.MessageBoxW(
            None,
            "Coco 管家已经在运行了。\n\n看屏幕右下角的托盘图标，"
            "把鼠标放上去能看到当前快捷键。",
            "Coco 管家", 0x00000040)
        return 0
    from .onboarding import ensure_setup
    if not ensure_setup(force=setup_only) or setup_only:
        return 0
    ensure_data_dir()
    (ROOT / "workspace").mkdir(exist_ok=True)
    local = load_local_config()
    log = logsetup.setup((local.get("logging") or {}).get("level", "info"))
    logsetup.install_hooks(log)
    log.info("启动 Coco 管家：pid=%d，Python %s", os.getpid(), sys.version.split()[0])

    events: "queue.Queue[dict]" = queue.Queue()
    commands: "queue.Queue[str]" = queue.Queue()

    engine = Engine(events)
    configured = local.get("keys") or {}
    hotkey = HotkeyManager(
        {
            # 默认值和 config.json 保持一致：Alt+F11 唤出、Alt+F2 语音。
            # 两个动作配成同一个键时，管理器会让后注册的那个走备选并在界面上说明。
            "toggle": configured.get("toggle") or local.get("hotkey") or "alt+f11",
            "voice": configured.get("voice") or "alt+f2",
            "selection": configured.get("selection") or "ctrl+alt+s",
            "stop_speech": configured.get("stop_speech") or "ctrl+alt+f9",
            "emergency_stop": configured.get("emergency_stop") or "ctrl+alt+f12",
            "hold_toggle": configured.get("hold_toggle") or "f9",
        },
        on_fire=lambda action: commands.put(action),
        on_error=lambda msg: events.put({"type": "error", "message": msg}),
        fmt=pretty_combo,
    )
    # 只同步注册「唤出」：它是救命键，必须最先可用，而且不会拖慢启动。
    hotkey.start(("toggle",))
    log.info("唤出热键 %s：%s", hotkey.combo_of("toggle"),
             "已注册" if hotkey.alive_of("toggle") else "注册失败")
    if hotkey.notice:
        log.warning("热键提示：%s", hotkey.notice)

    tooltip = "Coco 管家 · 运行中 · %s 唤出" % (pretty_combo(hotkey.combo) or "热键")
    ico = ROOT / "assets" / "coco.ico"
    tray = Tray(ico, tooltip, commands, autostart_check=startup.is_enabled)
    tray_ok = tray.start()
    log.info("托盘图标：%s", "创建成功" if tray_ok else "创建失败")
    if not tray_ok:
        events.put({"type": "error",
                    "message": "托盘图标没建出来（权限限制或被拦截），界面照常可用；检查 assets\\coco.ico"})
    _sync_shortcut_icon(ico)

    # 面板先建好（不显示），开屏期间就完成布局，退场时不用再等
    overlay = Overlay(engine, events, commands, local.get("ui") or {},
                      hotkey_api=hotkey, tray_api=tray,
                      voice_settings=local.get("voice") or {},
                      plugin_settings=local.get("plugins") or {},
                      mobile_settings=local.get("mobile") or {})
    overlay.tray_ok = tray_ok
    logsetup.attach_tk(overlay.root, log)

    # data 目录收一收：会话 / 截图 / 语音临时文件按天数归档，后台跑，不挡启动
    def _housekeeping() -> None:
        try:
            from . import housekeeping
            stats = housekeeping.rotate()
            if stats.get("moved"):
                log.info("data 轮转：%s", stats.get("kinds"))
        except Exception:  # noqa: BLE001
            log.exception("data 轮转失败")

    threading.Thread(target=_housekeeping, daemon=True, name="housekeeping").start()

    # SenseVoice 首次加载要 1~2 秒。后台先热一下，第一次按语音键就不用等模型；
    # 只在识别链路真的会用到它时加载，避免白占 230 MB 内存。
    def _warm_sensevoice() -> None:
        try:
            from . import asr_sensevoice, voice
            if voice.asr_mode() not in ("auto", "sensevoice"):
                return
            if not asr_sensevoice.ready():
                return
            asr_sensevoice.recognizer()
            log.info("语音：SenseVoice 已预热")
        except Exception:  # noqa: BLE001
            log.exception("SenseVoice 预热失败（不影响手工选择其他引擎）")

    threading.Thread(target=_warm_sensevoice, daemon=True, name="asr-warm").start()

    # 语音热键放到事件循环起来之后再注册：它要走一遍备选组合，
    # 放在启动路径上会把开屏交接推迟（见转接文档第 13 节第 3 条）。
    # 回调跑在热键线程里，只允许往 events 队列塞东西，界面状态一律回 Tk 线程处理。
    def _register_voice_hotkey() -> None:
        def report(action: str, ok: bool, message: str) -> None:
            log.info("语音热键 %s：%s %s", action, "已注册" if ok else "注册失败",
                     message or "")
            events.put({"type": "hotkey_setup", "action": action,
                        "ok": ok, "message": message})

        hotkey.start_async(("voice", "selection", "stop_speech", "emergency_stop", "hold_toggle"),
                           report=report)

    overlay.root.after(400, _register_voice_hotkey)
    overlay.root.after(450, overlay.workspace.start)
    if (local.get("mobile") or {}).get("enabled", False):
        overlay.root.after(650, overlay._start_mobile_service)

    # 启动开屏：播完（或跳过）后直接进对话界面。失败就静默跳过，不影响启动。
    splash_played = False
    splash_started = time.time()
    try:
        from . import splash as splash_mod
        splash_played = splash_mod.show(local.get("splash") or {},
                                        before_close=overlay.reveal_passive)
    except Exception:  # noqa: BLE001
        log.exception("开屏异常，已跳过")
    log.info("开屏：%s，耗时 %.1fs", "播放完成" if splash_played else "未播放",
             time.time() - splash_started)

    if splash_played:
        overlay.activate()                 # 浏览器退场后再抢前台和键盘
    elif tray_ok and not bool(local.get("show_on_start", True)):
        overlay.hide()
    else:
        overlay.show(welcome=True)

    try:
        overlay.run()
    except KeyboardInterrupt:
        pass
    finally:
        desk = getattr(overlay.workspace, "desk", None)
        if desk is not None:
            desk.player.stop()
        if getattr(engine, "pet", None) is not None:
            engine.pet.stop()
        overlay.mobile_service.stop()
        if not overlay.plugins.close():
            log.error("退出时录屏仍未完成保存，请检查 data/recordings 中的中间文件")
        tray.stop()
        hotkey.stop()
    return 0


def headless(prompt: str) -> int:
    """不开界面跑一轮，用于排错：python run.py --once "现在几点"。"""
    # 排错那一轮也必须进日志，否则出问题时 app.log 里一片空白。
    log = logsetup.setup()
    logsetup.install_hooks(log)

    events: "queue.Queue[dict]" = queue.Queue()
    engine = Engine(events)
    # 必须开新会话：Engine 默认接 mtime 最新的那份，也就是你此刻正在聊的会话，
    # 一行 --once 就能把它顶乱（2026-10-23 踩过）。
    session = engine.new_session()
    log.info("headless 单轮：新建会话 %s，提示 %d 字", session.get("id"), len(prompt))
    engine.submit(prompt)
    while True:
        try:
            ev = events.get(timeout=600)
        except queue.Empty:
            print("\n[超时] 没有收到结束事件")
            return 2
        kind = ev.get("type")
        if kind == "assistant":
            sys.stdout.write(logsetup.redact(ev.get("text") or ""))
            sys.stdout.flush()
        elif kind == "tool_call":
            print("\n[tool] %s" % ev.get("name"))
        elif kind == "tool_result":
            body = logsetup.redact(str(ev.get("output") or "")).replace("\n", " ")[:300]
            print("[%s] %s" % ("ok" if ev.get("ok") else "fail", body))
        elif kind == "error":
            print("\n[error] %s" % logsetup.redact(str(ev.get("message") or "")))
        elif kind == "done":
            break
    print()
    return 0


def excepthook(exc_type, exc, tb):
    traceback.print_exception(exc_type, exc, tb)


sys.excepthook = excepthook
