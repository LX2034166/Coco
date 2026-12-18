"""不请求模型的分工策略；只收紧委派，主代理原有工具保持可用。"""
import re

MODES = {"auto": "智能分工", "available": "始终开放", "solo": "仅 Coco"}
LIMITS = {
    "workers": (2, 2, "并发数"),
    "task_limit": (6, 12, "整轮任务数"),
    "request_limit": (8, 24, "模型请求数"),
    "token_limit": (48000, 200000, "Token预算"),
    "total_timeout_sec": (120, 600, "共享时限（秒）"),
    "output_tokens": (8192, 16000, "单次输出上限"),
}
ROUTES = {"pending": "尚未路由", "chat": "直接交流", "tools": "Coco 处理", "research": "可分工查证"}
REASONS = {
    "pending": "在路由前已结束",
    "disabled": "工具已关闭", "solo": "已选择仅 Coco", "available": "已选择始终开放分工",
    "explicit": "本轮明确要求分工", "declined": "本轮要求独立处理",
    "complex": "任务包含多项查证或比较", "continuation": "延续上一项查证任务",
    "single": "单项操作由 Coco 处理", "conversation": "本轮以直接交流为主",
    "uncertain": "任务较复杂，按需选择分工", "restricted": "当前权限不开放委派",
}
_STAMP = re.compile(r"^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\]\s*")
_CONTINUE = re.compile(r"^(?:继续|接着|然后呢|按[你上]|照[你上]|再(?:查|做|分析|核对))")
_WORK = re.compile(r"查|搜|资料|文件|附件|代码|报错|修复|方案|分析|对比|比较|核对|审查|整理|总结|研究|调试|优化|项目|报告|安装|打开|提醒|待办|记住|操作|运行|设置|工具|电脑|浏览器|截图|部署|删除|修改|保存|执行|\b(?:search|read|debug|compare|review|research|file|run)\b", re.I)
_COMPLEX = re.compile(r"并行|分工|子代理|多\s*agent|分别|各自|全面|交叉验证|对比|比较|多个|多份|两[项份个]|三[项份个]|\b(?:parallel|agents|compare)\b", re.I)
_DELEGATE = re.compile(r"(?:用|让|派|启用|开|请).{0,8}(?:子代理|多\s*agent)|并行.{0,10}(?:查|搜|核对|研究|处理)|分工|\b(?:parallel|multi.agent)\b", re.I)
_NO_DELEGATE = re.compile(r"(?:不[要用必需]|别|无需|禁止).{0,8}(?:子代理|分工|并行|多\s*agent)|(?:你自己|独自|独立).{0,5}(?:做|处理|完成|查)", re.I)


def options(value=None, *, strict=False):
    value = value if isinstance(value, dict) else {}
    mode = value.get("mode", "auto")
    if not isinstance(mode, str) or mode not in MODES:
        if strict:
            raise ValueError("请选择有效的分工模式")
        mode = "auto"
    result = {"mode": mode}
    for key, (default, maximum, label) in LIMITS.items():
        number = value.get(key, default)
        if type(number) is not int or not 1 <= number <= maximum:
            if strict:
                raise ValueError("%s须为1～%d的整数" % (label, maximum))
            number = default
        result[key] = number
    return result


def apply_settings(cfg, value):
    clean = options(value)
    return dict(cfg, _agent_dispatch_mode=clean["mode"],
                **{"subagent_" + k: v for k, v in clean.items() if k != "mode"})


def _text(message):
    text = _STAMP.sub("", str(message.get("text") or "")).strip()
    if text.startswith("（回复 ") and "\n" in text:
        text = text.split("\n", 1)[1].strip()
    return text


def route_for(cfg, messages, allowed=None):
    mode = cfg.get("_agent_dispatch_mode", "auto")
    mode = mode if isinstance(mode, str) and mode in MODES else "auto"
    users = [m for m in messages if m.get("role") == "user"]
    current = _text(users[-1]) if users else ""
    route, reason, delegate = "chat", "conversation", False
    if not cfg.get("tools_enabled", True):
        reason = "disabled"
    elif allowed is not None and not ({"subagent", "subagents"} & set(allowed)):
        route, reason = "tools", "restricted"
    elif _NO_DELEGATE.search(current):
        route, reason = "tools", "declined"
    elif mode == "solo":
        route, reason = "tools", "solo"
    elif mode == "available":
        route, reason, delegate = "research", "available", True
    elif _DELEGATE.search(current):
        route, reason, delegate = "research", "explicit", True
    elif _CONTINUE.match(current) and any(_WORK.search(_text(m)) and _COMPLEX.search(_text(m)) for m in users[-2:-1]):
        route, reason, delegate = "research", "continuation", True
    elif _WORK.search(current) and _COMPLEX.search(current):
        route, reason, delegate = "research", "complex", True
    elif _WORK.search(current) and len(current) > 160:
        route, reason, delegate = "research", "uncertain", True
    elif _WORK.search(current):
        route, reason = "tools", "single"
    elif len(current) > 160 or any(m.get("image_refs") for m in users[-1:]):
        route, reason, delegate = "research", "uncertain", True
    return dict(mode=mode, route=route, reason=reason, delegate=delegate)


def instruction(route):
    if route["delegate"]:
        return ("\n# 本轮分工\n可按需用subagents拆分独立的只读查证，依赖必须声明；不必为了分工而分工，"
                "能直接完成时直接做。主Coco统一回复，命令、修改、电脑操作和确认由主Coco处理。"
                "尽量将独立项放在一批，避免重复检索；仅交付必要资料和已授权memory_ids。"
                "依据真实回执整合；部分完成、失败和未核实事项须如实说明，不能重派同一任务绕过预算。")
    return "\n# 本轮分工\n本轮由主Coco直接处理；原有查询和执行工具按权限使用，不派发子代理。"
