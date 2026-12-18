"""无控制台入口：双击 run.pyw 启动管家（常驻后台，等热键唤出）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from butler.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
