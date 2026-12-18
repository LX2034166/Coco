"""本机自检：把"装没装、通不通、注册上没有"集中到一处。

不依赖 tkinter——界面只负责把结果画出来，这样这套检查也能在命令行跑：

    python -m butler.selfcheck

每条结果是 {"label", "ok", "level", "detail"}；level 为 ok / warn / bad。
SAPI 要起一次 PowerShell，讯飞那项要联网握手一次（约 4 秒上限）——都在后台线程跑。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from .paths import AGENT_HOME, DATA_DIR, ROOT

MARK = {"ok": "✓", "warn": "!", "bad": "✗"}
# 控制台多半是 GBK，✓/✗ 打不出来；命令行版用纯 ASCII 前缀
TEXT_MARK = {"ok": "[ok]", "warn": "[!] ", "bad": "[x] "}


def _row(label: str, ok: bool, detail: str = "", level: str | None = None) -> dict:
    if level is None:
        level = "ok" if ok else "bad"
    return {"label": label, "ok": ok, "level": level, "detail": detail}


def _importable(name: str) -> tuple[bool, str]:
    try:
        module = __import__(name)
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, exc)
    # 优先用 pip 的版本号：PyMySQL 的 __version__ 报的是协议版本，容易看岔
    try:
        from importlib.metadata import version
        return True, version(name)
    except Exception:  # noqa: BLE001
        return True, str(getattr(module, "__version__", "") or "")


def _human_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return "%.1f%s" % (num, unit) if unit != "B" else "%d%s" % (num, unit)
        num /= 1024
    return "%.1fGB" % num


def _dir_size(path: Path) -> float:
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file():
                total += item.stat().st_size
    except OSError:
        pass
    return total


def collect(hotkey_api=None, tray_ok: bool | None = None) -> list[dict]:
    rows: list[dict] = []

    # ── 运行环境 ────────────────────────────────────────────────────────────
    rows.append(_row("Python", sys.version_info >= (3, 10),
                     "%d.%d.%d" % sys.version_info[:3]))

    core = [n for n in ("agent.py", "llm.py", "tools.py", "config.py", "db.py", "netpolicy.py")
            if (AGENT_HOME / n).exists()]
    rows.append(_row("对话内核", len(core) == 6,
                     "%s（%d/6 个模块）" % (AGENT_HOME, len(core))))
    rows.append(_row("pymysql", *_importable("pymysql")))
    rows.append(_row("tkinter", *_importable("tkinter")))

    # ── 语音 ────────────────────────────────────────────────────────────────
    try:
        from . import asr_iflytek, voice
        rows.append(_row("SenseVoice", voice.sensevoice_ready(),
                         voice.sensevoice_detail()))
        rows.append(_row("faster-whisper", voice.whisper_ready(),
                         voice.active_model_dir().name))
        model = voice.active_model_dir() / "model.bin"
        size = model.stat().st_size if model.exists() else 0
        rows.append(_row("语音模型", size > 100 * 1024 * 1024,
                         "%s %s" % (model.parent.name, _human_size(size))))
        rows.append(_row("edge-tts", voice.edge_ready(), "合成可用"))
        ok_asr, asr_detail = asr_iflytek.probe(voice.iflytek_cfg())
        rows.append(_row("讯飞识别", ok_asr, asr_detail,
                         level="ok" if ok_asr else "warn"))
        try:
            import sounddevice as sd
            devices = len(sd.query_devices())
            rows.append(_row("音频设备", devices > 0, "%d 个" % devices))
        except Exception as exc:  # noqa: BLE001
            rows.append(_row("音频设备", False, str(exc)))
        try:
            rows.append(_row("系统 SAPI", voice.sapi_ready(), "兜底识别引擎"))
        except Exception as exc:  # noqa: BLE001
            rows.append(_row("系统 SAPI", False, str(exc)))
    except Exception as exc:  # noqa: BLE001
        rows.append(_row("语音模块", False, "%s: %s" % (type(exc).__name__, exc)))

    # ── 热键与托盘 ──────────────────────────────────────────────────────────
    if hotkey_api is not None:
        for action, label in (("toggle", "唤出热键"), ("voice", "语音热键")):
            try:
                combo = hotkey_api.combo_of(action)
                alive = hotkey_api.alive_of(action)
            except Exception as exc:  # noqa: BLE001
                rows.append(_row(label, False, str(exc)))
                continue
            rows.append(_row(label, alive, "%s%s" % (combo or "未配置",
                                                     "" if alive else "（未注册）")))
    if tray_ok is not None:
        rows.append(_row("托盘图标", bool(tray_ok), "已创建" if tray_ok else "创建失败"))

    # ── 面板键位：绑成 Alt 的键在 Windows 上按不出来 ──────────────────────
    try:
        from .keyfmt import keys_from_config, pretty_combo
        from .overlay import (DEFAULT_KEYS, Overlay, SETTINGS_COMBO,
                              binding_allowed, normalize_binding)
        keys = keys_from_config(ROOT)
        broken, shown = [], []
        for action in Overlay.PANEL_ACTIONS:
            combo = normalize_binding(keys.get(action) or DEFAULT_KEYS.get(action, ""))
            if not binding_allowed(combo, panel=True) or combo == SETTINGS_COMBO:
                broken.append(action)
            else:
                shown.append(pretty_combo(combo))
        if broken:
            rows.append(_row("面板键位", False,
                             "这些键在 Windows 的 Tk 里按不出来：%s" % "、".join(broken)))
        else:
            rows.append(_row("面板键位", True, "、".join(shown)))
    except Exception as exc:  # noqa: BLE001
        rows.append(_row("面板键位", False, "%s: %s" % (type(exc).__name__, exc)))

    # ── 开屏 ────────────────────────────────────────────────────────────────
    try:
        from .splash import _find_browser
        browser = _find_browser()
        rows.append(_row("开屏浏览器", browser is not None,
                         browser.name if browser else "没找到 Edge / Chrome",
                         level="ok" if browser else "warn"))
    except Exception:  # noqa: BLE001
        pass
    assets = ROOT / "splash" / "ref" / "assets"
    mp3s = len(list(assets.glob("*.mp3"))) if assets.exists() else 0
    rows.append(_row("开屏素材", (ROOT / "splash" / "index.html").exists() and mp3s >= 6,
                     "%d 个音频" % mp3s))

    # ── 配置与数据 ──────────────────────────────────────────────────────────
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        rows.append(_row("config.json", True, "模型 %s" % (cfg.get("agent_overrides", {}).get("model") or "?")))
    except (OSError, ValueError) as exc:
        rows.append(_row("config.json", False, str(exc)))
    try:
        from .preferences import ModelPreferences
        preferences = ModelPreferences()
        profile = preferences.public_profiles().get(preferences.active())
        rows.append(_row("当前模型连接", True,
                         "%s · %s · %s" % (profile["name"], profile["model"], profile["protocol"])
                         if profile else "使用原有配置"))
        rows.append(_row("月费用预算", True, "¥%.2f（本地估算，不是账户余额）" % preferences.budget()))
    except (OSError, ValueError, KeyError, TypeError):
        rows.append(_row("模型与预算", False, "连接或预算配置无法读取，请在设置中检查"))
    free = shutil.disk_usage(str(DATA_DIR)).free if DATA_DIR.exists() else 0
    rows.append(_row("数据目录", DATA_DIR.exists(),
                     "%s，已用 %s" % (_human_size(_dir_size(DATA_DIR)), _human_size(free))))
    return rows


def format_lines(rows: list[dict]) -> list[str]:
    """给纯文本界面（命令行 / 剪贴板）用。"""
    width = max((len(r["label"]) for r in rows), default=4)
    return ["%s %s  %s" % (TEXT_MARK.get(r["level"], "?"), r["label"].ljust(width), r["detail"])
            for r in rows]


def _main() -> int:
    rows = collect()
    for line in format_lines(rows):
        print(line)
    return 0 if all(r["ok"] for r in rows if r["level"] != "warn") else 1


if __name__ == "__main__":
    raise SystemExit(_main())
