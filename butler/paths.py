"""路径与内核注入。

对话内核（agent / llm / tools / config / db / netpolicy）已经收进 Coco 自己的
core/ 目录。它们是平铺 import（`import config`、`import db`），所以必须把 core
目录本身放进 sys.path，才能 `import agent`。

"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
AGENT_HOME = ROOT / "core"

_injected = False


def install_agent_core() -> Path:
    """把内核目录放到 sys.path 最前面，并校验内核存在。"""
    global _injected
    if not (AGENT_HOME / "agent.py").exists():
        raise RuntimeError(
            "找不到对话内核：%s\n"
            "这个桌面包依赖 Coco\\core 里的 agent.py / llm.py / tools.py。" % AGENT_HOME
        )
    target = str(AGENT_HOME)
    if target not in sys.path:
        sys.path.insert(0, target)
    _injected = True
    return AGENT_HOME


def ensure_data_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "sessions").mkdir(parents=True, exist_ok=True)
    return DATA_DIR


def drop_empty_core_dirs() -> None:
    """内核 import 时会按自己的默认值建出 core/data、core/static，之后才被重定向到
    Coco/data。这两个目录是空的，留着会让内核目录看起来被写过，这里清掉；
    一旦真有内容就原样保留，交给人工看。"""
    for name in ("data", "static"):
        base = AGENT_HOME / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*"), key=lambda p: len(p.parts), reverse=True):
            if path.is_dir():
                try:
                    path.rmdir()
                except OSError:
                    pass          # 非空，留着
        try:
            base.rmdir()
        except OSError:
            pass
