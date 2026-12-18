"""界面发起的短后台任务：单次执行、只保留最新待办，结果回到事件队列。"""
import threading

from .logsetup import get_logger

log = get_logger("ui_jobs")


class LatestJob:
    def __init__(self, events, name):
        self.events = events
        self.name = name
        self.busy = False
        self.closed = False
        self.pending = None
        self.generation = 0

    def submit(self, work, done=None):
        """仅由界面线程调用；同一任务最多一个执行中、一个等待中。"""
        if self.closed:
            return False
        self.generation += 1
        item = (self.generation, work, done)
        if self.busy:
            self.pending = item
        else:
            self._start(item)
        return True

    def _start(self, item):
        self.busy = True

        def worker():
            generation, work, done = item
            result, error = None, None
            try:
                result = work()
            except Exception as exc:
                error = exc
                log.exception("界面后台任务失败：%s", self.name)
            self.events.put({"type": "ui_job_done", "job": self,
                             "generation": generation, "done": done,
                             "result": result, "error": error})

        try:
            threading.Thread(target=worker, daemon=True, name=self.name).start()
        except Exception as exc:
            self.events.put({"type": "ui_job_done", "job": self,
                             "generation": item[0], "done": item[2],
                             "result": None, "error": exc})

    def complete(self, event):
        """由界面消费完成事件；过期结果不覆盖最新状态。"""
        self.busy = False
        try:
            if not self.closed and event["generation"] == self.generation and event["done"]:
                event["done"](event["result"], event["error"])
        finally:
            if not self.busy:
                pending, self.pending = self.pending, None
                if pending is not None and not self.closed:
                    self._start(pending)

    def close(self):
        self.closed = True
        self.pending = None
