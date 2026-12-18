"""检测界面心跳停顿；只记录代码位置，不读取局部变量或聊天正文。"""
import sys
import threading
import time

from .logsetup import get_logger

log = get_logger("ui_health")


class UIWatchdog:
    def __init__(self, thread_id, *, threshold=2.0, interval=30.0):
        self.thread_id = thread_id
        self.threshold = threshold
        self.interval = interval
        self.last_beat = time.monotonic()
        self.last_report = 0.0
        self.stopped = threading.Event()

    def beat(self):
        self.last_beat = time.monotonic()

    def sample(self, now=None):
        now = time.monotonic() if now is None else now
        elapsed = now - self.last_beat
        if elapsed < self.threshold or now - self.last_report < self.interval:
            return
        self.last_report = now
        frame = sys._current_frames().get(self.thread_id)
        locations = []
        try:
            for _ in range(24):
                if frame is None:
                    break
                locations.append("%s:%s (%s)" % (frame.f_code.co_filename, frame.f_lineno, frame.f_code.co_name))
                frame = frame.f_back
        finally:
            del frame
        log.warning("界面心跳停顿 %.1f 秒；主线程位置：\n%s", elapsed, "\n".join(locations))

    def start(self):
        def worker():
            # 最多监测 30 天；退出时立即唤醒，不持有 Tk 对象。
            for _ in range(30 * 86400 * 2):
                if self.stopped.wait(.5):
                    return
                self.sample()
        threading.Thread(target=worker, daemon=True, name="ui-watchdog").start()

    def close(self):
        self.stopped.set()
