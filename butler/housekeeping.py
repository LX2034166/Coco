"""data 目录轮转：会话 / 截图 / 语音临时文件按天数和数量收一收。

原则：**先挪进 data/archive，不直接删**。宁可多占几天，也别把你还想找的东西删掉。
日志不归这里管——它在 logsetup 里按 5MB×3 自己轮转。
"""
from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from .logsetup import get_logger
from .paths import DATA_DIR

log = get_logger("housekeeping")

ARCHIVE_DIR = DATA_DIR / "archive"

DEFAULTS = {
    "shots_days": 14,       # 截图超过这么久就归档
    "shots_keep": 50,       # 但最近这么多张一定留着
    "voice_days": 7,        # TTS 临时 wav
    "sessions_keep": 60,    # 会话文件保留最近这么多份
}


def _age_days(path: Path, now: float) -> float:
    try:
        return max(0.0, (now - path.stat().st_mtime) / 86400.0)
    except OSError:
        return 999.0


def plan(data_dir: Path | str = DATA_DIR, now: float | None = None,
         **options) -> dict[str, list[Path]]:
    """算出要挪走的文件，不改动任何东西（可测）。"""
    root = Path(data_dir)
    now = time.time() if now is None else now
    cfg = dict(DEFAULTS)
    cfg.update({k: v for k, v in options.items() if v is not None})

    result: dict[str, list[Path]] = {"shots": [], "voice": [], "sessions": []}

    shots_dir = root / "shots"
    if shots_dir.is_dir():
        shots = sorted((p for p in shots_dir.glob("*.png") if p.is_file()),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        for index, path in enumerate(shots):
            if index < int(cfg["shots_keep"]):
                continue                     # 最近 N 张无条件保留
            if _age_days(path, now) > float(cfg["shots_days"]):
                result["shots"].append(path)

    voice_dir = root / "voice"
    if voice_dir.is_dir():
        for path in voice_dir.glob("*.wav"):
            if path.is_file() and _age_days(path, now) > float(cfg["voice_days"]):
                result["voice"].append(path)
        for path in voice_dir.glob("*.mp3"):
            if path.is_file() and _age_days(path, now) > float(cfg["voice_days"]):
                result["voice"].append(path)

    sessions_dir = root / "sessions"
    if sessions_dir.is_dir():
        sessions = sorted((p for p in sessions_dir.glob("*.json") if p.is_file()),
                          key=lambda p: p.stat().st_mtime, reverse=True)
        keep = int(cfg["sessions_keep"])
        result["sessions"] = list(sessions[keep:])

    return {kind: files for kind, files in result.items() if files}


def _move(path: Path, archive: Path) -> bool:
    try:
        archive.mkdir(parents=True, exist_ok=True)
        target = archive / path.name
        counter = 1
        while target.exists():
            target = archive / ("%s-%d%s" % (path.stem, counter, path.suffix))
            counter += 1
        shutil.move(str(path), str(target))
        return True
    except OSError:
        return False


def apply(moves: dict[str, list[Path]], archive_dir: Path | str = ARCHIVE_DIR) -> dict:
    """执行 plan 的结果：挪进 archive，返回统计。"""
    archive_root = Path(archive_dir)
    stats = {"moved": 0, "failed": 0, "kinds": {}}
    for kind, files in moves.items():
        moved = 0
        for path in files:
            if _move(Path(path), archive_root / kind):
                moved += 1
            else:
                stats["failed"] += 1
        stats["kinds"][kind] = moved
        stats["moved"] += moved
    return stats


def rotate(data_dir: Path | str = DATA_DIR, archive_dir: Path | str = ARCHIVE_DIR,
           now: float | None = None, **options) -> dict:
    moves = plan(data_dir, now=now, **options)
    if not moves:
        return {"moved": 0, "failed": 0, "kinds": {}}
    stats = apply(moves, archive_dir)
    log.info("data 轮转：%s", stats["kinds"])
    return stats


def _main() -> int:
    log.setLevel(20)
    stats = rotate()
    print("轮转完成：%s" % stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
