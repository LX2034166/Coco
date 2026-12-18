"""本地音频分段：保留起音、限制时长；不做声纹或语义判断。"""
from collections import deque

import numpy as np


class SpeechSegmenter:
    def __init__(self, *, sample_rate=16000, silence_seconds=1.2, max_seconds=30, pre_roll_seconds=.3):
        if not 8000 <= sample_rate <= 48000 or not .5 <= silence_seconds <= 5 or not 3 <= max_seconds <= 120:
            raise ValueError("音频分段参数无效")
        self.sample_rate = sample_rate
        self.silence_samples = int(silence_seconds * sample_rate)
        self.max_samples = int(max_seconds * sample_rate)
        self.pre_roll_samples = int(pre_roll_seconds * sample_rate)
        self.reset()

    def reset(self):
        self.pre_roll = deque()
        self.pre_count = 0
        self.frames = []
        self.count = self.quiet = self.voiced = 0

    def push(self, frame):
        """返回 (检测到开始, 完成的音频或 None)；调用方负责管理麦克风和识别。"""
        data = np.asarray(frame, dtype=np.float32).reshape(-1)
        if data.size == 0 or data.size > self.sample_rate or not np.all(np.isfinite(data)):
            raise ValueError("音频帧无效")
        data = np.clip(data, -1, 1).copy()
        rms = float(np.sqrt(np.mean(data * data)))
        speaking = rms >= .018
        started = False
        if not self.frames:
            self.pre_roll.append(data)
            self.pre_count += len(data)
            while self.pre_roll and self.pre_count - len(self.pre_roll[0]) >= self.pre_roll_samples:
                self.pre_count -= len(self.pre_roll.popleft())
            if not speaking:
                return False, None
            self.frames = list(self.pre_roll)
            self.count = sum(len(part) for part in self.frames)
            self.voiced = len(data)
            started = True
        else:
            self.frames.append(data)
            self.count += len(data)
            self.voiced += len(data) if speaking else 0
        self.quiet = 0 if speaking else self.quiet + len(data)
        if self.quiet < self.silence_samples and self.count < self.max_samples:
            return started, None
        frames, voiced = self.frames, self.voiced
        self.reset()
        # 小于 200ms 的响声不进入识别，仍需在上层处理说话开始误触发。
        return started, np.concatenate(frames) if voiced >= int(.2 * self.sample_rate) else None


def recognize_local(audio, *, sample_rate=16000):
    """只使用已有的本地识别模型，不自动把语音发送到外部。"""
    if sample_rate != 16000:
        raise ValueError("本地识别需要 16 kHz 单声道音频")
    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    if not 1 <= samples.size <= 16000 * 120 or not np.all(np.isfinite(samples)):
        raise ValueError("语音数据无效")
    from . import asr_sensevoice, voice
    if asr_sensevoice.ready():
        return asr_sensevoice.recognize(samples, sample_rate=sample_rate)
    if voice.whisper_ready():
        return voice.whisper_transcribe(samples)
    raise RuntimeError("未找到可用的本地语音识别模型")
