"""本地通话界面桥接；Tk 只接收队列事件，音频与模型在后台运行。"""
import threading
import tkinter as tk

from .paths import ROOT
from .realtime_voice_local import LocalConversation
from .realtime_voice_settings import public


class VoiceCallUI:
    def __init__(self, overlay, parent, *, factory=LocalConversation):
        self.o, self.factory = overlay, factory
        self.call = None
        self.active = False
        self._id = 0
        self._turn_generation = None
        self._owns_turn = False
        self._pending = []
        self._pending_generation = None
        self._starting = False
        self._stop_thread = None
        self._start_thread = None
        self._start_cancel = threading.Event()
        self.bar = tk.Frame(overlay.root, bg="#12161c")
        self.bar.pack(fill="x", padx=26, pady=(0, 4), before=parent)
        self.button = tk.Button(self.bar, text="开始通话", command=self.toggle,
                                bg="#171d25", fg="#68b7f5", relief="flat")
        self.button.pack(side="left")
        self.interrupt_button = tk.Button(self.bar, text="打断", command=self.interrupt,
                                          bg="#171d25", fg="#68b7f5", relief="flat", state="disabled")
        self.interrupt_button.pack(side="left", padx=8)
        self.status = tk.StringVar(value="连续语音 · 在设置中选择本地或云端、耳机或外放")
        tk.Label(self.bar, textvariable=self.status, bg="#12161c", fg="#8b98a9",
                 anchor="w", wraplength=650, justify="left").pack(side="left", fill="x", expand=True)

    def toggle(self):
        if self.active:
            self.stop()
            return
        if self._stop_thread is not None and self._stop_thread.is_alive():
            self.status.set("上一通电话正在关闭麦克风，请稍后再试")
            return
        starter = getattr(self, "_start_thread", None)
        if starter is not None and starter.is_alive():
            self.status.set("上次加载正在退出，请稍后再试")
            return
        o = self.o
        if o.busy or o.engine.busy or o._ask_pending is not None or o._recording:
            self.status.set("请先结束当前任务或录音，再开始通话")
            return
        if o._hold_state["enabled"] or o.entry.get().strip() or o.workspace.paths:
            self.status.set("请先发送或清理草稿、附件，并关闭“等我说完”")
            return
        try:
            cfg = public(o.engine.preferences.path)
            self._id += 1
            call_id = self._id
            emit = lambda event: o.events.put({"type": "voice_call_event", "call_id": call_id, "event": event})
        except Exception as exc:
            # 不显示第三方异常全文，以免路径、模型信息或私有配置混入提示。
            self.status.set(str(exc) if isinstance(exc, ValueError) else "通话无法准备，请检查本地模型和运行环境")
            return
        self.active = self._starting = True
        self._start_cancel = cancel = threading.Event()
        self.button.configure(text="挂断")
        self.interrupt_button.configure(state="normal")
        self.status.set("正在连接云端语音，成功后才开启麦克风…" if cfg["backend"] == "cloud" else "正在后台加载本地模型，成功后才开启麦克风…")
        o.stop_speaking()
        def start():
            call = None
            try:
                if cfg["backend"] == "local":
                    from . import asr_sensevoice, voice
                    if not asr_sensevoice.ready() and not voice.whisper_ready():
                        emit({"type": "voice_call_start_failed", "message": "没有可用的本地语音识别模型"})
                        return
                if cancel.is_set():
                    return
                backend = None
                options = {}
                if cfg["backend"] == "cloud":
                    from .bailian_speech import BailianSpeechBackend
                    from .realtime_voice_settings import load
                    from .realtime_voice_capture import LocalCapture
                    backend = BailianSpeechBackend(load(o.engine.preferences.path))
                    options["capture_factory"] = lambda emit, **kwargs: LocalCapture(emit, recognizer=backend.recognize,
                        recognition_error="云端语音识别未完成，请检查网络、配置或用量。", **kwargs)
                elif cfg["local_model"] == "gpt-sovits":
                    from .gpt_sovits_backend import GPTSoVITSBackend
                    backend = GPTSoVITSBackend(ROOT, cfg["gpt_voice"])
                call = self.factory(ROOT, emit, silence_seconds=cfg["silence_seconds"],
                                    audio_mode=cfg["audio_mode"], backend=backend, **options)
                if cfg["backend"] == "cloud":
                    backend._call_cancelled = call._stopped.is_set
                emit({"type": "voice_call_created", "call": call})
                call.start(cancelled=cancel.is_set)
            except Exception as exc:
                if call is not None:
                    call.stop()
                from .bailian_speech import SpeechServiceError
                emit({"type": "voice_call_start_failed", "message": str(exc) if isinstance(exc, SpeechServiceError) else "通话未能开启，请检查语音服务、音色和运行环境"})
        self._start_thread = threading.Thread(target=start, daemon=True, name="voice-call-start")
        self._start_thread.start()

    def stop(self):
        cancelled = getattr(self, "_start_cancel", None)
        if cancelled is not None:
            cancelled.set()
        call, self.call = self.call, None
        self.active = self._starting = False
        self._id += 1  # 旧启动、识别、播放事件都不能进入下次通话。
        if self._pending:
            draft = self.o.entry.get()
            self.o.entry.insert("end", ("\n" if draft else "") + "\n".join(self._pending))
            self._pending.clear()
        self._pending_generation = None
        if self._owns_turn and self.o.engine.busy:
            self.o.engine.abort()
        self._owns_turn = False
        self._turn_generation = None
        self.button.configure(text="开始通话")
        self.interrupt_button.configure(state="disabled")
        self.status.set("通话已结束")
        if call is not None:
            self._stop_thread = threading.Thread(target=call.stop, daemon=True, name="voice-call-stop")
            self._stop_thread.start()

    def interrupt(self):
        if not self.active or self.call is None or self._starting:
            return
        # 与麦克风开口事件使用同一失效机制，不重发或回滚工具。
        self.call.interrupt()
        if self._owns_turn and self.o.engine.busy and self.o._ask_pending is None:
            self.o.engine.abort()
        self.status.set("已打断，请继续说；已执行的操作仍然保留")

    def handle(self, event):
        ev = event["event"]
        kind = ev.get("type")
        if event.get("call_id") != self._id or not self.active:
            if kind == "voice_call_created":
                threading.Thread(target=ev["call"].stop, daemon=True, name="voice-discard-start").start()
            return
        if kind == "voice_call_created":
            self.call = ev["call"]
            return
        if kind == "voice_call_start_failed":
            self.stop()
            self.status.set(ev.get("message") or "通话未能开启；请检查本地模型、音色和运行环境")
            return
        if self.call is None:
            return
        if kind == "voice_listening":
            self._starting = False
            self.status.set("麦克风已开启 · 正在听你说话")
        elif kind == "voice_call_listening":
            if self._owns_turn and self.o.engine.busy and self.o._ask_pending is None:
                self.o.engine.abort()
            self.status.set("正在听你说话…")
        elif kind == "voice_call_utterance":
            text = str(ev.get("text") or "").strip()
            if self.o._ask_pending is not None:
                if text:
                    self._turn_generation = ev["generation"]
                    self.o._answer_ask(text)
                return
            if text:
                self._pending.append(text)
            self._pending_generation = ev["generation"]
            self._try_submit()
        elif kind in ("voice_call_error", "voice_capture_error"):
            self.status.set(ev.get("message") or "本地语音暂不可用")
        elif kind in ("voice_call_start_failed", "voice_capture_stopped"):
            self.stop()
            self.status.set("通话已停止；请检查本地模型、麦克风和运行环境")
        elif kind == "voice_call_playback_done" and ev.get("ok", True):
            self.status.set("正在听你说话")
        elif kind == "voice_call_runtime" and ev.get("decoder_backend") == "CPU":
            self.status.set("麦克风已开启 · 音频解码使用 CPU，语言生成仍使用显卡")
        elif kind == "voice_call_runtime" and ev.get("speech_backend") == "bailian":
            self.status.set("云端语音已连接 · 回复继续使用 Coco 的人设、记忆和工具")

    def question_shown(self, question):
        if not self.active or self.call is None or not self._owns_turn:
            return
        prompt = str(question.get("question") or "请查看界面上的确认问题")
        for index, option in enumerate(question.get("options") or [], 1):
            if isinstance(option, dict):
                prompt += "\n%d，%s" % (index, option.get("label", ""))
        self.call.speak(self.call.session.snapshot()["generation"], prompt[:2000])
        self.status.set("等待你回答；也可以在界面选择")

    def question_answered(self):
        if self.active and self.call is not None and self._owns_turn:
            self.call.interrupt()
            self._turn_generation = self.call.session.snapshot()["generation"]

    def _try_submit(self):
        if (not self.active or self.call is None or not self._pending or self.o.busy
                or self.o.engine.busy or self.o._ask_pending is not None
                or not self.call.session.current(self._pending_generation)):
            return
        text = "\n".join(self._pending)
        if getattr(self.o, "_handle_pet_command", lambda _text: False)(text):
            self._pending.clear()
            self._owns_turn = False
            self.status.set("本地桌宠控制已接收；可以继续说话")
            return
        token = self._pending_generation
        if self.o._submit_turn(text, text, realtime_voice=True, image_paths=()):
            self._pending.clear()
            self._turn_generation, self._owns_turn = token, True
            self.status.set("正在回应；你可以直接开口打断")
        else:
            self.status.set("这句话还未提交，已暂存；请稍后重试或挂断前复制")

    def turn_finished(self, event):
        if not self.active or self.call is None:
            return False
        if self._owns_turn:
            token = self._turn_generation
            self._owns_turn = False
            if event.get("state", "completed") == "completed" and self.call.session.current(token):
                from .overlay import speech_text
                text = speech_text(self.o._reply_buf)
                if text:
                    self.call.speak(token, text)
                    self.status.set("正在说话；可以开口或点击“打断”")
        self._try_submit()
        return True  # 通话期间不让普通朗读重复播放。
