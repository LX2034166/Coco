"""分工设置和运行元数据；不保存任务提示、记忆正文或模型结论。"""
import json
import re
import sqlite3
import time
from datetime import datetime

from .paths import install_agent_core
from .preferences import SETTINGS_LOCK, UsageLedger, read_settings, update_settings
from .performance import options as speed_options, DEFAULTS as SPEED_DEFAULTS
from .temporal_memory import SHANGHAI

install_agent_core()
from agent_policy import MODES, ROUTES, REASONS, options, apply_settings  # noqa: E402

STATES = {"queued": "等待名额", "waiting": "等待前置", "running": "执行中",
          "completed": "完成", "partial": "部分完成", "failed": "失败", "cancelled": "已停止"}
CODES = {
    "": "", "budget_tasks": "任务数达上限", "budget_requests": "请求数达上限",
    "budget_tokens": "Token预算不足", "budget_timeout": "共享时限已到", "cancelled": "已停止",
    "dependency_failed": "前置任务未完成", "worker_error": "子任务异常", "worker_start": "线程未启动",
    "timeout": "单项超时", "tool_error": "工具未完成", "model_error": "模型未完成",
    "empty_response": "空回复", "incomplete_response": "输出不完整", "step_limit": "轮数达上限",
    "tool_limit": "工具数达上限", "permission_denied": "授权不足", "depth_limit": "不能嵌套",
    "root_finished": "主任务已结束",
}


def load_options(path):
    data = read_settings(path)
    return options(data.get("agent_dispatch")), speed_options(data)


def save_options(path, dispatch, speed):
    clean = options(dispatch, strict=True)
    if set(speed) != set(SPEED_DEFAULTS) or any(type(v) is not bool for v in speed.values()):
        raise ValueError("回复加速开关无效")
    with SETTINGS_LOCK:
        data = read_settings(path)
        old = data.get("response_optimization")
        old = old if isinstance(old, dict) else {}
        update_settings({"agent_dispatch": clean, "response_optimization": dict(old, **speed)}, path)
    return clean, dict(speed)


def _integer(value, maximum=10**12):
    return min(maximum, max(0, value)) if type(value) is int else 0


class DispatchTrace:
    def __init__(self, turn_id, session_id):
        self.turn_id, self.session_id = turn_id, session_id
        self.at = time.time()
        self.route = dict(mode="auto", route="pending", reason="pending", delegate=False)
        self.batches, self.budget, self.limits = {}, {}, {}
        self.omitted = 0

    def receive(self, event):
        if event.get("turn_id") != self.turn_id or event.get("session_id") != self.session_id:
            return False
        if event.get("type") == "agent_route":
            for key, valid in (("mode", MODES), ("route", ROUTES), ("reason", REASONS)):
                if event.get(key) in valid:
                    self.route[key] = event[key]
            self.route["delegate"] = event.get("delegate") is True
        elif event.get("type") == "agent_progress":
            key = event.get("batch_id", "")
            if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}", key):
                return False
            rows = []
            for row in (event.get("tasks") or [])[:6]:
                if not isinstance(row, dict) or row.get("status") not in STATES:
                    continue
                rows.append(dict(number=_integer(row.get("number"), 6), status=row["status"],
                    elapsed_ms=_integer(row.get("elapsed_ms")), steps=_integer(row.get("steps"), 20),
                    depends_on=[d for d in row.get("depends_on", [])[:6] if type(d) is int and 1 <= d <= 6],
                    error_code=row.get("error_code") if row.get("error_code") in CODES else "worker_error"))
            if key not in self.batches and len(self.batches) >= 12:
                del self.batches[next(iter(self.batches))]
                self.omitted += 1
            self.batches[key] = rows
            raw = event.get("budget") or {}
            self.budget = {k: _integer(raw.get(k)) for k in ("tasks", "requests", "tokens", "reserved_tokens")}
            self.budget["estimated"] = raw.get("estimated") is True
            self.limits = {k: _integer((event.get("limits") or {}).get(k)) for k in ("tasks", "requests", "tokens", "workers", "timeout_sec")}
        else:
            return False
        return True

    def finish(self, state, elapsed_ms, first_content_ms):
        for rows in self.batches.values():
            for row in rows:
                if row["status"] in ("queued", "waiting", "running"):
                    row.update(status="cancelled" if state == "cancelled" else "failed", error_code="root_finished")
        return dict(turn_id=self.turn_id, session_id=self.session_id, at=self.at,
                    state=state if state in STATES else "failed", elapsed_ms=_integer(elapsed_ms),
                    first_content_ms=first_content_ms if type(first_content_ms) is int else None,
                    route=dict(self.route), budget=dict(self.budget), limits=dict(self.limits),
                    batches=list(self.batches.values()), omitted_batches=self.omitted)


class DispatchStore(UsageLedger):
    def __init__(self, path):
        super().__init__(path)
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS agent_dispatch_runs ("
                       "turn_id TEXT PRIMARY KEY,at REAL NOT NULL,session_id TEXT NOT NULL,metadata TEXT NOT NULL)")

    def record_run(self, record):
        # 可选元数据不能因数据库写锁让普通聊天收尾等待十秒。
        db = sqlite3.connect(self.path, timeout=.2)
        try:
            with db:
                db.execute("INSERT OR REPLACE INTO agent_dispatch_runs VALUES(?,?,?,?)",
                           (record["turn_id"], record["at"], record["session_id"], json.dumps(record, ensure_ascii=False)))
        finally:
            db.close()

    def recent(self, limit=20):
        with self.connect() as db:
            return [json.loads(r[0]) for r in db.execute(
                "SELECT metadata FROM agent_dispatch_runs ORDER BY at DESC LIMIT ?", (min(100, max(1, int(limit))),))]

    def cost_summary(self):
        month = datetime.now(SHANGHAI).strftime("%Y-%m")
        with self.connect() as db:
            return dict(db.execute("SELECT count(*) AS requests,COALESCE(sum(cost_cny),0) AS cost_cny,"
                "COALESCE(sum(cost_cny IS NULL),0) AS unpriced,COALESCE(sum(estimated),0) AS estimated "
                "FROM usage_requests WHERE purpose='子任务' AND at LIKE ?", (month + "%",)).fetchone())
