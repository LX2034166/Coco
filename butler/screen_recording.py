"""本地全屏录制：Pillow 捕获所有显示器，PyAV 编码 MP4。"""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
import math
import threading
import time
import uuid

from .paths import DATA_DIR


class ScreenRecorder:
    """单个录制会话；采集、编码和封装全部在后台线程完成。"""

    def __init__(self, events, output_dir=None, fps=12, max_seconds=7200, grab=None):
        self.events = events
        self.output_dir = Path(output_dir) if output_dir else DATA_DIR / "recordings"
        self.fps = max(1, min(30, int(fps)))
        self.max_seconds = max(0.1, min(7200, float(max_seconds)))
        self._grab = grab
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._state = "idle"
        self._started_at = 0.0
        self.path = None

    @property
    def state(self):
        with self._lock:
            return self._state

    @property
    def active(self):
        return self.state != "idle"

    @property
    def elapsed(self):
        with self._lock:
            return max(0.0, time.monotonic() - self._started_at) if self._started_at else 0.0

    def start(self):
        with self._lock:
            if self._state != "idle":
                raise RuntimeError("已有录屏正在进行或保存中")
            name = "screen-%s-%s.mp4" % (time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:8])
            self.path = self.output_dir / name
            self._state = "starting"
            self._started_at = 0.0
            self._stop.clear()
            self._thread = threading.Thread(target=self._record, args=(self.path,),
                                            daemon=True, name="screen-recording")
            try:
                self._thread.start()
            except RuntimeError:
                self._state = "idle"
                self._thread = None
                raise
            return self.path

    def request_stop(self):
        with self._lock:
            if self._state == "idle":
                return False
            self._state = "stopping"
            self._stop.set()
            return True

    def close(self, timeout=5):
        self.request_stop()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=max(0.0, timeout))
        return not self.active

    def _record(self, target):
        container = None
        stream = None
        frames = 0
        error = None
        final_error = None
        reason = "stopped"
        partial = target.with_suffix(".partial.mp4")
        started_at = time.monotonic()
        try:
            import av
            from PIL import ImageGrab

            grab = self._grab or (lambda: ImageGrab.grab(all_screens=True))
            self.output_dir.mkdir(parents=True, exist_ok=True)
            image = grab()
            width, height = image.size
            width += width % 2
            height += height % 2
            container = av.open(str(partial), "w", format="mp4")
            stream = container.add_stream("libx264", rate=self.fps)
            stream.width, stream.height = width, height
            stream.pix_fmt = "yuv420p"
            stream.options = {"preset": "ultrafast", "crf": "23"}
            started_at = time.monotonic()
            with self._lock:
                self._started_at = started_at
                if not self._stop.is_set():
                    self._state = "recording"
            last_pts = -1
            # 既有最长两小时的时间上限，也有最大采集次数，设备异常不无限重试。
            for index in range(math.ceil(self.max_seconds * self.fps) + 1):
                if index:
                    if self._stop.is_set():
                        break
                    if time.monotonic() - started_at >= self.max_seconds:
                        reason = "limit"
                        break
                    image = grab()
                frame = av.VideoFrame.from_image(image.convert("RGB"))
                frame = frame.reformat(width=width, height=height, format="yuv420p")
                frame.pts = max(last_pts + 1, round((time.monotonic() - started_at) * self.fps))
                frame.time_base = Fraction(1, self.fps)
                last_pts = frame.pts
                for packet in stream.encode(frame):
                    container.mux(packet)
                frames += 1
                if frames == 1:
                    self.events.put({"type": "recording", "state": "started", "path": str(target),
                                     "width": width, "height": height})
                next_at = started_at + (last_pts + 1) / self.fps
                if self._stop.wait(max(0.0, next_at - time.monotonic())):
                    break
            else:
                reason = "limit"
        except Exception as exc:  # noqa: BLE001
            error = type(exc).__name__
        finally:
            if container is not None:
                try:
                    if stream is not None:
                        for packet in stream.encode():
                            container.mux(packet)
                except Exception as exc:  # noqa: BLE001
                    final_error = type(exc).__name__
                try:
                    container.close()
                except Exception as exc:  # noqa: BLE001
                    final_error = type(exc).__name__
            saved = frames > 0 and final_error is None and partial.is_file()
            if saved:
                try:
                    partial.rename(target)
                except OSError as exc:
                    saved = False
                    final_error = type(exc).__name__
            with self._lock:
                self._state = "idle"
                self._started_at = 0.0
            self.events.put({"type": "recording", "state": "error" if error or final_error else "saved",
                             "path": str(target if saved else partial), "saved": saved,
                             "partial": not saved and partial.is_file(),
                             "seconds": round(time.monotonic() - started_at, 1),
                             "reason": reason, "error": final_error or error or ""})
