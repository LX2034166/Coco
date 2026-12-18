"""可停止的本地麦克风采集；上层需明确开启并处理回声。"""
import queue
import threading
import time

from .realtime_vad import SpeechSegmenter, recognize_local


class LocalCapture:
    """麦克风、分段和本地识别分线程；事件回调不得直接操作 Tk 控件。"""
    def __init__(self, emit, *, silence_seconds=1.2, device=None, stream_factory=None,
                 recognizer=recognize_local, processor=None, recognition_error="本地语音识别未完成。"):
        self.emit, self.device, self.stream_factory, self.recognizer = emit, device, stream_factory, recognizer
        self.silence_seconds = silence_seconds
        self.processor = processor
        self.recognition_error = recognition_error
        self.stop_event = threading.Event()
        self.jobs = queue.Queue(maxsize=2)
        self._lock = threading.Lock()
        self._active = False
        self._deadline = 0.0
        self._stream = None
        self._capture_thread = self._recognition_thread = None

    def start(self):
        with self._lock:
            if self._active:
                raise ValueError("麦克风采集已开启")
            if any(t and t.is_alive() for t in (self._capture_thread, self._recognition_thread)):
                raise ValueError("上一轮麦克风采集仍在退出，请稍后重试")
            self.jobs = queue.Queue(maxsize=2)
            self._active = True
            self.stop_event.clear()
            self._deadline = time.monotonic() + 7200
            self._recognition_thread = threading.Thread(target=self._recognize, daemon=True, name="voice-recognize")
            self._capture_thread = threading.Thread(target=self._capture, daemon=True, name="voice-capture")
            try:
                self._recognition_thread.start()
                self._capture_thread.start()
            except Exception:
                self.stop_event.set()
                self._active = False
                raise

    def _notify(self, kind, **fields):
        if not self.stop_event.is_set():
            self.emit({"type": kind, **fields})

    def _capture(self):
        try:
            if self.stream_factory is None:
                import sounddevice
                factory = sounddevice.InputStream
            else:
                factory = self.stream_factory
            vad = SpeechSegmenter(silence_seconds=self.silence_seconds)
            started = False
            segment_id = 0
            with factory(samplerate=16000, channels=1, dtype="float32", blocksize=1600, device=self.device) as stream:
                with self._lock:
                    self._stream = stream
                self._notify("voice_listening")
                while not self.stop_event.is_set() and time.monotonic() < self._deadline:
                    frame, overflow = stream.read(1600)
                    if self.stop_event.is_set():
                        break
                    if overflow:
                        vad.reset()
                        started = False
                        self._notify("voice_capture_error", message="麦克风采集溢出，请检查设备。")
                        continue
                    if self.processor is not None:
                        frame = self.processor.process(frame)
                    _, audio = vad.push(frame)
                    if not started and vad.voiced >= 3200:
                        started = True
                        segment_id += 1
                        self._notify("voice_speech_started", segment_id=segment_id)
                    if audio is not None:
                        started = False
                        try:
                            self.jobs.put_nowait((segment_id, audio))
                        except queue.Full:
                            self._notify("voice_capture_error", message="语音识别繁忙，本句话没有提交。")
                            self._notify("voice_utterance", text="", segment_id=segment_id)
                    elif not vad.frames:
                        started = False
        except Exception:
            self._notify("voice_capture_error", message="麦克风采集不可用，请检查设备。")
        finally:
            self.stop_event.set()
            with self._lock:
                self._stream = None
                self._active = False
            self.emit({"type": "voice_capture_stopped"})

    def _recognize(self):
        while not self.stop_event.is_set() and time.monotonic() < self._deadline:
            try:
                segment_id, audio = self.jobs.get(timeout=.2)
            except queue.Empty:
                continue
            try:
                text = self.recognizer(audio)
                if not self.stop_event.is_set():
                    self._notify("voice_utterance", text=text, segment_id=segment_id)
            except Exception:
                self._notify("voice_capture_error", message=self.recognition_error)
                self._notify("voice_utterance", text="", segment_id=segment_id)
            finally:
                self.jobs.task_done()

    def stop(self):
        self.stop_event.set()
        with self._lock:
            self._active = False
            stream = self._stream
        if stream is not None:
            try:
                abort = getattr(stream, "abort", None)
                if callable(abort):
                    abort()
            except Exception:
                pass  # 采集线程退出时仍会关闭上下文。
        for worker in (self._capture_thread, self._recognition_thread):
            if worker and worker is not threading.current_thread():
                worker.join(timeout=1)
        return not (self._capture_thread and self._capture_thread.is_alive())
