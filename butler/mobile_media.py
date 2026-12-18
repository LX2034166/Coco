"""手机音频：受限上传、本机解码/识别、沿用电脑声线合成，不操作电脑音频设备。"""
from __future__ import annotations

import asyncio
import io
from pathlib import Path
import tempfile
import wave

from .paths import DATA_DIR

MAX_AUDIO = 6 * 1024 * 1024
MAX_SECONDS = 62  # 客户端60秒上限，为编码尾帧保留少量余量。


def decode_audio(payload):
    import av
    import numpy as np
    if not 100 <= len(payload) <= MAX_AUDIO:
        raise ValueError("录音为空或超过6MB，请缩短后重试")
    chunks, count = [], 0
    try:
        with av.open(io.BytesIO(payload)) as container:
            resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
            for index, frame in enumerate(container.decode(audio=0)):
                if index >= 12000:
                    raise ValueError("录音片段过多，请缩短后重试")
                for converted in resampler.resample(frame):
                    values = converted.to_ndarray().reshape(-1)
                    count += len(values)
                    if count > 16000 * MAX_SECONDS:
                        raise ValueError("单次录音最多60秒")
                    chunks.append(values)
            for converted in resampler.resample(None):
                values = converted.to_ndarray().reshape(-1)
                count += len(values)
                if count > 16000 * MAX_SECONDS:
                    raise ValueError("单次录音最多60秒")
                chunks.append(values)
    except ValueError:
        raise
    except Exception:
        raise ValueError("无法读取这段录音，请重新录制") from None
    if not chunks or count < 1600:
        raise ValueError("录音太短，请按住说完后再松开")
    audio = np.clip(np.concatenate(chunks).astype(np.float32), -1, 1)
    if float(np.max(np.abs(audio))) < 0.0001:
        return np.zeros(0, dtype=np.float32)
    return audio


class MobileMedia:
    def __init__(self, settings=None):
        self.settings = settings or (lambda: {})
        self._jobs = {}

    async def _run(self, kind, function, *args):
        previous = self._jobs.get(kind)
        if previous is not None and not previous.done():
            raise ValueError("上一段语音仍在处理，请稍后重试")
        job = asyncio.create_task(asyncio.to_thread(function, *args))
        self._jobs[kind] = job
        # 客户端断开或超时后不再排队启动新线程；原作业结束后才能再次处理。
        job.add_done_callback(lambda future: future.exception() if not future.cancelled() else None)
        try:
            return await asyncio.wait_for(asyncio.shield(job), timeout=90)
        except asyncio.TimeoutError:
            raise ValueError("语音处理超时，请稍后重试；本次不会自动发送消息") from None

    async def transcribe(self, payload):
        return await self._run("asr", self._transcribe, payload)

    def _transcribe(self, payload):
        from . import voice
        import numpy as np
        audio = decode_audio(payload)
        if not len(audio):
            raise ValueError("没有听清说话内容，请靠近麦克风重试")
        folder = DATA_DIR / "voice"
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="mobile-asr-", dir=folder) as temporary:
            path = Path(temporary) / "input.wav"
            with wave.open(str(path), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(16000)
                output.writeframes((audio * 32767).astype(np.int16).tobytes())
            text = voice.transcribe(path, timeout_sec=45).strip()
        if not text or len(text) > 8000:
            raise ValueError("没有识别到有效文字，请重新说一次")
        return text

    async def synthesize(self, text):
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= 1600:
            raise ValueError("单次朗读需要1至1600字，请选择较短的一段")
        return await self._run("tts", self._synthesize, text.strip())

    def _synthesize(self, text):
        from . import voice
        config = dict(self.settings())
        folder = DATA_DIR / "voice"
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="mobile-tts-", dir=folder) as temporary:
            path = voice.synthesize(text, out_path=Path(temporary) / "output.wav",
                                    voice_name=str(config.get("voice_name", "")),
                                    rate=voice.conversation_rate(text, int(config.get("rate", 0))))
            if path.stat().st_size > 16 * 1024 * 1024:
                raise ValueError("朗读音频过长，请选择较短的一段")
            return path.read_bytes()
