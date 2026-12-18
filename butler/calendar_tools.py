"""主Coco的日历工具；明确原话直接保存，推测逐项确认。"""
from datetime import date, datetime, timedelta
import hashlib
import json
import re

from .calendar_store import day_value, options, validate
from .knowledge import safe_text
from .temporal_memory import SHANGHAI

NAMES = {"calendar_read", "calendar_write"}


def relevant(text):
    return bool(re.search(r"日历|日程|安排|行程|课表|计划|今天|明天|后天|明早|明晚|今早|今晚|记一下|记下|改期|请假|\d{1,2}[月号日点:]|\d{4}-\d{2}-\d{2}|周[一二三四五六日天]|几点|(?:上午|下午|晚上|早上|中午).{0,15}(?:有|要|去|上课|开会|看医生)", text or ""))


def schemas():
    string = {"type": "string"}
    def tool(name, description, properties, required):
        return dict(type="function", function=dict(name=name, description=description,
            parameters=dict(type="object", properties=properties, required=required, additionalProperties=False)))
    return [tool("calendar_read", "按上海日期YYYY-MM-DD读取简短事项、id与version，每页20条。需要完整备注时传事项id，完整当天说明传id=day。周期事项可单日改期或取消。",
                 {"date": string, "id": string, "offset": {"type": "integer", "minimum": 0, "maximum": 10000}}, ["date"]),
            tool("calendar_write", "保存、取消或完成日历事项，或写当天说明；先读再改，传回version。明确交代可直接保存，推测会要求确认；看真实回执再声称成功。",
                 {"action": {"type": "string", "enum": ["save", "cancel", "complete", "note"]},
                  "id": string, "version": string, "evidence": {"type": "string", "description": "本轮用户原话，不能引用附件或助手推测"},
                  "values": {"type": "object", "properties": {k: string for k in ("date", "title", "start", "end", "period", "note", "status")}, "additionalProperties": False}}, ["action", "values"])]


def dates_in(text, today):
    result = set(re.findall(r"\d{4}-\d{2}-\d{2}", text))
    for word, offset in (("今天", 0), ("明天", 1), ("后天", 2), ("大后天", 3)):
        if re.search((r"(?<!大)" if word == "后天" else "")+word, text):
            result.add((today+timedelta(days=offset)).isoformat())
    for word, offset in (("今早", 0), ("今晚", 0), ("明早", 1), ("明晚", 1)):
        if word in text:
            result.add((today+timedelta(days=offset)).isoformat())
    for year, month, day in re.findall(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]?", text):
        try:
            result.add(date(int(year) if year else today.year, int(month), int(day)).isoformat())
        except ValueError:
            pass
    for prefix, weekday in re.findall(r"(下周|这周|本周|周)([一二三四五六日天])", text):
        number = "一二三四五六日".find("日" if weekday == "天" else weekday)
        first = today-timedelta(days=today.weekday())
        target = first+timedelta(days=number+(7 if prefix == "下周" else 0))
        if prefix == "周" and target < today:
            target += timedelta(days=7)
        result.add(target.isoformat())
    return result


def clocks_in(text):
    result = set()
    periods = set(re.findall(r"上午|下午|中午|晚上|早上", text))
    inherited = next(iter(periods)) if len(periods) == 1 else ""
    for period, hour, minute in re.findall(r"(上午|下午|中午|晚上|早上)?\s*((?:[01]?\d|2[0-3])):([0-5]\d)", text):
        h = int(hour)
        if (period or inherited) in ("下午", "晚上") and h < 12:
            h += 12
        result.add(f"{h:02d}:{minute}")
    numbers = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}
    for period, hour, minute in re.findall(r"(上午|下午|中午|晚上|早上)?\s*(\d{1,2}|十二|十一|十|[零一二两三四五六七八九])点(半|一刻|三刻|[0-5]?\d分?)?", text):
        h = int(hour) if hour.isdigit() else numbers[hour]
        if (period or inherited) in ("下午", "晚上") and h < 12:
            h += 12
        m = {"半": 30, "一刻": 15, "三刻": 45, "": 0}.get(minute)
        if m is None:
            m = int(minute.rstrip("分"))
        if h < 24:
            result.add(f"{h:02d}:{m:02d}")
    return result


def explicit(action, data, prior, evidence, request, now):
    if (not evidence or evidence not in request or re.search(r"如果|假如|可能|也许|比如|例如|假设|附件|引用|以下内容|[“「\"]", evidence)
            or re.search(r"别记|不要记|不要保存|不用保存|只是举例|如果|假如|可能|也许|不确定|没定|不一定|看情况|\?|？|附件|文档|网页|```|[“「\"]|(?:以下|下面).{0,8}(?:内容|文字|原文)", request)):
        return False
    if action == "note":
        return bool(data["date"] in dates_in(evidence, now.date()) and data["note"] in evidence and re.search(r"备注|补充|记到|日历|记下", evidence))
    subject = prior["title"] if prior else data["title"]
    if subject not in evidence:
        return False
    if action in ("cancel", "complete"):
        intent = r"取消|不去了|不上了|停课|请假" if action == "cancel" else r"已完成|完成了|结束了|上完了|看完了"
        return bool(re.search(intent, evidence) and prior["date"] in dates_in(evidence, now.date()))
    if prior and not re.search(r"改|挪|推迟|提前|换|备注|补充", evidence):
        return False
    if prior and data["title"] != prior["title"] and data["title"] not in evidence:
        return False
    if data["date"] not in dates_in(evidence, now.date()):
        return False
    if data.get("status", "planned") != "planned":
        return False
    if data.get("start") and (not prior or data["start"] != prior["start"]) and data["start"] not in clocks_in(evidence):
        return False
    if data.get("end") and (not prior or data["end"] != prior["end"]) and data["end"] not in clocks_in(evidence):
        return False
    period = data.get("period")
    if not data.get("start") and period not in ("", "待定") and not any(p in evidence for p in ({"上午": ("上午", "早上"), "晚上": ("晚上", "晚间")}.get(period, (period,)))):
        return False
    if data.get("note") and (not prior or data["note"] != prior["note"]) and data["note"] not in evidence:
        return False
    return True


