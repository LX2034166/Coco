"""把 tools/export_icon.ps1 导出的 BGRA 缓冲打包成多尺寸 ICO。

    python tools\\export_icon.ps1 对应的 PowerShell 步骤 -> 本脚本 -> assets\\coco.ico

只依赖标准库；ICO 里每个尺寸都是 32 位 DIB，Windows 各版本都能正确取用。
"""
from __future__ import annotations

import os
import struct
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "assets" / "_build"
ICON = ROOT / "assets" / "coco.ico"
PREVIEW = ROOT / "assets" / "coco-256.png"


def read_bgra(path: Path, size: int) -> bytes:
    raw = path.read_bytes()
    if len(raw) != size * size * 4:
        raise ValueError("%s 大小不对：%d，应为 %d" % (path.name, len(raw), size * size * 4))
    # BGRA -> RGBA
    out = bytearray(raw)
    out[0::4], out[2::4] = raw[2::4], raw[0::4]
    return bytes(out)


def dib(size: int, rgba: bytes) -> bytes:
    """ICO 里的 32 位 DIB：自下而上 BGRA + 全零 AND 掩码。"""
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0,
                         size * size * 4, 0, 0, 0, 0)
    body = bytearray()
    stride = size * 4
    for y in range(size - 1, -1, -1):
        row = rgba[y * stride:(y + 1) * stride]
        for x in range(size):
            r, g, b, a = row[x * 4:x * 4 + 4]
            body += bytes((b, g, r, a))
    mask_row = ((size + 31) // 32) * 4
    body += b"\x00" * (mask_row * size)
    return header + bytes(body)


def write_ico(path: Path, images: dict[int, bytes]) -> None:
    count = len(images)
    header = struct.pack("<HHH", 0, 1, count)
    entries = b""
    payload = b""
    offset = 6 + 16 * count
    for size in sorted(images):
        blob = dib(size, images[size])
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0,
                               1, 32, len(blob), offset)
        payload += blob
        offset += len(blob)
    _atomic_write(path, header + entries + payload)


def _atomic_write(path: Path, data: bytes) -> None:
    """先写临时文件再替换：图标正被资源管理器或托盘读着时，直接覆盖会失败。"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except OSError:
            if attempt == 5:
                raise
            time.sleep(0.25)


def write_png(path: Path, size: int, rgba: bytes) -> None:
    raw = bytearray()
    for y in range(size):
        raw.append(0)
        raw += rgba[y * size * 4:(y + 1) * size * 4]

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    path_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b""))
    _atomic_write(path, path_bytes)


def main() -> int:
    files = sorted(BUILD.glob("icon-*.bgra"))
    if not files:
        raise SystemExit("没找到 %s\\icon-*.bgra，先跑 tools\\export_icon.ps1" % BUILD)

    images = {}
    for path in files:
        size = int(path.stem.split("-")[1])
        images[size] = read_bgra(path, size)

    write_ico(ICON, images)
    write_png(PREVIEW, 256, images[256])
    print("已生成 %s（%d 个尺寸：%s）" % (ICON.name, len(images),
                                     ", ".join(str(s) for s in sorted(images))))
    print("预览 %s" % PREVIEW)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
