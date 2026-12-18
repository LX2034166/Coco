"""启动开屏：本地 HTML + 无边框全屏浏览器。

流程：
1. 起一个只监听 127.0.0.1 的临时 HTTP 服务（每个请求换随机端口）；
2. 用 Edge/Chrome 的 kiosk 模式打开它，全屏、无边框、无地址栏；
3. 页面播完（或用户按 Esc / 点击）会请求 /done，我们就把它关掉；
4. 超时兜底，保证不会卡住启动。

浏览器找不到或启动失败时直接返回 False，主程序照常运行。
"""
from __future__ import annotations

import http.server
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .logsetup import get_logger
from .paths import ROOT

log = get_logger("splash")

CREATE_NO_WINDOW = 0x08000000
SPLASH_DIR = ROOT / "splash"


def _find_browser() -> Path | None:
    roots = [os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
             os.environ.get("LOCALAPPDATA")]
    relatives = [
        ("Microsoft", "Edge", "Application", "msedge.exe"),
        ("Google", "Chrome", "Application", "chrome.exe"),
    ]
    for root in roots:
        if not root:
            continue
        for parts in relatives:
            candidate = Path(root).joinpath(*parts)
            if candidate.exists():
                return candidate
    return None


def _make_handler(done_event: threading.Event):
    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(SPLASH_DIR), **kwargs)

        def do_GET(self):                      # noqa: N802
            if self.path.startswith("/done"):
                done_event.set()
                self.send_response(204)
                self.end_headers()
                return
            if self.path != "/index.html":
                self.send_error(404)
                return
            super().do_GET()

        def log_message(self, *_args):
            pass

    return Handler


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def show(settings: dict | None = None, before_close=None) -> bool:
    """播放开屏动画，阻塞到播完。返回是否真的播过。

    before_close 会在关掉浏览器之前调用，用来先把主面板铺到浏览器下面，
    这样退场时不会露出桌面。
    """
    settings = settings or {}
    if not settings.get("enabled", False):
        return False
    if not (SPLASH_DIR / "index.html").exists():
        return False
    browser = _find_browser()
    if browser is None:
        return False

    seconds = float(settings.get("seconds", 6.0))
    started = time.monotonic()
    log.info("开屏启动：浏览器=%s，超时=%.0fs", browser.name, seconds)

    done = threading.Event()
    port = _free_port()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), _make_handler(done))
    threading.Thread(target=server.serve_forever, daemon=True, name="splash-http").start()

    profile = Path(tempfile.mkdtemp(prefix="coco-splash-"))
    url = "http://127.0.0.1:%d/index.html" % port
    proc = None
    watchdog = None
    try:
        proc = subprocess.Popen(
            [str(browser), "--kiosk", url,
             "--user-data-dir=%s" % profile,
             "--no-first-run", "--no-default-browser-check",
             "--disable-extensions", "--disable-sync",
             # 窗口被别的程序挡住时，Chromium 会降频甚至暂停定时器，
             # 动画就会卡住或直接跳过，这三条把降频关掉
             "--disable-background-timer-throttling",
             "--disable-backgrounding-occluded-windows",
             "--disable-renderer-backgrounding",
             "--autoplay-policy=no-user-gesture-required"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        # 看门狗：就算主进程被强杀，也不会把 kiosk 窗口留在屏幕上。
        # 必须带进程名过滤——PID 会被系统回收，裸 taskkill 可能误杀别的进程。
        # 进程名要跟着实际用的浏览器走：Windows 上可能是 Edge，也可能只装了 Chrome。
        image = browser.name
        watchdog = subprocess.Popen(
            ["cmd", "/c",
             'ping -n %d 127.0.0.1 >nul & taskkill /FI "PID eq %d" /FI "IMAGENAME eq %s" /T /F'
             % (int(seconds) + 8, proc.pid, image)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        done.wait(seconds)                     # 正常情况：页面自己报完成
        log.info("开屏：页面%s，用时 %.1fs", "已上报完成" if done.is_set() else "超时未上报",
                 time.monotonic() - started)
        time.sleep(0.15)
        if before_close is not None:           # 面板先上，再让浏览器退场
            try:
                before_close()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.12)
    except Exception:  # noqa: BLE001
        log.exception("开屏启动失败")
        return False
    finally:
        if proc is not None and proc.poll() is None:
            subprocess.run(["taskkill", "/FI", "PID eq %d" % proc.pid,
                            "/FI", "IMAGENAME eq %s" % browser.name, "/T", "/F"],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)
        if watchdog is not None and watchdog.poll() is None:
            watchdog.kill()                    # 正常收尾就把看门狗撤掉
        server.shutdown()
        server.server_close()
        shutil.rmtree(profile, ignore_errors=True)
    return True
