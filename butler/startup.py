"""开机自启：写当前用户的 Run 键，不需要管理员权限。

用 HKCU\\...\\Run 而不是「启动」文件夹，好处是：
- 纯注册表操作，不需要 COM、不需要往系统目录放文件；
- 在「任务管理器 → 启动应用」里能看到、也能被用户禁用；
- 删掉键值就等于关掉，不留垃圾。
"""
from __future__ import annotations

import sys
import winreg
from pathlib import Path

from .paths import ROOT

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "CocoDesktop"


def _pythonw() -> Path:
    """优先用 pythonw.exe，避免开机时弹一个黑窗口。"""
    exe = Path(sys.executable)
    if exe.name.lower() == "python.exe":
        candidate = exe.with_name("pythonw.exe")
        if candidate.exists():
            return candidate
    return exe


def entry_script() -> Path:
    return ROOT / "run.pyw"


def command_line() -> str:
    """注册表里存的那一行，路径带引号，防止空格截断。"""
    return '"%s" "%s"' % (_pythonw(), entry_script())


def is_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, VALUE_NAME)
            return bool(value)
    except (FileNotFoundError, OSError):
        return False


def enable() -> tuple[bool, str]:
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command_line())
    except OSError as exc:
        return False, "开启失败：%s" % exc
    return True, "开机自启已开启，下次登录会自动运行"


def disable() -> tuple[bool, str]:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, VALUE_NAME)
    except FileNotFoundError:
        return True, "开机自启本来就是关着的"
    except OSError as exc:
        return False, "关闭失败：%s" % exc
    return True, "开机自启已关闭"


def toggle() -> tuple[bool, str]:
    return disable() if is_enabled() else enable()


def status_text() -> str:
    return "开机自启：%s" % ("已开启" if is_enabled() else "未开启")


def _main(argv: list[str]) -> int:
    action = (argv[0] if argv else "--status").lower()
    if action in ("--enable", "enable", "on"):
        ok, msg = enable()
    elif action in ("--disable", "disable", "off"):
        ok, msg = disable()
    elif action in ("--toggle", "toggle"):
        ok, msg = toggle()
    else:
        ok, msg = True, status_text()
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
