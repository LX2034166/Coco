"""本地语音协调器：负责采集、轮次和播放，不直接调用 UI 或模型。"""
import threading

from .qwen_voice_backend import QwenVoiceBackend
from .realtime_voice_capture import LocalCapture
from .realtime_voice_player import play_pcm
from .realtime_voice_session import VoiceSession


class LocalConversation:
    def __init__(self, root, emit, *, silence_seconds=1.2, capture_factory=LocalCapture,
                 backend=None, player=play_pcm, audio_mode="headphones"):
        self.emit = emit
        self.session = VoiceSession()
        self.backend = backend or QwenVoiceBackend(root)
        self.player = player
        if audio_mode not in ("headphones", "speakers"):
            raise ValueError("音频设备模式无效")
        self.echo = None
        if audio_mode == "speakers":
            from .realtime_voice_echo import AcousticEchoControl
            self.echo = AcousticEchoControl()
        self.capture = capture_factory(self._event, silence_seconds=silence_seconds, processor=self.echo)
        self._lock = threading.RLock()
        self._utterance_generations = {}
        self._pending_text = []
        self._latest_segment = None
        self._cancel = None
        self._player_thread = None
        self._stopped = threading.Event()

    def start(self, *, cancelled=lambda: False):
        self.backend.check_available()
        self.backend.prepare(cancelled=lambda: self._stopped.is_set() or cancelled())
        with self._lock:
            if self._stopped.is_set() or cancelled():
                raise InterruptedError("通话已停止")
            self.session.start()
            try:
                self.capture.start()
                self.emit({"type": "voice_call_runtime", **getattr(self.backend, "runtime_info", {})})
            except Exception:
                self.session.stop()
                self.backend.close()
                raise

    def _event(self, event):
        kind = event.get("type")
        if not self.session.snapshot()["active"]:
            return
        if kind == "voice_speech_started":
            with self._lock:
                if self._cancel is not None:
                    self._cancel.set()
                token, _ = self.session.utterance()
                self._latest_segment = event.get("segment_id")
                self._utterance_generations[self._latest_segment] = token
            self.emit({"type": "voice_call_listening", "generation": token})
        elif kind == "voice_utterance":
            with self._lock:
                segment = event.get("segment_id")
                token = self._utterance_generations.pop(segment, None)
                if token is None:
                    return
                if event.get("text"):
                    self._pending_text.append(event["text"])
                if not self._utterance_generations:
                    text = "\n".join(self._pending_text)
                    self._pending_text.clear()
                    current = self.session.snapshot()["generation"]
                    self.emit({"type": "voice_call_utterance", "text": text, "generation": current})
        else:
            self.emit(event)

    def speak(self, generation, text):
        cancel = threading.Event()
        with self._lock:
            previous = self._player_thread
            if not self.session.playback(generation, cancel):
                return False
            self._cancel = cancel
            def run():
                ok = True
                try:
                    if previous and previous.is_alive():
                        previous.join(timeout=5)
                        if previous.is_alive():
                            raise RuntimeError("上一段语音仍在退出")
                    if cancel.is_set() or not self.session.current(generation):
                        return
                    kwargs = {"cancelled": cancel.is_set}
                    if self.echo is not None:
                        kwargs["on_frame"] = self.echo.reference
                    self.player(self.backend.chunks(text, cancelled=cancel.is_set), **kwargs)
                except InterruptedError:
                    pass
                except Exception:
                    ok = False
                    if self.session.current(generation):
                        self.emit({"type": "voice_call_error", "message": "语音播放未完成，请检查语音设置或服务状态"})
                finally:
                    with self._lock:
                        if self._cancel is cancel:
                            self._cancel = None
                    if self.session.finished(generation):
                        self.emit({"type": "voice_call_playback_done", "ok": ok})
            self._player_thread = threading.Thread(target=run, daemon=True, name="voice-playback")
            self._player_thread.start()
        return True

    def interrupt(self):
        with self._lock:
            if not self.session.snapshot()["active"]:
                return
            if self._cancel is not None:
                self._cancel.set()
            self.session.utterance()

    def stop(self):
        self._stopped.set()
        with self._lock:
            self.session.stop()
            self._utterance_generations.clear()
            self._pending_text.clear()
            self._latest_segment = None
            if self._cancel is not None:
                self._cancel.set()
        microphone_closed = self.capture.stop()
        worker = self._player_thread
        if worker and worker is not threading.current_thread():
            worker.join(timeout=2)
        self.backend.close()
        return microphone_closed
