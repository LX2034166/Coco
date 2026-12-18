"""用户主动申请管理员重启；固定入口、有限等待，不修改常驻权限。"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
PERMISSION_REQUESTS = {"standard": "普通权限", "administrator": "完全访问（管理员）"}


def requested_permission(path=None):
    """只记住所选申请档位，不在启动时读取或自动提权。"""
    from .preferences import read_settings
    mode = read_settings(path).get("windows_permission_request", "standard")
    if mode not in PERMISSION_REQUESTS:
        raise ValueError("请选择有效的 Windows 权限申请档位")
    return mode


def is_admin():
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def interpreter():
    current = Path(sys.executable).resolve()
    windowed = current.with_name("pythonw.exe")
    return windowed if windowed.is_file() else current


def request_restart(hwnd=0):
    """仅此显式入口调用 runas。取消或启动失败时保留当前进程。"""
    if is_admin():
        raise RuntimeError("当前已是管理员，无需再次申请")
    shell = ctypes.windll.shell32.ShellExecuteW
    shell.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                      wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
    shell.restype = ctypes.c_ssize_t
    params = subprocess.list2cmdline([str(Path(__file__).resolve()), "--wait-parent", str(os.getpid())])
    result = shell(hwnd, "runas", str(interpreter()), params, str(ROOT), 0)
    if result <= 32:
        raise RuntimeError("管理员申请被取消或启动失败，当前 Coco 保持运行（系统返回 %d）" % result)


def wait_parent(pid):
    """等待旧进程释放单实例锁，最多30秒，不强行结束任何进程。"""
    if pid <= 0 or pid == os.getpid():
        raise ValueError("无效的原进程编号")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        if ctypes.get_last_error() == 87:  # 原进程已经退出
            return
        raise OSError("无法确认原进程状态，未启动管理员实例")
    try:
        if kernel.WaitForSingleObject(handle, 30000) != 0:
            raise TimeoutError("原 Coco 未在30秒内退出，已取消管理员重启")
    finally:
        kernel.CloseHandle(handle)


def restart_after_parent(pid):
    if not is_admin():
        raise RuntimeError("未获得管理员权限，未重启")
    wait_parent(pid)
    # 固定启动本项目，不接受任意命令、脚本路径或环境配置。
    subprocess.Popen([str(interpreter()), str(ROOT / "run.pyw")], cwd=str(ROOT),
                     creationflags=subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 3 or sys.argv[1] != "--wait-parent":
            raise ValueError("此入口仅用于用户申请的管理员重启")
        restart_after_parent(int(sys.argv[2]))
    except Exception as exc:
        ctypes.windll.user32.MessageBoxW(None, str(exc), "Coco · 管理员重启未完成", 0x10)
        raise SystemExit(1)
