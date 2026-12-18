"""OpenAI 兼容的流式客户端。

只用标准库，支持：
- POST {base_url}/chat/completions，stream=true
- 增量 content / reasoning_content / tool_calls
- GET {base_url}/models（用于「测试连接」）
适配 DeepSeek 官方 API、Ollama 的 /v1 兼容层，以及任何 OpenAI 兼容网关。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request


class LLMError(RuntimeError):
    pass


def _post_stream(url: str, payload: dict, headers: dict, timeout: float):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:800]
        except Exception:  # noqa: BLE001
            pass
        raise LLMError("HTTP %s %s %s" % (exc.code, exc.reason, detail)) from exc
    except urllib.error.URLError as exc:
        raise LLMError("无法连接 %s：%s" % (url, exc.reason)) from exc


def _post_json(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:800]
        except Exception:  # noqa: BLE001
            pass
        raise LLMError("HTTP %s %s %s" % (exc.code, exc.reason, detail)) from exc
    except urllib.error.URLError as exc:
        raise LLMError("无法连接 %s：%s" % (url, exc.reason)) from exc


def _headers(api_key: str) -> dict:
    head = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "User-Agent": "MyAgent/1.0",
    }
    if api_key:
        head["Authorization"] = "Bearer " + api_key
    return head


def to_wire_messages(messages: list) -> list:
    """把内部消息结构转成 OpenAI 线上格式。

    注意：这里刻意**不带** reasoning / 思考内容——思考只留在本机会话文件里给「思考过程」
    面板看，绝不作为上下文回传给模型（既省 token，也避免模型被自己的旧思考带偏）。
    """
    wire = []
    for m in messages:
        role = m.get("role")
        if role == "tool":
            wire.append(
                {
                    "role": "tool",
                    "tool_call_id": m.get("tool_call_id") or "",
                    "content": m.get("text") or "",
                }
            )
            continue
        item = {"role": role, "content": m.get("text") or ""}
        if role == "assistant" and m.get("tool_calls"):
            item["tool_calls"] = [
                {
                    "id": c.get("id") or "",
                    "type": "function",
                    "function": {
                        "name": c.get("name") or "",
                        "arguments": c.get("args_json")
                        if isinstance(c.get("args_json"), str)
                        else json.dumps(c.get("args") or {}, ensure_ascii=False),
                    },
                }
                for c in m["tool_calls"]
            ]
        wire.append(item)
    return wire


def stream_chat(cfg: dict, messages: list, tools: list, on_event) -> dict:
    budget = cfg.get("_subagent_budget") if cfg.get("_subagent_readonly") else None
    if budget is not None:
        return budget.perform(_stream_chat, cfg, messages, tools, on_event)
    return _stream_chat(cfg, messages, tools, on_event)


def _stream_chat(cfg: dict, messages: list, tools: list, on_event) -> dict:
    """流式请求一次模型。

    on_event(kind, payload) 会被调用：
      ("reasoning", 文本增量) / ("content", 文本增量) / ("status", 说明文本)
    返回 {"text", "reasoning", "tool_calls":[{"id","name","args_json"}], "finish_reason", "usage"}
    """
    base = (cfg.get("base_url") or "").rstrip("/")
    if not base:
        raise LLMError("未配置 base_url")
    payload = {
        "model": cfg.get("model"),
        "messages": to_wire_messages(messages),
        "stream": True,
        "temperature": cfg.get("temperature", 0.3),
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    text_parts: list = []
    reasoning_parts: list = []
    calls: dict = {}
    finish_reason = None
    usage = None

    resp = _post_stream(base + "/chat/completions", payload, _headers(cfg.get("api_key") or ""),
                        float(cfg.get("request_timeout_sec", 300)))
    with resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line or not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except ValueError:
                continue
            if isinstance(chunk, dict) and chunk.get("error"):
                raise LLMError(str(chunk["error"]))
            if chunk.get("usage"):
                usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                if choice.get("finish_reason"):
                    finish_reason = choice["finish_reason"]
                delta = choice.get("delta") or {}
                piece = delta.get("reasoning_content") or delta.get("reasoning")
                if piece:
                    reasoning_parts.append(piece)
                    on_event("reasoning", piece)
                piece = delta.get("content")
                if piece:
                    text_parts.append(piece)
                    on_event("content", piece)
                for tc in delta.get("tool_calls") or []:
                    idx = tc.get("index", 0)
                    slot = calls.setdefault(idx, {"id": "", "name": "", "args_json": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] = fn["name"]
                    if fn.get("arguments"):
                        slot["args_json"] += fn["arguments"]

    tool_calls = [calls[k] for k in sorted(calls)]
    return {
        "text": "".join(text_parts),
        "reasoning": "".join(reasoning_parts),
        "tool_calls": tool_calls,
        "finish_reason": finish_reason,
        "usage": usage,
    }


def list_models(cfg: dict, timeout: float = 15.0) -> list:
    base = (cfg.get("base_url") or "").rstrip("/")
    if not base:
        raise LLMError("未配置 base_url")
    req = urllib.request.Request(base + "/models", headers=_headers(cfg.get("api_key") or ""),
                                 method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:400]
        except Exception:  # noqa: BLE001
            pass
        raise LLMError("HTTP %s %s %s" % (exc.code, exc.reason, detail)) from exc
    except urllib.error.URLError as exc:
        raise LLMError("无法连接 %s：%s" % (base, exc.reason)) from exc
    items = data.get("data") if isinstance(data, dict) else None
    if isinstance(items, list):
        out = []
        for it in items:
            if isinstance(it, dict) and it.get("id"):
                out.append(it["id"])
            elif isinstance(it, str):
                out.append(it)
        return out
    if isinstance(data, dict) and isinstance(data.get("models"), list):
        return [m.get("name") or m.get("model") for m in data["models"] if isinstance(m, dict)]
    return []
