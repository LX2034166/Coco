"""反馈范围的本地判定；不调用模型、不持久化临时要求。"""
from __future__ import annotations

from datetime import datetime, timedelta
import re

SCOPES = {"long_term": "长期", "phase": "阶段"}
CONDITIONS = {"global": "一般交流", "work": "工作办事", "chat": "相处闲聊", "story": "故事创作"}
SOURCE = re.compile(r"小说角色|角色.{0,8}(?:台词|对白)|小说对白|引号里|引用.{0,8}(?:句子|内容)|```|不要当成我的(?:喜好|偏好)")
TEMPORARY = re.compile(r"这次|本次|这条|这回|今天|今晚|现在|暂时|这会儿|当前|这句话|这段话|这个句子|这份|这张|这篇|这封|这件事|先听我说完|等我说完")
FUTURE = re.compile(r"以后|今后|一直|每次|长期|平时|通常|总是|老是")
PHASE = re.compile(r"最近|近期|这段时间|本周|这周|本月|这个月|接下来[一二三四五六七八九十百\d]+天|未来[一二三四五六七八九十百\d]+天|直到\d{4}-\d{2}-\d{2}")
_WORK = re.compile(r"工作|干活|任务|Excel|Word|PDF|表格|报表|文件|代码|编程|导出|排查|修复|修一下", re.I)
_STORY = re.compile(r"故事|小说|创作|写作")
_CHAT = re.compile(r"聊天|闲聊|聊(?:一?会儿?|一聊|两句|聊)|相处|陪我|难过|委屈|伤心|开心|累了|心情")
_FOLLOWUP = re.compile(r"^(?:继续|接着|然后|还有|再|对[，,。！\s]*$|嗯[，,。！\s]*$|好[的呀吧]?[，,。！\s]*$|就按|按刚才|和刚才|上面|刚才|下一步)")


def local_now():
    return datetime.now().astimezone()


def parse_time(value):
    if not value:
        return None
    stamp = datetime.fromisoformat(str(value))
    return stamp if stamp.tzinfo else stamp.astimezone()


def condition(text):
    if _STORY.search(text):
        return "story"
    if _WORK.search(text):
        return "work"
    if _CHAT.search(text):
        return "chat"
    return "global"


def context_condition(query, previous="global"):
    current = condition(query)
    if current != "global":
        return current
    return previous if _FOLLOWUP.search(query.strip()) and previous in CONDITIONS else "global"


def turn_context(request, previous=None):
    """仅随当前会话保存的短约束；不进入学习库或跨会话召回。"""
    previous = previous if isinstance(previous, dict) else {}
    prior_domain = previous.get("condition", "global")
    domain = context_condition(request, prior_domain)
    temporary = list(previous.get("temporary") or [])[:3]
    changed = domain != "global" and domain != prior_domain
    if changed or re.search(r"换个(?:话题|任务)|换一个(?:话题|任务)|(?:任务|话题|故事)结束|先这样|我说完了|我发完了|接下来(?:帮我|处理)|开始新", request):
        temporary = []
    # 无场景的新陈述可继续当前话题；只有“继续”等才继承长期偏好的场景。
    if lifetime(request)["scope"] == "temporary" and re.search(r"回答|回复|语气|说话|解释|听我|等我|别急|建议", request):
        temporary = (temporary + [request[:400]])[-3:]
    # 只维持当前话题的明确纠正，不把一句吐槽写成跨会话的永久性格规则。
    correction = re.search(r"你(?:又|再|开始|又开始|再开始)讲(?:大道理|道理)|别(?:再)?讲大道理|(?:又|别)说教", request)
    if correction and not SOURCE.search(request):
        temporary = (temporary + ["本话题刚被指出说教；接下来不要自动复盘、讲方法或把改口变成追问。本轮明确交办除外。"])[-3:]
    return {"condition": domain, "temporary": list(dict.fromkeys(temporary))}


def _number(text):
    if text.isdigit():
        return int(text)
    digits = dict(zip("一二三四五六七八九", range(1, 10)))
    if "十" in text:
        left, right = text.split("十", 1)
        return digits.get(left, 1) * 10 + digits.get(right, 0)
    return digits.get(text, 7)


def lifetime(text, now=None):
    """返回范围及时间；模糊阶段用复核日，不冒充用户指定的截止日。"""
    now = now or local_now()
    if PHASE.search(text):
        end = None
        duration = re.search(r"(?:接下来|未来)([一二三四五六七八九十百\d]+)天", text)
        date = re.search(r"直到(\d{4}-\d{2}-\d{2})", text)
        if date:
            try:
                end = datetime.fromisoformat(date.group(1)).replace(tzinfo=now.tzinfo) + timedelta(days=1)
            except ValueError:
                return {"scope": "temporary", "valid_until": "", "review_at": ""}
        elif duration:
            end = now + timedelta(days=max(1, min(365, _number(duration.group(1)))))
        elif re.search(r"本周|这周", text):
            end = (now + timedelta(days=7 - now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        elif re.search(r"本月|这个月", text):
            end = (now.replace(day=28) + timedelta(days=4)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return {"scope": "phase", "valid_until": end.isoformat() if end else "",
                "review_at": "" if end else (now + timedelta(days=7)).isoformat()}
    if TEMPORARY.search(text):
        return {"scope": "temporary", "valid_until": "", "review_at": ""}
    return {"scope": "long_term", "valid_until": "", "review_at": ""}


def automatic_style(text):
    # 无明确持续信号的通用愿望留待确认；狭窄的惯常表达纠正可以直接生效。
    return bool(FUTURE.search(text) or PHASE.search(text) or
                re.search(r"^(?:不要|别).*(?:客服腔|说教|模板腔|总是|老是)", text))


def topic(kind, title, body):
    if kind == "表达偏好":
        for pattern, name in ((r"(?:回答|回复|说话|解释).*(?:简短|简洁|短一点|详细|展开|长一点)|回答长度", "回答长度"),
                              (r"说教", "说教"), (r"客服", "客服腔"), (r"模板", "模板表达"),
                              (r"陪我|哄我|关心", "陪伴表达"), (r"问我要不要", "提问方式"), (r"撒娇", "撒娇习惯")):
            if re.search(pattern, title + " " + body):
                return name
    if kind == "办事经验":
        target = re.search(r"Excel|Word|PDF|表格|报表|图片|录屏|文件|代码", body, re.I)
        return (target.group(0).lower() if target else "办事") + "流程"
    return title


def metadata(quote, body, kind, title, now=None):
    return dict(lifetime(quote, now), condition=condition(quote), topic=topic(kind, title, body))


def time_reason(item, now=None):
    now = now or local_now()
    try:
        end, review = parse_time(item.get("valid_until")), parse_time(item.get("review_at"))
    except (ValueError, TypeError):
        return "时间格式无效，需复核"
    if end and now >= end:
        return "已到用户指定的截止时间"
    if review and now >= review:
        return "阶段偏好已到复核时间"
    if item.get("scope") == "phase" and not (end or review):
        return "阶段偏好缺少截止或复核时间"
    return ""
