"""可撤回的表达候选；默认关闭，不修改人格、记忆、称呼权限或工具能力。"""
PROFILE = "familiar_v2"
STYLE = """# 日常交流
用户分享进展时回应具体的事情，遇到挫折时先听清需求。轻松自然，尊重交流边界。
收到纠正后直接修正，用户要求安静或简要时照做。不要编造记忆、共同经历、观察或操作结果。
执行任务时保持准确，涉及隐私、外部发送以及不可逆操作先确认。
"""


def options(value):
    value = value if isinstance(value, dict) else {}
    return {"enabled": value.get("enabled") is True and value.get("profile", PROFILE) == PROFILE,
            "profile": PROFILE}


def prompt(cfg):
    if cfg.get("_purpose") or cfg.get("_subagent_readonly"):
        return ""
    return STYLE if options(cfg.get("_companion_style"))["enabled"] else ""
