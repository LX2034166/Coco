"""有上限的本机图片副本；会话只保存引用，不保存 base64。"""
from __future__ import annotations

import base64
import hashlib
import io
from pathlib import Path
import re
import uuid

from PIL import Image, ImageOps

from .preferences import UsageLedger

IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})
IMAGE_MARKER = re.compile(r"\[\[BUTLER_IMAGE:([a-f0-9]{32})\]\]")


def supports_vision(cfg):
    from urllib.parse import urlsplit
    if cfg.get("vision"):
        return True
    return (urlsplit(cfg.get("base_url", "")).hostname == "api.deepseek.com"
            and cfg.get("model") in ("deepseek-flash", "deepseek-v4-flash", "deepseek-v4-flash-vision-exp"))


class VisionStore(UsageLedger):
    def __init__(self, database, directory):
        super().__init__(database)
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS vision_assets (id TEXT PRIMARY KEY, digest TEXT, "
                       "width INTEGER,height INTEGER,kind TEXT,task_id TEXT)")

    def import_file(self, source):
        source = Path(source)
        if source.stat().st_size > 20 * 1024 * 1024:
            raise ValueError("单张图片最多 20 MB，请缩小后再附加")
        with Image.open(source) as original:
            if original.width * original.height > 40000000:
                raise ValueError("图片超过 4000 万像素，请先缩小")
            image = ImageOps.exif_transpose(original).convert("RGB")
            return self.save(image)

    def save(self, image, kind="attachment", task_id=""):
        image = image.convert("RGB")
        image.thumbnail((2048, 2048))
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=88)
        raw = output.getvalue()
        asset_id = uuid.uuid4().hex
        target = self.directory / (asset_id + ".jpg")
        with target.open("xb") as stream:
            stream.write(raw)
        with self.connect() as db:
            db.execute("INSERT INTO vision_assets VALUES(?,?,?,?,?,?)", (
                asset_id, hashlib.sha256(raw).hexdigest(), image.width, image.height, kind, task_id))
        return {"id": asset_id, "width": image.width, "height": image.height, "path": str(target)}

    def get(self, asset_id, task_id=""):
        if not re.fullmatch(r"[a-f0-9]{32}", str(asset_id)):
            raise ValueError("无效图片引用")
        with self.connect() as db:
            row = db.execute("SELECT * FROM vision_assets WHERE id=?", (asset_id,)).fetchone()
        if row is None or (row["kind"] == "screen" and row["task_id"] != task_id):
            raise ValueError("截图不属于当前任务，需重新获取")
        target = self.directory / (asset_id + ".jpg")
        if target.is_symlink() or target.resolve().parent != self.directory.resolve():
            raise ValueError("图片引用越出本机图片目录")
        raw = target.read_bytes()
        if len(raw) > 8 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != row["digest"]:
            raise ValueError("图片已变化，请重新添加或截图")
        return base64.b64encode(raw).decode("ascii")


def image_blocks(cfg, message, native=False):
    store = cfg.get("_vision_store")
    if store is None:
        return []
    ids = list(message.get("image_refs") or [])[:4]
    if cfg.get("_allowed_image_refs") is not None:
        ids = [ref for ref in ids if ref in cfg["_allowed_image_refs"]]
    if message.get("role") == "tool":
        ids += [ref for ref in IMAGE_MARKER.findall(str(message.get("text") or ""))[-1:]
                if cfg.get("_latest_screen_ref") in (None, ref)]
    blocks = []
    for asset_id in ids[:4]:
        try:
            data = store.get(asset_id, cfg.get("_visual_task_id", ""))
        except (OSError, ValueError):
            if message.get("image_refs"):
                raise ValueError("附加图片已缺失或变化，请重新添加，未将纯文字响应当作看图结果") from None
            continue
        if not supports_vision(cfg):
            raise ValueError("当前模型未启用看图能力，请在模型设置中选择支持看图的连接")
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}
                      if native else {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + data}})
    return blocks
