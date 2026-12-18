"""本地体验诊断：只记录白名单阶段、耗时及计数，不接受对话或配置正文。"""
from __future__ import annotations

import json
import threading
import time
import uuid

from .logsetup import get_logger

log = get_logger("experience")
UI_STAGES = frozenset({"ui_status_applied", "ui_text_inserted"})
STAGES = UI_STAGES | frozenset({
    "accepted", "worker_started", "context_ready", "model_request_first",
    "model_first_content", "model_complete_first", "draft_ready",
    "review_started", "review_finished", "assistant_enqueued", "finished",
    "preparation_failed", "abort_requested",
})
BOOL_FIELDS = frozenset({"learning_enabled", "learning_prompt_in_request", "review_changed"})
COUNT_FIELDS = frozenset({"capture_returned_count", "selected_count", "captured_selected_count",
                          "temporary_count", "review_calls", "tool_calls", "tool_failures"})
ENUM_FIELDS = {
    "state": frozenset({"completed", "partial", "failed", "cancelled"}),
    "review_state": frozenset({"local", "passed", "revised", "failed", "cancelled"}),
    "learning_context": frozenset({"global", "chat", "work", "story"}),
}


class ExperienceTrace:
    """每阶段仅记首次；UI 出队可晚于 worker 收尾。内存有界，不持久化正文。"""
    def __init__(self, *, enabled=True, started=None, clock=time.monotonic, sink=None):
        self.enabled = enabled is True
        self.id = uuid.uuid4().hex  # 随机诊断标记，不使用会话、任务或用户标识。
        self._clock = clock
        self._started = clock() if started is None else started
        self._sink = sink if sink is not None else self._log
        self._stages = {}
        self._lock = threading.Lock()

    @staticmethod
    def _log(row):
        log.info("experience_trace %s", json.dumps(row, ensure_ascii=True, separators=(",", ":")))

    def mark(self, stage, **metrics):
        # 诊断失效不得中止对话；异常原文也不进入日志。
        try:
            if not self.enabled or stage not in STAGES:
                return
            clean = {}
            for key, value in metrics.items():
                if key in BOOL_FIELDS and type(value) is bool:
                    clean[key] = value
                elif key in COUNT_FIELDS and type(value) is int and 0 <= value <= 1000000:
                    clean[key] = value
                elif key in ENUM_FIELDS and type(value) is str and value in ENUM_FIELDS[key]:
                    clean[key] = value
            with self._lock:
                if stage in self._stages or ("finished" in self._stages and stage not in UI_STAGES):
                    return
                elapsed = max(0, round((self._clock() - self._started) * 1000))
                row = {"trace": self.id, "stage": stage, "elapsed_ms": elapsed, **clean}
                self._stages[stage] = row
            self._sink(dict(row))
        except Exception:
            pass

    def snapshot(self):
        with self._lock:
            return {"trace": self.id, "enabled": self.enabled,
                    "stages": [dict(row) for row in self._stages.values()]}


def trace_for(cfg):
    if cfg.get("_subagent_readonly") or cfg.get("_purpose"):
        return None
    trace = cfg.get("_experience_trace")
    return trace if isinstance(trace, ExperienceTrace) else None


def mark(trace, stage, **metrics):
    """无诊断 / 旧测试夹具也可调用；不改动业务返回值或异常。"""
    if isinstance(trace, ExperienceTrace):
        trace.mark(stage, **metrics)