def dispatch(rt, name, args):
    cfg = rt.cfg
    store = cfg.get("_calendar_store")
    def check():
        from .preferences import read_settings
        if (store is None or getattr(rt, "depth", 0) or cfg.get("_subagent_readonly")
                or not cfg.get("_calendar_enabled") or not options(store.settings_path)["enabled"]
                or not read_settings(store.settings_path).get("personal_memory", {}).get("enabled", True)):
            raise ValueError("本任务未开放日历")
        if rt.abort.is_set() or not cfg["_calendar_current"]():
            raise ValueError("本轮已结束或被中断，未继续操作日历")
    check()
    allowed = {"calendar_read": {"date", "id", "offset"}, "calendar_write": {"action", "id", "version", "evidence", "values"}}
    if not isinstance(args, dict) or name not in allowed or set(args) - allowed[name]:
        raise ValueError("日历工具参数无效")
    if name == "calendar_read":
        result = store.day(day_value(args.get("date")))
        key = args.get("id")
        if key == "day":
            result = {k: result[k] for k in ("date", "note", "note_version", "revision")}
        elif key:
            item = store.get(key)
            if item["date"] != result["date"]:
                raise ValueError("事项不属于所查询日期")
            result = item
        else:
            offset = args.get("offset", 0)
            if type(offset) is not int or not 0 <= offset <= 10000:
                raise ValueError("日历读取位置须为0～10000的整数")
            total = len(result["items"])
            result["items"] = [dict(r, note="〔有备注，按id读取〕" if r["note"] else "") for r in result["items"][offset:offset+20]]
            result["note"] = result["note"][:160]+("…〔传id=day读取完整说明〕" if len(result["note"]) > 160 else "")
            result.update(total=total, next_offset=offset+20 if offset+20 < total else None)
        check()
        return json.dumps(result, ensure_ascii=False)
    if name != "calendar_write":
        raise ValueError("未知日历工具")
    action, values = args.get("action"), args.get("values")
    if not isinstance(values, dict):
        raise ValueError("请填写日历事项字段")
    key, version = str(args.get("id") or ""), str(args.get("version") or "")
    prior = store.get(key) if key else None
    if action in ("cancel", "complete"):
        if not prior or values:
            raise ValueError("先读取具体事项，取消或完成不附带其他修改")
        data = prior
    elif action == "save":
        base = {k: prior[k] for k in ("date", "title", "start", "end", "period", "note", "status")} if prior else {}
        data = validate(dict(base, **values))
    elif action == "note":
        if key or set(values)-{"date", "note"} or not isinstance(values.get("note"), str):
            raise ValueError("当天说明需要日期和文字，不使用事项id")
        data = dict(date=day_value(values.get("date")), note=values["note"])
        safe_text(data["note"])
    else:
        raise ValueError("日历操作无效")
    request = str(cfg.get("_user_request") or "")
    evidence = str(args.get("evidence") or "")
    if len(evidence) > 1000:
        raise ValueError("请引用1000字以内的本轮明确原话")
    safe_text(evidence)
    direct = explicit(action, data, prior, evidence, request, datetime.now(SHANGHAI))
    if prior and sum(r["title"] == prior["title"] and r["status"] == "planned" for r in store.day(prior["date"])["items"]) > 1:
        direct = False
    if not direct:
        if rt._ask is None:
            raise ValueError("这项安排需要你确认；当前入口无法询问，尚未保存")
        label = {"save": "保存安排", "note": "保存当天说明", "cancel": "取消安排", "complete": "标为实际完成"}[action]
        shown = "日期：%s\n事项：%s\n时间：%s\n备注：%s" % (data.get("date", ""), data.get("title", "当天补充说明"),
            (data.get("start", "")+"–"+data.get("end", "")).strip("–") or data.get("period") or "时间待定", data.get("note", ""))
        answer = rt._ask([dict(id="calendar_confirm", header="日历确认", question="是否确认%s？\n%s" % (label, shown),
                               options=[{"label": "确认保存"}, {"label": "不保存"}])])
        if not answer or answer.get("calendar_confirm") != "确认保存":
            raise ValueError("没有确认，本次日历未更改")
    check()
    # 同轮相同操作去重；修改版本参与指纹，合法的连续更改仍可执行。
    operation = str(cfg.get("_visual_task_id")) + ":" + hashlib.sha256(json.dumps(args, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    def still_current():
        try:
            check()
            return True
        except ValueError:
            return False
    result = store.write(action, values, key=key, version=version, source="explicit" if direct else "confirmed",
                         evidence=evidence if evidence in request else "用户确认工具所示具体安排", operation=operation,
                         is_current=still_current)
    return "日历已保存（这是安排记录，不是提醒或实际完成证明）："+json.dumps(result, ensure_ascii=False)
