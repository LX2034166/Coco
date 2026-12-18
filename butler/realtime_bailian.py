"""百炼 Qwen3.8 Realtime WebSocket 协议适配；业务状态由调用方管理。"""
import asyncio
import base64
import json
from urllib.parse import urlencode


def session_update(*, voice="", instructions="", silence_seconds=1.2):
    output = {"format": {"type": "pcm", "sample_rate": 24000}}
    if voice:
        output["voice"] = voice
    return {"type": "session.update", "session": {
        "modalities": ["text", "audio"], "instructions": instructions,
        "turn_detection": {"type": "semantic_vad", "silence_duration_ms": int(silence_seconds * 1000)},
        "audio": {"input": {"format": {"type": "pcm", "sample_rate": 16000,
                   "sample_format": "s16le", "channels": 1, "packing": "interleaved", "channel_layout": "mono"}},
                  "output": output},
    }}


def audio_event(pcm):
    if not isinstance(pcm, bytes) or not pcm or len(pcm) % 2 or len(pcm) > 32000:
        raise ValueError("输入须为不超过 1 秒的 16 位单声道 PCM 音频")
    return {"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm).decode("ascii")}


class BailianConnection:
    """只管理连接与数据传输；不保存、打印音频、正文或凭据。"""
    def __init__(self, config, *, client_factory=None):
        self._config = config
        self._client_factory = client_factory
        self._client = self._ws = None

    async def connect(self, *, instructions=""):
        if self._ws is not None:
            raise ValueError("连接已开启")
        if not self._config.get("cloud_url") or not self._config.get("api_key"):
            raise ValueError("请先填写百炼地址与凭据")
        from .realtime_voice_settings import _validate
        config = _validate(self._config)
        # Omni 连接器独立保留；Coco 当前的语音层使用 ASR/TTS 连接器。
        config["cloud_model"] = self._config.get("cloud_model") or "qwen3.8-omni-flash-realtime"
        if not config["cloud_model"].startswith("qwen3.8-omni-"):
            raise ValueError("此适配器当前仅支持 Qwen3.8 Omni Realtime 协议")
        if self._client_factory is None:
            import aiohttp
            self._client_factory = aiohttp.ClientSession
        self._client = self._client_factory()
        try:
            url = config["cloud_url"] + "?" + urlencode({"model": config["cloud_model"]})
            self._ws = await asyncio.wait_for(self._client.ws_connect(
                url, headers={"Authorization": "Bearer " + config["api_key"]}, heartbeat=20), timeout=15)
            await self._ws.send_json(session_update(voice=config["voice"], instructions=instructions,
                                                    silence_seconds=config["silence_seconds"]))
        except asyncio.CancelledError:
            await self.close()
            raise
        except Exception:
            await self.close()
            raise RuntimeError("百炼语音连接未建立，请检查网络、地址和授权") from None

    async def send_audio(self, pcm):
        if self._ws is None:
            raise ValueError("语音连接未开启")
        await self._ws.send_json(audio_event(pcm))

    async def cancel_response(self):
        if self._ws is not None:
            await self._ws.send_json({"type": "response.cancel"})

    async def receive(self):
        if self._ws is None:
            raise ValueError("语音连接未开启")
        import aiohttp
        msg = await self._ws.receive()
        if msg.type != aiohttp.WSMsgType.TEXT:
            raise RuntimeError("语音连接已断开")
        try:
            event = json.loads(msg.data)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise ValueError()
            if event["type"] == "error":
                raise RuntimeError("百炼语音服务返回错误，请检查配置与用量")
            if event["type"] == "response.audio.delta":
                event["audio"] = base64.b64decode(event.pop("delta"), validate=True)
            return event
        except (ValueError, TypeError, KeyError):
            raise RuntimeError("百炼语音返回了无效数据") from None

    async def close(self):
        ws, client = self._ws, self._client
        self._ws = self._client = None
        if ws is not None:
            await ws.close()
        if client is not None:
            await client.close()
