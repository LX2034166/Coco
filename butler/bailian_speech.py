"""百炼实时 ASR/TTS 语音层：Coco 的大脑、工具和审查继续走原有引擎。"""
import asyncio
import base64
import json
import queue
import threading
import time
from urllib.parse import urlencode
import uuid

import aiohttp

from .realtime_voice_settings import _validate

DEFAULT_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"


class SpeechServiceError(RuntimeError):
    """仅由本模块的固定提示构造，禁止携带厂商返回正文或私有配置。"""


def event(kind, **fields):
    return {"type": kind, "event_id": "event_" + uuid.uuid4().hex, **fields}


def configure_asr():
    return event("session.update", session={"input_audio_format": "pcm", "sample_rate": 16000,
                 "input_audio_transcription": {"language": "zh"}, "turn_detection": None})


def configure_tts(voice):
    return event("session.update", session={"voice": voice or "Cherry", "mode": "commit",
                 "language_type": "Chinese", "response_format": "pcm", "sample_rate": 24000})


class BailianSpeechBackend:
    def __init__(self, config, *, client_factory=None):
        self._config = _validate(config)
        self._factory = client_factory or aiohttp.ClientSession
        self._closed = threading.Event()
        self._call_cancelled = lambda: False
        self.runtime_info = {"speech_backend": "bailian"}

    def check_available(self):
        cfg = self._config
        if not cfg.get("api_key"):
            raise SpeechServiceError("请先在设置 → 能力与管理 → 实时语音中填写百炼 API Key")
        if not cfg["cloud_model"].startswith(("qwen3-tts-", "qwen-tts-")) or "realtime" not in cfg["cloud_model"]:
            raise SpeechServiceError("语音合成需选择 Qwen TTS Realtime 模型；Omni 模型使用不同协议")
        if not cfg["cloud_asr_model"].startswith(("qwen3-asr-", "qwen-asr-")) or "realtime" not in cfg["cloud_asr_model"]:
            raise SpeechServiceError("语音识别需选择 Qwen ASR Realtime 模型")

    def _cancel(self, callback=lambda: False):
        return self._closed.is_set() or self._call_cancelled() or callback()

    async def _wait(self, operation, *, cancelled, timeout=15):
        task = asyncio.ensure_future(operation)
        deadline = time.monotonic() + timeout
        try:
            for _ in range(int(timeout * 10) + 2):
                if self._cancel(cancelled):
                    raise InterruptedError("语音已停止")
                if time.monotonic() >= deadline:
                    raise SpeechServiceError("百炼语音等待超时，请检查网络或稍后再试")
                ready, _pending = await asyncio.wait({task}, timeout=.1)
                if ready:
                    return task.result()
            raise SpeechServiceError("百炼语音等待超时")
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _receive(self, ws, *, cancelled, timeout=30):
        msg = await self._wait(ws.receive(), cancelled=cancelled, timeout=timeout)
        if msg.type != aiohttp.WSMsgType.TEXT:
            raise SpeechServiceError("百炼语音连接已中断，请重新开始通话")
        try:
            value = json.loads(msg.data)
            if not isinstance(value, dict) or not isinstance(value.get("type"), str):
                raise ValueError()
        except (ValueError, TypeError):
            raise SpeechServiceError("百炼语音返回了无效数据") from None
        if value["type"] == "error" or value["type"].endswith("transcription.failed"):
            raise SpeechServiceError("百炼语音请求未完成，请检查模型、音色、授权与用量")
        return value

    async def _run(self, role, body, *, cancelled=lambda: False):
        self.check_available()
        client = self._factory(timeout=aiohttp.ClientTimeout(total=60, sock_connect=10), trust_env=False)
        ws = None
        try:
            model = self._config["cloud_model" if role == "tts" else "cloud_asr_model"]
            url = (self._config["cloud_url"] or DEFAULT_URL) + "?" + urlencode({"model": model})
            ws = await self._wait(client.ws_connect(url, headers={"Authorization": "Bearer " + self._config["api_key"]},
                                  heartbeat=20, max_msg_size=2_000_000), cancelled=cancelled)
            update = configure_tts(self._config["voice"]) if role == "tts" else configure_asr()
            await self._wait(ws.send_json(update), cancelled=cancelled)
            for _ in range(30):
                response = await self._receive(ws, cancelled=cancelled, timeout=15)
                if response["type"] == "session.updated":
                    break
            else:
                raise SpeechServiceError("百炼语音未确认会话配置")
            return await body(ws)
        except (InterruptedError, SpeechServiceError):
            raise
        except aiohttp.ClientResponseError as exc:
            if exc.status in (401, 403):
                raise SpeechServiceError("百炼授权未通过，请检查 API Key、所属地域和模型权限") from None
            if exc.status == 429:
                raise SpeechServiceError("百炼语音请求受限，请检查额度或稍后再试") from None
            raise SpeechServiceError("百炼语音连接未建立，请检查地址、模型和服务状态") from None
        except Exception:
            raise SpeechServiceError("百炼语音未完成，请检查网络、地址和配置") from None
        finally:
            if ws is not None:
                try:
                    await asyncio.wait_for(ws.close(), timeout=2)
                except Exception:
                    pass
            await client.close()

    def prepare(self, *, cancelled=lambda: False):
        async def probe():
            async def done(_ws):
                return None
            for role in ("asr", "tts"):
                await self._run(role, done, cancelled=cancelled)
        asyncio.run(probe())

    async def transcribe(self, pcm, *, cancelled=lambda: False):
        if not isinstance(pcm, bytes) or not pcm or len(pcm) % 2 or len(pcm) > 16000 * 2 * 120:
            raise ValueError("语音格式无效")
        async def run(ws):
            for offset in range(0, len(pcm), 16000):
                payload = base64.b64encode(pcm[offset:offset+16000]).decode("ascii")
                await self._wait(ws.send_json(event("input_audio_buffer.append", audio=payload)), cancelled=cancelled)
            await self._wait(ws.send_json(event("input_audio_buffer.commit")), cancelled=cancelled)
            deadline = time.monotonic() + 45
            for _ in range(3000):
                response = await self._receive(ws, cancelled=cancelled, timeout=max(.1, deadline-time.monotonic()))
                if response["type"] == "conversation.item.input_audio_transcription.completed":
                    text = response.get("transcript", "")
                    if not isinstance(text, str) or len(text) > 20000:
                        raise SpeechServiceError("百炼返回的识别文字无效")
                    return text.strip()
                if time.monotonic() >= deadline:
                    break
            raise SpeechServiceError("百炼语音识别超时")
        return await self._run("asr", run, cancelled=cancelled)

    def recognize(self, samples):
        import numpy as np
        data = np.asarray(samples, dtype=np.float32).reshape(-1)
        if not np.all(np.isfinite(data)):
            raise ValueError("语音数据无效")
        pcm = (np.clip(data, -1, 1) * 32767).astype("<i2").tobytes()
        return asyncio.run(self.transcribe(pcm))

    async def synthesize(self, text, emit, *, cancelled=lambda: False):
        if not isinstance(text, str) or not text.strip() or len(text) > 20000:
            raise ValueError("语音文字长度无效")
        from .voice import split_for_speech
        async def run(ws):
            count = 0
            for part in split_for_speech(text, max_chars=400):
                await self._wait(ws.send_json(event("input_text_buffer.append", text=part)), cancelled=cancelled)
                await self._wait(ws.send_json(event("input_text_buffer.commit")), cancelled=cancelled)
                deadline = time.monotonic() + 180
                for _ in range(10000):
                    response = await self._receive(ws, cancelled=cancelled, timeout=max(.1, min(30, deadline-time.monotonic())))
                    if response["type"] == "response.audio.delta":
                        try:
                            data = base64.b64decode(response.get("delta", ""), validate=True)
                            if not data or len(data) % 2 or len(data) > 1_000_000:
                                raise ValueError()
                        except (ValueError, TypeError):
                            raise SpeechServiceError("百炼返回的音频格式无效") from None
                        emit(data)
                        count += 1
                    elif response["type"] == "response.done":
                        if response.get("response", {}).get("status") not in (None, "completed"):
                            raise SpeechServiceError("百炼音频生成未完成")
                        break
                    if time.monotonic() >= deadline:
                        raise SpeechServiceError("百炼音频生成超时")
                else:
                    raise SpeechServiceError("百炼音频事件超过限制")
            if not count:
                raise SpeechServiceError("百炼没有返回音频")
        await self._run("tts", run, cancelled=cancelled)

    def chunks(self, text, *, cancelled=lambda: False):
        events = queue.Queue(maxsize=12)
        stopped = threading.Event()
        def is_cancelled():
            return stopped.is_set() or self._cancel(cancelled)
        def offer(item):
            for _ in range(300):
                if is_cancelled():
                    raise InterruptedError("语音已停止")
                try:
                    events.put(item, timeout=.1)
                    return
                except queue.Full:
                    continue
            raise SpeechServiceError("播放缓冲等待超时")
        def run():
            try:
                asyncio.run(self.synthesize(text, lambda data: offer(("audio", data)), cancelled=is_cancelled))
                offer(("done", None))
            except Exception as exc:
                try:
                    offer(("error", exc if isinstance(exc, SpeechServiceError) else SpeechServiceError("云端语音合成未完成")))
                except (InterruptedError, SpeechServiceError):
                    pass
        worker = threading.Thread(target=run, daemon=True, name="bailian-speech")
        worker.start()
        try:
            deadline = time.monotonic() + 7200
            for _ in range(1000000):
                if time.monotonic() >= deadline:
                    break
                if is_cancelled():
                    raise InterruptedError("语音已停止")
                try:
                    kind, value = events.get(timeout=.1)
                except queue.Empty:
                    if not worker.is_alive():
                        raise SpeechServiceError("云端语音合成未完成")
                    continue
                if kind == "done":
                    return
                if kind == "error":
                    raise value
                yield value
            raise SpeechServiceError("本次语音已达到时长限制")
        finally:
            stopped.set()
            worker.join(timeout=1)

    def close(self):
        self._closed.set()
