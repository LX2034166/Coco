"""系统托盘图标（纯 ctypes 调 Win32，不装 pystray / Pillow）。

- 托盘里出现图标 = 程序在跑；鼠标悬停看提示文字。
- 左键点图标：唤出/收起面板。
- 右键：打开面板 / 退出。
- 资源管理器重启（TaskbarCreated）会自动把图标加回来。

所有回调都在托盘自己的线程里，只往 queue 里塞命令，绝不碰 tkinter。
"""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
kernel32 = ctypes.windll.kernel32

WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
NIIF_INFO = 0x1

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040

MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
MF_CHECKED = 0x0008
TPM_RETURNCMD = 0x0100
TPM_RIGHTBUTTON = 0x0002

ID_SHOW = 1001
ID_QUIT = 1002
ID_AUTOSTART = 1003
ID_SETTINGS = 1004
ID_REMINDERS = 1005
ID_INBOX = 1006
ID_STOP_RECORDING = 1007
ID_PET = 1008

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
                             ctypes.c_size_t, ctypes.c_ssize_t)


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", ctypes.c_void_p),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", ctypes.c_void_p),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", ctypes.c_void_p),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p),
        ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", ctypes.c_void_p),
    ]


# 显式声明参数类型，否则 ctypes 不会把 Python 的 str 转成宽字符指针
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                   wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                   ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
user32.CreateWindowExW.restype = ctypes.c_void_p
user32.LoadImageW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.UINT,
                              ctypes.c_int, ctypes.c_int, wintypes.UINT]
user32.LoadImageW.restype = ctypes.c_void_p
user32.AppendMenuW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL
user32.CreatePopupMenu.restype = ctypes.c_void_p
user32.TrackPopupMenu.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
user32.TrackPopupMenu.restype = ctypes.c_int
user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
user32.RegisterWindowMessageW.restype = wintypes.UINT
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), ctypes.c_void_p,
                               wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.DefWindowProcW.argtypes = [ctypes.c_void_p, wintypes.UINT,
                                  ctypes.c_size_t, ctypes.c_ssize_t]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.LoadIconW.restype = ctypes.c_void_p
user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
user32.PostMessageW.argtypes = [ctypes.c_void_p, wintypes.UINT,
                                ctypes.c_size_t, ctypes.c_ssize_t]
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL


