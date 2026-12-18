"""近况只汇总已经存在的本地状态，不生成私有推理或虚构经历。"""
from __future__ import annotations

from datetime import datetime
import time

from .growth import HELP, KINDS, safe_source
from .learning_policy import condition
from .logsetup import redact


def visible(text, limit=160):
    text = redact(str(text or ""))
    return text[:limit] if safe_source(text[:2000]) else "内容涉及隐私或引用，未在近况中展开"


def snapshot(engine):
    now = time.time()
    emotion = engine.emotion.snapshot(now)
    items = engine.growth.items(now)
    tasks = [r for r in engine.personal.tasks() if r["state"] != "completed" or condition(r["title"]) == "work"][:8]
    reminders = engine.personal.reminders()[:8]
    notices = [r for r in engine.personal.notices() if r["kind"] in ("proactive", "followup")][:8]
    session = engine.session or {}
    messages = list(session.get("messages") or [])
    today = datetime.fromtimestamp(now).astimezone().date().isoformat()
    said = []
    for message in messages[-80:]:
        if message.get("role") != "assistant" or message.get("hidden") or message.get("tool_calls"):
            continue
        created = str(message.get("created_at") or "")
        if created[:10] == today and message.get("text"):
            said.append(dict(text=visible(message["text"]), at=created))
    focus = "当前没有执行中的任务。"
    if engine.busy:
        focus = "正在回应：" + visible(getattr(engine, "_user_request", ""), 100)
    elif reminders:
        focus = "待办仍在延续：" + visible(reminders[0]["title"], 100)
    remembered = engine.daily.remembered(today)
    return dict(
        generated_at=now, focus=focus,
        emotion=dict(enabled=emotion["enabled"], expression=emotion["expression"], values=emotion["values"],
                     recent=[dict(kind=k, source=s, at=t) for k, s, t in emotion["recent"][:8]]),
        growth=dict(engine.growth.status(now), running=engine.growth_service.running, requested=engine.growth_service.requested,
                    items=items, kinds=KINDS),
        tasks=[dict(id=r["id"], title=visible(r["title"]), state=r["state"], at=r["updated_at"]) for r in tasks],
        reminders=[dict(id=r["id"], title=visible(r["title"]), due_at=r["due_at"], state=r["state"]) for r in reminders],
        proactive=[dict(text=visible(r["body"]), at=r["created_at"]) for r in notices], said_today=said[-8:],
        shared_memory=visible(remembered, 400) if remembered else "尚无可展示的每日相处记忆。",
        sources=["持续情绪与事件", "成长记录与原话依据", "本地任务、提醒与通知", "当前会话真实回复", "每日相处记忆"],
        missing=["独立虚拟生活生成器尚未接入；不会补写外出、饮食或身体经历"], help=HELP,
    )


def manage(engine, action, payload):
    """桌面与已鉴权手机复用同一管理入口；所有操作均不直接调用模型。"""
    if action == "growth_options":
        engine.growth_service.stop()
        config = engine.growth.save_options(payload.get("options"))
        if not config["enabled"] or not config["automatic"]:
            engine.growth_service.requested = False
    elif action == "growth_request":
        if engine.growth_service.running:
            raise ValueError("正在整理，完成后刷新即可，无需重复安排")
        config = engine.growth.options()
        if not config["enabled"] or not config["automatic"]:
            raise ValueError("请先开启成长与自动整理；整理会调用当前聊天模型")
        status = engine.growth.status()
        if status["pending_rounds"] < 2:
            raise ValueError("至少需要2轮新的有效相处材料；现在不发起模型调用")
        if status["today_calls"] >= config["daily_limit"] or status["failures"] >= 2 or status["quota_paused"]:
            raise ValueError("今日成长整理已到上限或暂停，请明天再安排；仍可人工管理特点")
        engine.growth_service.request()
        return dict(ok=True, message="已安排空闲整理，至少需要2轮有效材料，仍遵守每日上限和预算")
    elif action in ("growth_decide", "growth_edit", "growth_undo"):
        engine.growth_service.stop()
        item_id = str(payload.get("id", ""))
        if action == "growth_undo":
            engine.growth.undo(item_id)
        else:
            engine.growth.decide(item_id, "edit" if action == "growth_edit" else payload.get("operation"), payload.get("body"))
    else:
        raise ValueError("未知成长操作")
    return dict(ok=True, message="成长记录已更新，电脑与手机共用；下一轮对话生效")
