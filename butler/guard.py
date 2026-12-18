"""写操作闸门：明显危险的动作先问一句再执行。

定位是**便利性护栏，不是安全沙箱**——正则绕得过去，但它能拦住手滑和
模型自作主张（比如自作聪明地 `Remove-Item -Recurse` 清目录）。

两条硬约束（都是被真实误报教出来的）：
1. **只认"命令位"**：`format` 必须出现在语句开头或管道/分号之后，
   不能匹配 `Format-Table`、`-Format yyyy-MM-dd` 这类**显示格式参数**；
2. **默认拒绝**：没有确认器（headless、测试）或确认器异常，一律不放行。

用户可以在确认卡上选"以后都允许"：该规则写进 settings.json 的
`guard_allowed_rules`，重启后也不再询问。这是用户明示的长期授权，只有用户
点得出来，模型自己不能写；随时可以用 revoke_persistent / reset_all 撤销。
长期放行只跳过"问一句"，命令本身照样执行、照样受其他约束。
"""
from __future__ import annotations

import re
from pathlib import Path

# (规则 id, 正则, 人话说明)。正则里 `_CMD_START` 表示"命令位"：
# 开头、或 `| ; && &` 之后——用来把 format / set-executionpolicy 这类
# 动词和它们的同名参数区分开。
_CMD_START = r"(?:^|[|;&]\s*|\n\s*)"

_RULES: list[tuple[str, str, str]] = [
    ("rm-recurse", r"\bremove-item\b[^\n]*(-recurse|-force)", "递归或强制删除"),
    ("rm-wildcard", r"\bremove-item\b[^\n]*(\*|\\\s*$|[a-z]:\s*$)", "批量删除（通配符 / 盘符根）"),
    ("rd-recursive", r"\b(rd|rmdir)\b[^\n]*(/s|/q)", "递归删除目录"),
    ("del-force", r"\bdel\b[^\n]*(/[sfq]\b)", "强制/静默删除文件"),
    ("format-cmd", _CMD_START + r"format(\.com)?\s+[a-z]:", "格式化磁盘"),
    ("format-volume", r"\bformat-volume\b", "格式化卷"),
    ("disk-tools", r"\b(diskpart|clear-disk|initialize-disk)\b", "分区/磁盘操作"),
    ("power-off", r"\b(shutdown|restart-computer|stop-computer)\b", "关机或重启"),
    ("reg-edit", r"\breg(\.exe)?\s+(delete|add)\b", "修改注册表"),
    ("acl-change", r"\b(takeown|icacls)\b[^\n]*(/grant|/reset|/f\b)", "修改文件权限"),
    ("exec-policy", _CMD_START + r"set-executionpolicy\b", "修改 PowerShell 执行策略"),
    ("kill-tree", r"\btaskkill\b[^\n]*(/f|/t)\b", "强制结束进程树"),
]

# 往这些地方写文件要问一句
_PROTECTED_PREFIXES = (
    "c:\\windows",
    "c:\\program files",
    "c:\\programdata\\microsoft\\windows\\start menu",
    "c:\\users\\default",
)

_WRITE_TOOLS = {"write", "edit"}

# 本会话内已经点过「本次都允许」的规则
_session_allowed: set[str] = set()

# 用户点过「以后都允许」的规则，落在 settings.json
_SETTINGS_KEY = "guard_allowed_rules"
_persist_cache: tuple[float, set[str]] | None = None


def _persisted() -> set[str]:
    """读 settings.json 里的长期放行清单；任何异常都当成空，宁可多问一句。"""
    global _persist_cache
    try:
        from .preferences import read_settings
        path = _settings_file()
        try:
            stamp = path.stat().st_mtime
        except OSError:
            return set()
        if _persist_cache is not None and _persist_cache[0] == stamp:
            return _persist_cache[1]
        raw = read_settings(path).get(_SETTINGS_KEY) or []
        value = {str(item) for item in raw if isinstance(item, str) and item}
        _persist_cache = (stamp, value)
        return value
    except Exception:  # noqa: BLE001
        return set()