class Tray:
    """托盘图标 + 右键菜单。start() 返回 True 表示图标已经出现在托盘里。"""

    def __init__(self, icon_path: Path | str, tooltip: str, commands, autostart_check=None):
        self.icon_path = str(icon_path)
        self.tooltip = (tooltip or "Coco 管家")[:127]
        self.commands = commands
        self.autostart_check = autostart_check
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._ok = False
        self._hwnd = None
        self._proc = None
        self._taskbar_msg = 0
        self._last_toggle = 0.0

    # ── 对外 ────────────────────────────────────────────────────────────────

    def start(self, timeout: float = 3.0) -> bool:
        if self._thread is not None:
            return self._ok
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self._ok

    def stop(self) -> None:
        if self._hwnd:
            user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
        if self._thread is not None:
            self._thread.join(2.0)
            self._thread = None

    def set_tooltip(self, text: str) -> None:
        """运行状态变了就更新悬停提示（从任意线程调用都安全）。"""
        self.tooltip = (text or "Coco 管家")[:127]
        if not self._hwnd:
            return
        nid = self._make_nid(self._hwnd)
        nid.uFlags = NIF_TIP
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))

    # ── 内部 ────────────────────────────────────────────────────────────────

    def _post(self, command: str) -> None:
        try:
            self.commands.put(command)
        except Exception:  # noqa: BLE001
            pass

    def _toggle_from_tray(self) -> None:
        """单击只发一次 toggle。

        双击时系统会连着送 UP、DBLCLK、UP 三个消息，以前每个都发 toggle，
        于是「亮一下立刻收回去」，看着像没反应。这里做 0.5 秒防抖。
        """
        now = time.monotonic()
        if now - self._last_toggle < 0.5:
            return
        self._last_toggle = now
        self._post("toggle")

    def _make_nid(self, hwnd) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.szTip = self.tooltip
        return nid

    def _load_icon(self):
        if Path(self.icon_path).exists():
            handle = user32.LoadImageW(None, self.icon_path, IMAGE_ICON, 0, 0,
                                       LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if handle:
                return handle
        # 兜底：系统默认应用图标（IDI_APPLICATION = 32512），保证托盘里至少有东西
        return user32.LoadIconW(None, 32512)

    def _run(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        class_name = "CocoDesktopTrayWindow"
        self._proc = WNDPROC(self._wnd_proc)
        self._taskbar_msg = user32.RegisterWindowMessageW("TaskbarCreated")

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = class_name
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            self._ready.set()
            return

        hwnd = user32.CreateWindowExW(0, class_name, "CocoTray", 0, 0, 0, 0, 0,
                                      None, None, hinst, None)
        if not hwnd:
            self._ready.set()
            return
        self._hwnd = hwnd

        nid = self._make_nid(hwnd)
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._load_icon()
        self._ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._make_nid(hwnd)))
        user32.DestroyWindow(hwnd)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAYICON:
            if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._toggle_from_tray()
            elif lparam == WM_RBUTTONUP:
                self._menu(hwnd)
            elif lparam == WM_USER + 5:  # NIN_BALLOONUSERCLICK
                self._post("inbox")
            return 0
        if self._taskbar_msg and msg == self._taskbar_msg:
            nid = self._make_nid(hwnd)
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAYICON
            nid.hIcon = self._load_icon()
            shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
            return 0
        if msg == WM_CLOSE:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _menu(self, hwnd) -> None:
        try:
            autostart_on = bool(self.autostart_check and self.autostart_check())
        except Exception:  # noqa: BLE001
            autostart_on = False

        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING, ID_SHOW, "打开面板")
        user32.AppendMenuW(menu, MF_STRING, ID_SETTINGS, "设置…")
        user32.AppendMenuW(menu, MF_STRING, ID_PET, "显示 / 隐藏 Coco 桌宠")
        user32.AppendMenuW(menu, MF_STRING, ID_STOP_RECORDING, "停止录屏")
        user32.AppendMenuW(menu, MF_STRING, ID_REMINDERS, "提醒与待办…")
        user32.AppendMenuW(menu, MF_STRING, ID_INBOX, "通知与后台任务…")
        user32.AppendMenuW(menu, MF_STRING | (MF_CHECKED if autostart_on else 0),
                           ID_AUTOSTART, "开机自启")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_QUIT, "退出 Coco 管家")

        point = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(hwnd)
        choice = user32.TrackPopupMenu(
            menu, TPM_RETURNCMD | TPM_RIGHTBUTTON,
            point.x, point.y, 0, hwnd, None)
        user32.DestroyMenu(menu)
        user32.PostMessageW(hwnd, WM_NULL, 0, 0)

        if choice == ID_SHOW:
            self._post("toggle")
        elif choice == ID_PET:
            self._post("pet")
        elif choice == ID_SETTINGS:
            self._post("settings")
        elif choice == ID_STOP_RECORDING:
            self._post("stop_recording")
        elif choice == ID_REMINDERS:
            self._post("reminders")
        elif choice == ID_INBOX:
            self._post("inbox")
        elif choice == ID_AUTOSTART:
            self._post("autostart")
        elif choice == ID_QUIT:
            self._post("quit")

    def notify(self, title: str, text: str) -> None:
        """托盘气泡提示；Win11 上可能被系统当成通知显示。"""
        if not self._hwnd:
            return
        nid = self._make_nid(self._hwnd)
        nid.uFlags = NIF_INFO
        nid.szInfoTitle = (title or "")[:63]
        nid.szInfo = (text or "")[:255]
        nid.dwInfoFlags = NIIF_INFO
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
