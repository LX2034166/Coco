"""独立音乐播放器；不调用 voice.stop，不影响 Coco 的语音流。"""
from __future__ import annotations

import threading
import time


class DeskPlayer:
    def __init__(self, events):
        self.events = events
        self.thread = None
        self.cancel = threading.Event()
        self.paused = threading.Event()
        self.generation = 0
        self.volume = .35

    @property
    def active(self):
        return self.thread is not None and self.thread.is_alive()

    def play(self, tracks):
        if self.active:
            raise ValueError("请先停止当前播放，再换一首")
        self.cancel = threading.Event()
        self.paused.clear()
        self.generation += 1
        generation, cancel = self.generation, self.cancel
        self.thread = threading.Thread(target=self._run, args=(tracks, generation, cancel),
                                       daemon=True, name="coco-desk-music")
        self.thread.start()

    def stop(self):
        self.cancel.set()
        self.paused.clear()

    def pause(self):
        if self.paused.is_set():
            self.paused.clear()
        else:
            self.paused.set()

    def _run(self, tracks, generation, cancel):
        try:
            import av
            import numpy as np
            import sounddevice as sd
            for track in tracks[:12]:
                if cancel.is_set():
                    break
                try:
                    with open(track["path"], "rb") as source, av.open(source) as container:
                        stream = container.streams.audio[0]
                        resampler = av.AudioResampler(format="fltp", layout="stereo", rate=48000)
                        self.events.put({"type": "desk_playback", "generation": generation,
                                         "state": "playing", "title": track["title"], "track_id": track["id"]})
                        deadline = time.monotonic() + 3 * 3600
                        with sd.OutputStream(samplerate=48000, channels=2, dtype="float32") as output:
                            def write(converted):
                                samples = converted.to_ndarray().T
                                for offset in range(0, len(samples), 2048):
                                    while self.paused.is_set() and not cancel.is_set() and time.monotonic() < deadline:
                                        cancel.wait(.05)
                                    if cancel.is_set() or time.monotonic() >= deadline:
                                        return
                                    output.write(np.ascontiguousarray(samples[offset:offset + 2048] * self.volume))
                            for frame in container.decode(stream):
                                if cancel.is_set() or time.monotonic() >= deadline:
                                    break
                                for converted in resampler.resample(frame):
                                    write(converted)
                            if not cancel.is_set():
                                for converted in resampler.resample(None):
                                    write(converted)
                        if cancel.is_set():
                            break
                except Exception:
                    self.events.put({"type": "desk_playback", "generation": generation,
                                     "state": "error", "title": track["title"],
                                     "message": "播放失败：文件可能已移动、格式无法解码，或音频设备不可用。"})
                    return
        except Exception:
            self.events.put({"type": "desk_playback", "generation": generation,
                             "state": "error", "message": "音乐播放器暂不可用，请检查音频依赖。"})
            return
        self.events.put({"type": "desk_playback", "generation": generation, "state": "stopped"})
