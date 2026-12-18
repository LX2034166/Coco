"""回复加速策略：本地分档、稳定前缀和可回退的开关，不增加模型请求。"""
from __future__ import annotations

import re
from urllib.parse import urlsplit


LIVE_CONTEXT_START = "\n<!-- coco-live-context-start -->\n"
DEFAULTS = dict(enabled=True, adaptive_thinking=True, stable_prefix=True,
                parallel_reads=True, idle_context=True, compact_memory=True, adaptive_review=True)


def options(cfg):
    values = cfg.get("response_optimization") or {}
    if not isinstance(values, dict):
        values = {}
    return {key: values.get(key, default) if type(values.get(key, default)) is bool else default
            for key, default in DEFAULTS.items()}


def enabled(cfg, feature):
    values = options(cfg)
    return values["enabled"] and values[feature]


def deepseek(cfg):
    # 只自动调整已验证的官方协议，其他兼容服务保持用户原配置。
    return (cfg.get("protocol", "openai") == "openai"
            and urlsplit(cfg.get("base_url", "")).hostname == "api.deepseek.com"
            and cfg.get("model") in ("deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro"))


_DEEP = re.compile(
    r"仔细|认真|深入|深度|深思|推理|分析|比较|权衡|规划|方案|计划|总结|归纳|整理|压缩|"
    r"代码|编程|算法|调试|排查|报错|修复|优化|部署|删除|覆盖|付款|转账|权限|"
    r"证明|求解|计算|公式|数学|风险|原因|怎么办|怎么做|电脑|屏幕|浏览器|"
    r"安装|卸载|注册表|数据库|隐私|个人信息|法律|药|发烧|怀孕|```|Traceback|"
    r"难过|难受|伤心|生气|委屈|害怕|焦虑|痛苦|孤独|失望|关系|感情|分手|"
    r"在乎|不开心|自杀|自伤|诊断|用药|合同|投资|为什么|怎么会|你觉得|"
    r"\b(debug|refactor|reason|analy[sz]e|diagnos|deploy|delete|payment)\w*\b", re.I)
_GREETING = re.compile(r"(?:你好|嗨|哈[喽啰]|早安|早上好|早[啊呀]?|中午好|下午好|晚上好|晚安|谢谢你?|辛苦[了啦]?|hi|hello)[呀啊呢哦啦~～！!。 .]*", re.I)
_CONTINUATION = re.compile(r"^(?:继续|接着|然后呢|再来|刚才|上面|之前|那个|这[个些件]|按[你上]|照[你上]|再(?:详细|说|解释|分析|试|改|查|做)|为什么|怎么办|怎么做)")
_STAMP = re.compile(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\]\s*")


def reasoning_config(cfg, messages):
    """显式配置优先；未知/复杂上下文保守保留深思，不通过额外模型做路由。"""
    result = dict(cfg)
    if (not enabled(cfg, "adaptive_thinking") or not deepseek(cfg)
            or cfg.get("thinking") is not None or cfg.get("reasoning_effort") is not None):
        return result
    purpose = cfg.get("_purpose", "对话")
    users = [m for m in messages if m.get("role") == "user"]
    current = _STAMP.sub("", str(users[-1].get("text") or "")).strip() if users else ""
    if current.startswith("（回复 ") and "\n" in current:
        current = current.split("\n", 1)[1].strip()
    start = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=len(messages))
    turn = messages[start:]
    previous = messages[max(0, start - 8):start]
    inherited = bool(_CONTINUATION.match(current)) and any(
        _DEEP.search(str(m.get("text") or "")[-1200:]) for m in previous if m.get("role") in ("user", "assistant"))
    has_tools = any(m.get("tool_calls") or m.get("role") == "tool" for m in turn)
    visual = any(m.get("image_refs") for m in turn)
    failed_tool = any(m.get("role") == "tool" and m.get("ok") is False for m in turn)
    if purpose != "对话" or not current or len(current) > 160 or visual or failed_tool or inherited or _DEEP.search(current):
        level = "high"
    elif not has_tools and _GREETING.fullmatch(current.strip()):
        level = "off"
    else:
        level = "low"
    result["thinking"] = {"type": "disabled" if level == "off" else "enabled"}
    if level != "off":
        result["reasoning_effort"] = level
    result["_reasoning_level"] = level
    return result


def cache_messages(cfg, messages):
    """仅移动由程序生成的上下文；保留所有历史思考、图像和工具配对。"""
    if not deepseek(cfg) or not enabled(cfg, "stable_prefix") or not messages or messages[0].get("role") != "system":
        return messages
    stable, marker, live = str(messages[0].get("text") or "").partition(LIVE_CONTEXT_START)
    if not marker:
        return messages
    # 在本轮首条 user 之前插入，工具进行中不会插到调用/回执之间。
    cut = next((i for i in range(len(messages) - 1, 0, -1)
                if messages[i].get("role") == "user"), None)
    if cut is None:
        return messages
    context = dict(role="system", text=live, hidden=True)
    return [dict(messages[0], text=stable), *messages[1:cut], context, *messages[cut:]]