def _settings_file():
    from .paths import ROOT
    return ROOT / "settings.json"


def _norm(text: str) -> str:
    try:
        return str(Path(str(text)).expanduser()).lower()
    except Exception:  # noqa: BLE001
        return str(text or "").lower()


def _snippet(text: str, limit: int = 40) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit] + "…"


def check(tool_name: str, args: dict, *, respect_session: bool = True) -> tuple[str, str, str]:
    """返回 (action, reason, rule_id)。action 为 "allow" 或 "ask"。"""
    name = str(tool_name or "")
    args = args or {}

    if name == "pwsh":
        command = str(args.get("command") or args.get("cmd") or "")
        lowered = command.lower()
        for rule_id, pattern, label in _RULES:
            match = re.search(pattern, lowered, re.IGNORECASE)
            if not match:
                continue
            if respect_session and rule_id in _session_allowed:
                return "allow", "", rule_id
            if respect_session and rule_id in _persisted():
                return "allow", "", rule_id
            reason = "%s（匹配「%s」）：%s" % (
                label, _snippet(match.group(0)), _snippet(command, 120))
            return "ask", reason, rule_id
        return "allow", "", ""

    if name in _WRITE_TOOLS:
        target = _norm(args.get("file_path") or args.get("path") or "")
        if target:
            for prefix in _PROTECTED_PREFIXES:
                if target == prefix or target.startswith(prefix + "\\"):
                    return ("ask", "要往系统目录写文件：%s" % target, "write-system")
        return "allow", "", ""

    return "allow", "", ""


# ── 确认钩子 ────────────────────────────────────────────────────────────────

_confirm_hook = None


def set_confirm(hook) -> None:
    """由 Engine 注入：hook(reason, rule_id) -> bool。"""
    global _confirm_hook
    _confirm_hook = hook


def confirm(reason: str, rule_id: str = "") -> bool:
    """default deny：没有钩子或钩子异常，都不放行。"""
    if _confirm_hook is None:
        return False
    try:
        return bool(_confirm_hook(reason, rule_id))
    except Exception:  # noqa: BLE001
        return False


def allow_for_session(rule_id: str) -> None:
    """用户点了「本次都允许」：这条规则在本次进程内不再问。"""
    if rule_id:
        _session_allowed.add(rule_id)


def allow_persistent(rule_id: str) -> bool:
    """用户点了「以后都允许」：写进 settings.json，重启后也不问。"""
    global _persist_cache
    if not rule_id:
        return False
    try:
        from .preferences import read_settings, update_settings
        path = _settings_file()
        rules = [item for item in (read_settings(path).get(_SETTINGS_KEY) or [])
                 if isinstance(item, str) and item and item != rule_id]
        rules.append(rule_id)
        update_settings({_SETTINGS_KEY: rules}, path)
        _persist_cache = None
        _session_allowed.add(rule_id)
        return True
    except Exception:  # noqa: BLE001
        return False


def revoke_persistent(rule_id: str) -> bool:
    """撤掉一条长期放行。"""
    global _persist_cache
    try:
        from .preferences import read_settings, update_settings
        path = _settings_file()
        current = [item for item in (read_settings(path).get(_SETTINGS_KEY) or []) if isinstance(item, str)]
        if rule_id not in current:
            return False
        update_settings({_SETTINGS_KEY: [item for item in current if item != rule_id]}, path)
        _session_allowed.discard(rule_id)
        _persist_cache = None
        return True
    except Exception:  # noqa: BLE001
        return False


def persistent_rules() -> list[str]:
    return sorted(_persisted())


def reset_session_allowance() -> None:
    _session_allowed.clear()


def reset_all() -> None:
    """清空本会话放行和长期放行（退出登录、重置信任时用）。"""
    global _persist_cache
    _session_allowed.clear()
    try:
        from .preferences import read_settings, update_settings
        path = _settings_file()
        if (read_settings(path).get(_SETTINGS_KEY) or []):
            update_settings({_SETTINGS_KEY: []}, path)
    except Exception:  # noqa: BLE001
        pass
    _persist_cache = None
