"""记忆整理入口：计划任务用 pythonw 调它，不开窗口也不弹控制台。

python run_digest.py --status
python run_digest.py --once [--force] [--dry-run]
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from butler.memory_digest import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
