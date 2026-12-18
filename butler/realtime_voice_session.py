"""实时语音轮次状态；旧音频及迟到的模型结果不得进入新轮次。"""
import threading


class VoiceSession:
    def __init__(self):
        self._lock = threading.RLock()
        self._generation = 0
        self._active = False
        self._state = "stopped"
        self._playback = None

    def start(self):
        with self._lock:
            if self._active:
                raise ValueError("语音通话已经开启")
            self._generation += 1
            self._active, self._state, self._playback = True, "listening", None
            return self._generation

    def stop(self):
        with self._lock:
            old = self._playback
            self._generation += 1
            self._active, self._state, self._playback = False, "stopped", None
            return old

    def snapshot(self):
        with self._lock:
            return {"active": self._active, "state": self._state, "generation": self._generation}

    def current(self, generation):
        with self._lock:
            return self._active and generation == self._generation

    def utterance(self):
        with self._lock:
            if not self._active:
                raise ValueError("语音通话未开启")
            previous = self._playback
            self._generation += 1
            self._state, self._playback = "thinking", None
            return self._generation, previous

    def playback(self, generation, handle):
        with self._lock:
            if not self._active or generation != self._generation or self._state not in ("thinking", "listening"):
                return False
            self._state, self._playback = "speaking", handle
            return True

    def finished(self, generation):
        with self._lock:
            if not self._active or generation != self._generation:
                return False
            self._state, self._playback = "listening", None
            return True
