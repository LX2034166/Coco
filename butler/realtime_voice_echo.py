"""WebRTC AEC3：将实际播放的 PCM 作为外放回声消除参考。"""
from collections import deque
import threading

import numpy as np


class AcousticEchoControl:
    def __init__(self, *, processor=None):
        if processor is None:
            from pywebrtc_audio import AudioProcessor
            processor = AudioProcessor(sample_rate=16000, echo_cancellation=True,
                                       noise_suppression=True, stream_delay_ms=100)
        self.processor = processor
        self._lock = threading.Lock()
        self._far = deque()
        self._count = 0

    def reference(self, pcm):
        # 播放为 24kHz，每个 100ms 分片恰好重采样为 1600 点。
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        count = len(samples) * 2 // 3
        if not count:
            return
        far = np.interp(np.arange(count) * 1.5, np.arange(len(samples)), samples).astype(np.float32)
        with self._lock:
            self._far.append(far)
            self._count += len(far)
            while self._count > 32000:
                self._count -= len(self._far.popleft())

    def process(self, frame):
        near = np.asarray(frame, dtype=np.float32).reshape(-1)
        far = np.zeros(len(near), dtype=np.float32)
        with self._lock:
            offset = 0
            while self._far and offset < len(far):
                block = self._far.popleft()
                n = min(len(block), len(far) - offset)
                far[offset:offset+n] = block[:n]
                offset += n
                self._count -= n
                if n < len(block):
                    self._far.appendleft(block[n:])
        # 只有采集线程调用 processor，播放线程仅更新参考队列。
        return self.processor.process(near, far)
