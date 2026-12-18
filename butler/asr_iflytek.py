"""讯飞「语音听写」WebAPI 客户端（流式，16k 16bit 单声道）。

为什么要接它：云端中文识别比本地 whisper 准、快，而且不吃内存。
依赖：aiohttp（装 edge-tts 时已经带上了），不需要额外的 SDK。

需要在 config.json 里填三个值：app_id / api_key / api_secret，
在讯飞开放平台（console.xfyun.cn）创建「语音听写（流式版）」应用后可以拿到。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
from email.utils import formatdate
from urllib.parse import quote

HOST = "iat-api.xfyun.cn"
PATH = "/v2/iat"
FRAME_BYTES = 1280          # 40ms @ 16kHz 16bit 单声道


def ready(cfg: dict) -> bool:
    cfg = cfg or {}
    return all(cfg.get(k) for k in ("app_id", "api_key", "api_secret"))


def _auth_url(api_key: str, api_secret: str) -> str:
    date = formatdate(timeval=None, localtime=False, usegmt=True)
    origin = "host: %s\ndate: %s\nGET %s HTTP/1.1" % (HOST, date, PATH)
    signed = hmac.new(api_secret.encode("utf-8"), origin.encode("utf-8"),
                      hashlib.sha256).digest()
    signature = base64.b64encode(signed).decode("ascii")
    authorization_origin = ('api_key="%s", algorithm="hmac-sha256", '
                            'headers="host date request-line", signature="%s"'
                            % (api_key, signature))
    authorization = base64.b64encode(authorization_origin.encode("utf-8")).decode("ascii")
    return ("wss://%s%s?authorization=%s&date=%s&host=%s"
            % (HOST, PATH, quote(authorization), quote(date), HOST))


def pcm16(audio) -> bytes:
    """float32 [-1,1] 的 numpy 数组 -> 16bit 小端 PCM。"""
    import numpy as np

    data = np.clip(np.asarray(audio, dtype="float32"), -1.0, 1.0)
    return (data * 32767).astype("<i2").tobytes()


def _business(domain: str, accent: str) -> dict:
    return {"language": "zh_cn", "domain": domain, "accent": accent, "vad_eos": 3000}


async def _run(audio: bytes, cfg: dict, timeout: float = 30.0) -> str:
    import aiohttp

    url = _auth_url(cfg["api_key"], cfg["api_secret"])
    business = _business(cfg.get("domain", "iat"), cfg.get("accent", "mandarin"))
    text = ""
    session_timeout = aiohttp.ClientTimeout(total=timeout)

    async with aiohttp.ClientSession(timeout=session_timeout) as session:
        async with session.ws_connect(url) as ws:
            chunks = [audio[i:i + FRAME_BYTES] for i in range(0, len(audio), FRAME_BYTES)]
            if not chunks:
                chunks = [b""]

            for index, chunk in enumerate(chunks):
                first = index == 0
                last = index == len(chunks) - 1
                payload = {
                    "data": {
                        "status": 0 if first else (2 if last else 1),
                        "format": "audio/L16;rate=16000",
                        "encoding": "raw",
                        "audio": base64.b64encode(chunk).decode("ascii"),
                    }
                }
                if first:
                    payload["common"] = {"app_id": cfg["app_id"]}
                    payload["business"] = business
                await ws.send_str(json.dumps(payload))
                if not last:
                    await asyncio.sleep(0.02)      # 别把服务端冲爆

            async for message in ws:
                if message.type != aiohttp.WSMsgType.TEXT:
                    continue
                body = json.loads(message.data)
                if body.get("code") not in (0, None):
                    raise RuntimeError("讯飞返回错误 %s：%s"
                                       % (body.get("code"), body.get("message")))
                data = body.get("data") or {}
                result = data.get("result")
                if result:
                    piece = "".join(cw.get("w", "")
                                    for item in result.get("ws") or []
                                    for cw in item.get("cw") or [])
                    if result.get("pgs") == "rpl":
                        text = text[:-1] + piece if text else piece
                    else:
                        text += piece
                if data.get("status") == 2:
                    break
    return text.strip()


def recognize(audio, cfg: dict, timeout: float = 30.0) -> str:
    """阻塞接口：把一段音频发到讯飞，返回识别文本。"""
    if not ready(cfg):
        raise RuntimeError("讯飞语音未配置（缺 app_id / api_key / api_secret）")
    return asyncio.run(_run(pcm16(audio), cfg, timeout))


async def _probe(cfg: dict, timeout: float = 4.0) -> None:
    """只握手、不发音频：验签名能不能过。"""
    import aiohttp

    url = _auth_url(cfg["api_key"], cfg["api_secret"])
    session_timeout = aiohttp.ClientTimeout(total=timeout)
    async with aiohttp.ClientSession(timeout=session_timeout) as session:
        async with session.ws_connect(url):
            return


def probe(cfg: dict, timeout: float = 4.0) -> tuple[bool, str]:
    """联网探一次鉴权，返回 (通不通, 说明)。

    只填了 key 不等于能用：2026-10-23 整整一天都是 401，自检却显示"已配置"，
    表现成"语音每次都慢一截再退回本地"。所以自检这里真握手一次。
    """
    if not ready(cfg):
        return False, "未配置（会走本地）"
    try:
        asyncio.run(_probe(cfg, timeout))
    except Exception as exc:  # noqa: BLE001
        detail = str(exc)
        if "401" in detail:
            return False, "鉴权失败 401（key/secret、服务是否开通、系统时间）"
        if "403" in detail:
            return False, "鉴权失败 403（服务未开通或被禁用）"
        return False, "连不上：%s" % type(exc).__name__
    return True, "鉴权通过（已联网验证）"
