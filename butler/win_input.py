"""Windows 选区复制与原生文件拖放。所有窗口回调只向应用队列发事件。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import time

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
s32 = ctypes.WinDLL("shell32", use_last_error=True)

u32.GetForegroundWindow.restype = wintypes.HWND
u32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                               wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
u32.CreateWindowExW.restype = wintypes.HWND
u32.DestroyWindow.argtypes = [wintypes.HWND]
u32.GetClipboardData.argtypes = [wintypes.UINT]
u32.GetClipboardData.restype = wintypes.HANDLE
u32.OpenClipboard.argtypes = [wintypes.HWND]
u32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
u32.SetClipboardData.restype = wintypes.HANDLE
u32.GetClipboardSequenceNumber.restype = wintypes.DWORD
k32.GlobalSize.argtypes = [wintypes.HGLOBAL]
k32.GlobalSize.restype = ctypes.c_size_t
k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
k32.GlobalLock.restype = ctypes.c_void_p
k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
k32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
k32.GlobalAlloc.restype = wintypes.HGLOBAL
k32.GlobalFree.argtypes = [wintypes.HGLOBAL]
k32.GlobalFree.restype = wintypes.HGLOBAL


def _open_clipboard(owner=None) -> None:
    for _ in range(8):
        if u32.OpenClipboard(owner):
            return
        time.sleep(0.025)
    raise RuntimeError("剪贴板正被其他程序占用，请稍后重试")


def _clipboard_bytes(fmt: int) -> bytes:
    handle = u32.GetClipboardData(fmt)
    if not handle:
        raise RuntimeError("剪贴板数据暂时不可读取")
    size = k32.GlobalSize(handle)
    if not size or size > 16 * 1024 * 1024:
        raise RuntimeError("剪贴板包含无法安全备份的内容，请先手动复制文字再粘贴到管家")
    pointer = k32.GlobalLock(handle)
    if not pointer:
        raise RuntimeError("剪贴板内容无法备份")
    try:
        return ctypes.string_at(pointer, size)
    finally:
        k32.GlobalUnlock(handle)


def _snapshot() -> tuple[int, list[tuple[int, bytes]]]:
    _open_clipboard()
    try:
        stamp, data, fmt = u32.GetClipboardSequenceNumber(), [], 0
        for _ in range(128):
            fmt = u32.EnumClipboardFormats(fmt)
            if not fmt:
                return stamp, data
            # 这些格式使用 GDI／私有句柄，不能当作 HGLOBAL 复制。
            if fmt in (2, 3, 9, 14, 0x80, 0x81, 0x82, 0x83) or 0x200 <= fmt <= 0x3FF:
                raise RuntimeError("剪贴板含有图片或特殊对象。为保留原内容，请手动复制所选文字再粘贴到管家")
            data.append((fmt, _clipboard_bytes(fmt)))
            if sum(len(raw) for _, raw in data) > 16 * 1024 * 1024:
                raise RuntimeError("剪贴板内容过大，请手动复制文字")
        raise RuntimeError("剪贴板格式太多，请手动复制文字")
    finally:
        u32.CloseClipboard()


def _restore(snapshot, copied_stamp: int) -> None:
    # SetClipboardData 需要有效的剪贴板 owner；消息窗口不会出现在桌面。
    owner = u32.CreateWindowExW(0, "STATIC", "CocoClipboard", 0, 0, 0, 0, 0, -3, None, None, None)
    if not owner:
        raise RuntimeError("无法创建剪贴板恢复窗口")
    allocations = []
    try:
        _open_clipboard(owner)
    except Exception:
        u32.DestroyWindow(owner)
        raise
    try:
        if u32.GetClipboardSequenceNumber() != copied_stamp:
            return  # 用户已复制新内容，不覆盖。
        for fmt, raw in snapshot:
            handle = k32.GlobalAlloc(0x0002, len(raw))
            if not handle:
                raise RuntimeError("没有足够内存恢复剪贴板")
            allocations.append([fmt, handle])
            pointer = k32.GlobalLock(handle)
            if not pointer:
                raise RuntimeError("恢复剪贴板失败")
            try:
                ctypes.memmove(pointer, raw, len(raw))
            finally:
                k32.GlobalUnlock(handle)
        if not u32.EmptyClipboard():
            raise RuntimeError("恢复剪贴板失败")
        for item in allocations:
            if not u32.SetClipboardData(*item):
                raise RuntimeError("恢复剪贴板格式失败")
            item[1] = None  # 内存所有权已交给 Windows。
    finally:
        for _, handle in allocations:
            if handle:
                k32.GlobalFree(handle)
        u32.CloseClipboard()
        u32.DestroyWindow(owner)


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("data",)
    _fields_ = [("type", wintypes.DWORD), ("data", _INPUT_UNION)]


u32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]


def capture_selection(hwnd: int | None = None) -> str:
    """只在热键松开、前台未变化时发 Ctrl+C；不读取旧剪贴板冒充选区。"""
    hwnd = hwnd or u32.GetForegroundWindow()
    for _ in range(60):
        if not any(u32.GetAsyncKeyState(vk) & 0x8000 for vk in (0x10, 0x11, 0x12, 0x5B, 0x5C)):
            break
        time.sleep(0.02)
    else:
        raise RuntimeError("请松开快捷键后重试")
    before, snapshot = _snapshot()
    if u32.GetForegroundWindow() != hwnd:
        raise RuntimeError("前台窗口已变化，请重新选中文字再按快捷键")
    # 备份过程中如果有新复制，保留用户的新内容并放弃本次捕获。
    if u32.GetClipboardSequenceNumber() != before:
        raise RuntimeError("剪贴板已变化，请重新触发选中文字处理")
    inputs = (_INPUT * 4)()
    for item, (vk, flags) in zip(inputs, ((0x11, 0), (0x43, 0), (0x43, 2), (0x11, 2))):
        item.type = 1
        item.ki = _KEYBDINPUT(vk, 0, flags, 0, 0)
    if u32.SendInput(4, inputs, ctypes.sizeof(_INPUT)) != 4:
        release = (_INPUT * 2)()
        for item, vk in zip(release, (0x43, 0x11)):
            item.type = 1
            item.ki = _KEYBDINPUT(vk, 0, 2, 0, 0)
        u32.SendInput(2, release, ctypes.sizeof(_INPUT))
        raise RuntimeError("当前程序不接受复制操作；管理员窗口可能需要手动复制")
    copied = before
    for _ in range(50):
        copied = u32.GetClipboardSequenceNumber()
        if copied != before:
            break
        time.sleep(0.02)
    if copied == before:
        raise RuntimeError("没有复制到新内容。请确认已选中文字；也可以手动复制后粘贴到管家")
    try:
        _open_clipboard()
        try:
            if u32.GetClipboardSequenceNumber() != copied:
                raise RuntimeError("读取期间剪贴板又有变化，已保留新内容，请重新选择文字")
            if not u32.IsClipboardFormatAvailable(13):
                raise RuntimeError("选中的内容不是文字")
            text = _clipboard_bytes(13).decode("utf-16-le").split("\x00", 1)[0]
        finally:
            u32.CloseClipboard()
        if not text.strip():
            raise RuntimeError("没有选中文字")
        if len(text) > 100_000:
            raise RuntimeError("所选文字超过十万字，请缩小选区")
        return text
    finally:
        _restore(snapshot, copied)


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                             ctypes.c_size_t, ctypes.c_ssize_t)
_set_proc = u32.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else u32.SetWindowLongW
_set_proc.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
_set_proc.restype = ctypes.c_void_p
u32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
u32.CallWindowProcW.restype = ctypes.c_ssize_t
u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
u32.GetAncestor.restype = wintypes.HWND
s32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
s32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
s32.DragFinish.argtypes = [wintypes.HANDLE]


class FileDrop:
    def __init__(self, widget, on_drop):
        self.hwnd = u32.GetAncestor(widget.winfo_id(), 2)
        self.on_drop = on_drop
        self.callback = WNDPROC(self._proc)
        ctypes.set_last_error(0)
        self.original = _set_proc(self.hwnd, -4, ctypes.cast(self.callback, ctypes.c_void_p))
        if not self.original:
            raise ctypes.WinError(ctypes.get_last_error())
        s32.DragAcceptFiles(self.hwnd, True)

    def _proc(self, hwnd, msg, wparam, lparam):
        if msg == 0x0233:  # WM_DROPFILES
            try:
                count = s32.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)
                paths = []
                for index in range(min(count, 21)):
                    size = s32.DragQueryFileW(wparam, index, None, 0)
                    buffer = ctypes.create_unicode_buffer(size + 1)
                    s32.DragQueryFileW(wparam, index, buffer, size + 1)
                    paths.append(buffer.value)
                self.on_drop(paths)
            except Exception:
                # ctypes 窗口回调不能向 Windows 传播 Python 异常。
                from .logsetup import get_logger
                get_logger("drop").exception("接收拖放文件失败")
            finally:
                s32.DragFinish(wparam)
            return 0
        return u32.CallWindowProcW(self.original, hwnd, msg, wparam, lparam)

    def close(self):
        if self.original:
            s32.DragAcceptFiles(self.hwnd, False)
            _set_proc(self.hwnd, -4, self.original)
            self.original = None
