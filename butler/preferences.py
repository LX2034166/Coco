"""模型连接、预算与本地用量账本；凭据只写 settings.json。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import ipaddress
import os
import tempfile
import json
import math
from pathlib import Path
import sqlite3
import threading
from urllib.parse import urlsplit
import uuid

from .paths import ROOT, DATA_DIR

SETTINGS_LOCK = threading.RLock()


def read_settings(path=None):
    target = Path(path) if path else ROOT / "settings.json"
    with SETTINGS_LOCK:
        if not target.exists():
            return {}
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("settings.json 必须是 JSON 对象，未覆盖原文件")
        return data


def update_settings(patch, path=None):
    target = Path(path) if path else ROOT / "settings.json"
    with SETTINGS_LOCK:
        data = read_settings(target)
        data.update(patch)
        encoded = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
        target.parent.mkdir(parents=True, exist_ok=True)
        # 在同一卷原子替换。中断时原配置仍有效，凭据文件名始终为 settings.json。
        with tempfile.TemporaryDirectory(prefix=".coco-save-", dir=target.parent) as folder:
            pending = Path(folder) / "settings.json"
            with pending.open("x", encoding="utf-8") as output:
                output.write(encoded)
                output.flush()
                os.fsync(output.fileno())
            os.replace(pending, target)


def nonnegative(value, label):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(label + "必须是非负有限数值")
    return number


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_endpoint(value):
    url = value.strip().rstrip("/")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise ValueError("请检查接口域名和端口") from None
    if (not host or port == 0 or parts.netloc.endswith(":") or "@" in parts.netloc
            or any(c in url for c in "?#\\") or any(ord(c) < 33 or c.isspace() for c in url)):
        raise ValueError("请填写不含凭据、空格、查询参数或片段的接口地址")
    if parts.scheme != "https" and not (parts.scheme == "http" and is_loopback(host)):
        raise ValueError("远程接口须使用 HTTPS，只有本机回环地址可以用 HTTP")
    if parts.path.lower().endswith(("/chat/completions", "/messages")):
        raise ValueError("请填写基础地址，去掉末尾的 /chat/completions 或 /messages")
    return url


def check_key(url, key):
    if not key and not is_loopback(urlsplit(url).hostname):
        raise ValueError("请填写该服务的 API Key")
    if key and (not key.isascii() or not key.isprintable() or any(c.isspace() for c in key)):
        raise ValueError("请检查 API Key 是否含有空白或非法字符")
    return key


class ModelPreferences:
    def __init__(self, path=None):
        self.path = Path(path) if path else ROOT / "settings.json"

    def profiles(self):
        # 调用方的 UI 不能把此返回值整体显示或记录。
        return read_settings(self.path).get("model_profiles", {})

    def public_profiles(self):
        return {key: {k: v for k, v in value.items() if k != "api_key"}
                for key, value in self.profiles().items()}

    def active(self):
        return read_settings(self.path).get("active_model_profile", "")

    def initialize(self, cfg):
        with SETTINGS_LOCK:
            data = read_settings(self.path)
            if not data.get("phase1_initialized"):
                update_settings({"phase1_initialized": True,
                                 "monthly_budget_cny": data.get("monthly_budget_cny", 100)}, self.path)
    def initialize_phase2(self):
        with SETTINGS_LOCK:
            data = read_settings(self.path)
            if not data.get("phase2_initialized"):
                from .proactive import validate_preferences
                update_settings({"phase2_initialized": True,
                                 "proactive": validate_preferences(data.get("proactive", {})),
                                 "computer_enabled": data.get("computer_enabled", False),
                                 "computer_permission": data.get("computer_permission", "task")}, self.path)

    def save(self, profile, key="", api_key=None, *, activate=False):
        clean = {k: profile[k] for k in (
            "name", "model", "base_url", "protocol", "input_rate", "output_rate",
            "cache_rate", "currency", "exchange_rate", "vision", "context_char_budget") if k in profile}
        clean["name"] = str(clean.get("name", "")).strip()
        clean["model"] = str(clean.get("model", "")).strip()
        if not clean["name"] or not clean["model"]:
            raise ValueError("请填写连接名称和模型名称")
        clean["base_url"] = validate_endpoint(clean.get("base_url", ""))
        if clean.get("protocol") not in ("openai", "anthropic"):
            raise ValueError("请选择兼容 Chat 协议或 Anthropic Messages 协议")
        for field in ("input_rate", "output_rate", "cache_rate"):
            value = clean.get(field)
            clean[field] = None if value in (None, "") else nonnegative(value, "单价")
        clean["currency"] = clean.get("currency", "CNY")
        if clean["currency"] not in ("CNY", "USD"):
            raise ValueError("计价币种仅支持 CNY 或 USD")
        clean["exchange_rate"] = nonnegative(clean.get("exchange_rate", 7.2), "美元折算汇率")
        if clean["exchange_rate"] == 0:
            raise ValueError("汇率必须大于零")
        clean["context_char_budget"] = int(clean.get("context_char_budget", 100000))
        if not 4000 <= clean["context_char_budget"] <= 4000000:
            raise ValueError("上下文字符预算应在 4,000 到 4,000,000 之间")
        clean["vision"] = bool(clean.get("vision", False))
        with SETTINGS_LOCK:
            profiles = self.profiles()
            key = key or uuid.uuid4().hex
            previous = profiles.get(key, {})
            if api_key is None:
                if previous.get("api_key") and previous["base_url"] != clean["base_url"]:
                    raise ValueError("更换接口地址时需要重新填写 API Key")
                api_key = previous.get("api_key", "")
            clean["api_key"] = check_key(clean["base_url"], api_key.strip())
            profiles[key] = clean
            patch = {"model_profiles": profiles}
            if activate:
                patch["active_model_profile"] = key
            update_settings(patch, self.path)
        return key

    def activate(self, key):
        if key and key not in self.profiles():
            raise ValueError("模型连接不存在")
        update_settings({"active_model_profile": key}, self.path)

    def apply(self, cfg):
        key = self.active()
        profile = self.profiles().get(key)
        if not profile:
            return cfg
        return dict(cfg, **{k: profile[k] for k in ("model", "base_url", "api_key", "protocol", "context_char_budget")}, vision=profile.get("vision", False),
                    _profile_id=key, _profile_name=profile["name"], _pricing={
                        k: profile.get(k) for k in ("input_rate", "output_rate", "cache_rate", "currency", "exchange_rate")})

    def budget(self):
        return nonnegative(read_settings(self.path).get("monthly_budget_cny", 100), "月预算")

    def set_budget(self, value):
        update_settings({"monthly_budget_cny": nonnegative(value, "月预算")}, self.path)


class UsageLedger:
    def __init__(self, path=None):
        self.path = Path(path) if path else DATA_DIR / "phase1.sqlite3"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS usage_requests (
                    id INTEGER PRIMARY KEY, at TEXT NOT NULL, session_id TEXT, profile TEXT,
                    model TEXT, purpose TEXT, input_tokens INTEGER, output_tokens INTEGER,
                    cached_tokens INTEGER, estimated INTEGER, cost_cny REAL, state TEXT);
                CREATE TABLE IF NOT EXISTS budget_alerts (
                    month TEXT, threshold INTEGER, PRIMARY KEY(month, threshold));
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def record(self, cfg, result, messages, session_id="", purpose="对话", state="completed"):
        usage = result.get("usage") or {}
        estimated = not any(k in usage for k in ("prompt_tokens", "input_tokens"))
        tin = int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0)
        tout = int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0)
        if estimated:
            tin = max(1, (len(json.dumps(messages, ensure_ascii=False)) + 3) // 4)
            tout = (len(result.get("text") or "") + len(result.get("reasoning") or "") + 3) // 4
        cached = int(usage.get("prompt_cache_hit_tokens", (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)) or 0)
        cached = min(tin, max(0, cached))
        pricing = cfg.get("_pricing") or {}
        cost = None
        if pricing.get("input_rate") is not None and pricing.get("output_rate") is not None:
            rate = pricing.get("cache_rate")
            rate = pricing["input_rate"] if rate is None else rate
            cost = ((tin - cached) * pricing["input_rate"] + cached * rate + tout * pricing["output_rate"]) / 1000000
            if pricing.get("currency") == "USD":
                cost *= pricing.get("exchange_rate", 7.2)
        with self.connect() as db:
            db.execute("INSERT INTO usage_requests VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?)", (
                datetime.now().astimezone().isoformat(), session_id,
                cfg.get("_profile_name", "原有配置"), cfg.get("model", ""), purpose,
                tin, tout, cached, int(estimated), cost, state))
        return self.month()

    def month(self):
        month = datetime.now().astimezone().strftime("%Y-%m")
        with self.connect() as db:
            rows = [dict(row) for row in db.execute("SELECT profile,model,COUNT(*) requests,SUM(input_tokens) input_tokens,"
                "SUM(output_tokens) output_tokens,SUM(cached_tokens) cached_tokens,SUM(estimated) estimated,"
                "SUM(cost_cny IS NULL) unpriced,COALESCE(SUM(cost_cny),0) cost_cny "
                "FROM usage_requests WHERE at LIKE ? GROUP BY profile,model", (month + "%",))]
        return {"month": month, "rows": rows, "cost_cny": sum(r["cost_cny"] for r in rows),
                "unpriced": sum(r["unpriced"] for r in rows), "estimated": sum(r["estimated"] for r in rows)}

    def alerts(self, budget):
        summary = self.month()
        if not budget:
            return []
        result = []
        with self.connect() as db:
            for threshold in (80, 100):
                if summary["cost_cny"] >= budget * threshold / 100:
                    cursor = db.execute("INSERT OR IGNORE INTO budget_alerts VALUES(?,?)", (summary["month"], threshold))
                    if cursor.rowcount:
                        result.append("本月已计价用量达到预算的 %d%%：约 ¥%.2f / ¥%.2f。此为本地统计，不是账户余额。"
                                      % (threshold, summary["cost_cny"], budget))
        return result
