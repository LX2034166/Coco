"""控制台入口（排错用）：python run.py  /  python run.py --once "现在几点"。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from butler.app import headless, main  # noqa: E402


def cli() -> int:
    parser = argparse.ArgumentParser(description="Coco 管家（本机桌面版）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", metavar="TEXT", help="使用已保存的模型运行一轮对话")
    mode.add_argument("--setup", action="store_true", help="重新打开模型设置向导")
    args = parser.parse_args()
    if args.setup:
        return main(setup_only=True)
    if args.once:
        from butler.onboarding import configured
        if not configured():
            parser.error("请先运行 python run.py --setup 配置模型")
        return headless(args.once)
    return main()


if __name__ == "__main__":
    raise SystemExit(cli())
