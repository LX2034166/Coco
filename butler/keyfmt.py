"""组合键的显示格式，以及从 config.json 读键位的小工具。

单独放一个模块，是为了让 engine / splash 这类不该依赖 tkinter 的地方
也能拿到「当前中断键是什么」这种信息（转接文档里那条键位提示写死的老 bug）。
"""
from __future__ import annotations

import json
from pathlib import Path

_DISPLAY_NAMES = {
    "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win",
    "period": ".", "comma": ",", "slash": "/", "semicolon": ";", "apostrophe": "'",
    "bracketleft": "[", "bracketright": "]", "backslash": "\\", "minus": "-",
    "equal": "=", "grave": "`", "return": "Enter", "escape": "Esc",
    "space": "Space", "tab": "Tab", "backspace": "Backspace",
}


def pretty_combo(combo: str) -> str:
    """'ctrl+alt+space' -> 'Ctrl+Alt+Space'，只用于显示。"""
    words = []
    for part in (combo or "").split("+"):
        if not part:
            continue
        name = _DISPLAY_NAMES.get(part)
        if name is None:
            name = part.upper() if len(part) <= 2 else part.capitalize()
        words.append(name)
    return "+".join(words)


def keys_from_config(root: Path) -> dict:
    """读 config.json 的 keys 段；读不到就返回空 dict。"""
    try:
        data = json.loads((Path(root) / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    keys = data.get("keys")
    return keys if isinstance(keys, dict) else {}


def combo_of(root: Path, action: str, fallback: str = "") -> str:
    """取某个动作配置的组合键（原始形式，如 'alt+comma'）。"""
    value = keys_from_config(root).get(action)
    return value if isinstance(value, str) and value else fallback
