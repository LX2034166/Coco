"""Qwen 本地进程适配器；调用方消费 24kHz 单声道 PCM 音频块。"""
import base64
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time

from .realtime_voice_assets import qwen_status


class QwenVoiceBackend:
    def __init__(self, root, *, spawn=subprocess.Popen):
        self.root = Path(root)
        self._spawn = spawn
        self._process = None
        self._events = None
        self._reader = None
        self._lock = threading.Lock()
        self.runtime_info = {}
        self.last_timing = {}

    def check_available(self):
        audio = self.root / "audio"
        state = qwen_status(audio, audio / "qwen-runtime-src")
        python = audio / "modelscope-env" / "Scripts" / "python.exe"
        if not state["ready"] or not python.is_file():
            raise RuntimeError("Qwen 本地模型或运行库尚未准备完成")
        return python

    def _start(self):
        audio = self.root / "audio"
        python = self.check_available()
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "COMSPEC", "PATHEXT") if k in os.environ}
        env["PYTHONNOUSERSITE"] = "1"
        self._events = queue.Queue(maxsize=24)
        self._process = self._spawn(self._command(python),
            cwd=str(audio), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), env=env)
        process, events = self._process, self._events
        def read():
            try:
                for _ in range(100000):
                    line = process.stdout.readline(2_000_001)
                    if not line:
                        break
                    try:
                        item = json.loads(line)
                        if not isinstance(item, dict) or item.get("type") not in ("ready", "audio", "done", "error"):
                            raise ValueError()
                    except (ValueError, UnicodeError):
                        item = {"type": "error"}
                    for _ in range(50):
                        if process.poll() is not None:
                            return
                        try:
                            events.put(item, timeout=.1)
                            break
                        except queue.Full:
                            continue
                    else:
                        return
            finally:
                try:
                    events.put_nowait({"type": "closed"})
                except queue.Full:
                    pass
        self._reader = threading.Thread(target=read, daemon=True, name="qwen-audio-reader")
        self._reader.start()

    def _command(self, python):
        return [str(python), "-u", str(self.root / "butler" / "qwen_voice_worker.py")]

    def _next(self, deadline, cancelled):
        while time.monotonic() < deadline:
            if cancelled():
                raise InterruptedError("语音已停止")
            try:
                return self._events.get(timeout=.1)
            except queue.Empty:
                if self._process is None or self._process.poll() is not None:
                    raise RuntimeError("Qwen 语音进程已退出")
        raise TimeoutError("Qwen 语音生成超时")

    def chunks(self, text, *, cancelled=lambda: False):
        if not isinstance(text, str) or not text.strip() or len(text) > 20000:
            raise ValueError("语音文字须为 1～20000 字")
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("本地语音正在生成")
        try:
            self._ensure_ready(cancelled)
            from .voice import split_for_speech
            for part in split_for_speech(text, max_chars=80):
                if cancelled():
                    raise InterruptedError("语音已停止")
                self._process.stdin.write((json.dumps({"text": part}, ensure_ascii=True) + "\n").encode("ascii"))
                self._process.stdin.flush()
                deadline = time.monotonic() + 180
                for _ in range(10000):
                    item = self._next(deadline, cancelled)
                    if item["type"] == "done":
                        self.last_timing = item.get("timing") or {}
                        break
                    if item["type"] != "audio":
                        raise RuntimeError("Qwen 语音合成未完成")
                    try:
                        pcm = base64.b64decode(item.get("data", ""), validate=True)
                    except (ValueError, TypeError):
                        raise RuntimeError("Qwen 返回了无效音频") from None
                    if not pcm or len(pcm) % 2 or len(pcm) > 1_000_000:
                        raise RuntimeError("Qwen 返回了无效音频")
                    yield pcm
                else:
                    raise RuntimeError("Qwen 音频分片超过限制")
        except BaseException:
            self.close()
            raise
        finally:
            self._lock.release()

    def _ensure_ready(self, cancelled):
        if self._process is None or self._process.poll() is not None:
            self.close()
            self._start()
            ready = self._next(time.monotonic() + 120, cancelled)
            if ready.get("type") != "ready":
                raise RuntimeError("Qwen 语音模型启动失败")
            self.runtime_info = {"decoder_backend": ready.get("decoder_backend", "")}

    def prepare(self, *, cancelled=lambda: False):
        """后台预热成功后再打开麦克风，避免模型启动失败仍收音。"""
        with self._lock:
            try:
                self._ensure_ready(cancelled)
            except BaseException:
                self.close()
                raise

    def close(self):
        process, self._process = self._process, None
        if process is None:
            return
        try:
            if process.stdin:
                process.stdin.close()
            process.wait(timeout=1)
        except (OSError, subprocess.TimeoutExpired):
            if process.poll() is None:
                process.terminate()  # 仅结束本适配器自己创建的进程。
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
