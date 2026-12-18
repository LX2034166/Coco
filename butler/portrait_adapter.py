"""Coco 的宿主适配层（v2.0 情感陪伴 + 本地版支持）。已安装的 DSH 包在独立解释器里走同一套协议。"""
import json
import logging
from collections import deque
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import uuid

from .learning import AUTHORITY, QUOTED_SOURCE
from .learning_policy import SOURCE
from .logsetup import redact
from .preferences import read_settings

# 本地画像只接受用户授权且不含敏感信息的输入。
PORTRAIT_SENSITIVE = re.compile(
    r"密码|密钥|凭据|身份证|银行卡|信用卡|手机号|电话|住址|我住|邮箱|病历|诊断|确诊|患有|"
    r"抑郁|焦虑症|怀孕|癌症|高血压|糖尿病|工资|收入|存款|欠款|债务|性取向|宗教|政治立场|"
    r"api[ _-]?key|access[ _-]?token|secret|(?<!\d)1[3-9]\d{9}(?!\d)|(?<!\d)\d{16,19}(?!\d)",
    re.I,
)

log = logging.getLogger(__name__)
WORKER = Path(__file__).resolve().parents[1] / "plugins" / "jianji" / "dual_portrait.py"
CONTEXT = {"chat": "私聊", "work": "工作", "global": "通用"}
LOCAL_RECEIPT = "见己本地画像回执\n"
CHARACTER_COMMAND = re.compile(
    r"^(?:(?:查看性格画像|查看画像|查看生活锚点|画像状态|性格问答|重新开始性格问答|跳过性格问题|"
    r"结束性格问答|撤回上一条性格线索|确认清除我的性格画像|开启自然画像学习|暂停自然画像学习|"
    r"自然画像学习状态|开启无痕画像|关闭无痕画像)$|"
    r"(?:性格回答|记录性格|记录关系需求|记录相处约定|撤回性格线索)(?= |$))"
)
REASONING_COMMAND = re.compile(r"^(?:画像推演(?= |$)|综合性格画像$)")
MODEL_KEYS = ("base_url", "api_key", "model", "protocol", "temperature")
AGENT_NAMES = ["Coco", "coco"]
BURST_WINDOW_SEC = 90.0
_pending = deque()
_lock = threading.Lock()
_running = False
_burst_state = {}
BOOTSTRAP = """
import json
from pathlib import Path
import runpy
import sys

worker = Path(sys.argv.pop(1))
sys.path.insert(0, str(worker.parent))
if len(sys.argv) == 2:
    runpy.run_path(str(worker), run_name="__main__")
else:
    from dual_portrait import AXES, COMPANION, Portrait
    from personality_portrait import DIMENSIONS
    try:
        from portrait_affective import AFFECTIVE_AXES
    except ImportError:
        AFFECTIVE_AXES = {}
    request = json.loads(sys.stdin.buffer.read(64001))
    database = Path(sys.argv[1])
    if database.is_file():
        result = Portrait(database).process(request)
    else:
        axes = [{"axis": axis, "label": spec[0], "facet": spec[1],
                 "coverage": 0, "scenes": [], "evidence": []} for axis, spec in DIMENSIONS.items()]
        result = {
            "user": [], "companion": [], "affective": [], "boundaries": [], "anchors": [],
            "relationship": {"stage": "acquaintance", "stage_label": "初识试探", "trust_score": 0.15, "turns": 0},
            "personality": {"axes": axes, "relationship": [], "conditional": []},
        }
    result["axes"] = {
        "user": [[axis, spec["label"], spec["left"], spec["right"]] for axis, spec in AXES.items()],
        "companion": [[axis, *spec] for axis, spec in COMPANION.items()],
        "affective": [[axis, *spec] for axis, spec in AFFECTIVE_AXES.items()],
    }
    result["version"] = 1
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
"""


def local_command(text):
    command = text.strip()
    return (
        command in ("查看双画像", "撤回上一条画像", "确认清除我的双画像", "记住本局画像")
        or bool(CHARACTER_COMMAND.match(command))
        or command.startswith(("画像小游戏", "画像选择"))
    )


def command_reply(text, prompt):
    if prompt.startswith(LOCAL_RECEIPT):
        return prompt.removeprefix(LOCAL_RECEIPT)
    if REASONING_COMMAND.match(text.strip()) and not prompt:
        return "本轮画像不可用。请在已开启学习的桌面主对话中重试。"
    if not local_command(text):
        return ""
    if not prompt:
        return "本轮画像不可用。请在已开启学习的桌面主对话中重试。"
    body = prompt.splitlines()[1:]
    if text.strip() != "查看双画像":
        body = [
            line for line in body
            if not line.startswith(("用户习惯｜", "期望角色｜", "情感动力学｜", "待试的配合方式："))
        ]
    return "\n".join(body)


def owner_id(session, origin, sid):
    user = session.get("user_id")
    if user not in (None, "", 0, "0"):
        return "coco:user:" + str(user)
    if origin == "desktop":
        return "coco:desktop-owner"
    return "coco:mobile-session:" + str(sid)


def _record_burst(sid, text):
    now = time.monotonic()
    with _lock:
        state = _burst_state.get(sid) or {"items": [], "last_len": 0}
        prev_len = state["last_len"]
        recent = [item for item in state["items"] if now - item[0] <= BURST_WINDOW_SEC]
        burst_context = "\n".join(item[1] for item in recent)[-500:]
        if text and len(text) <= 240:
            recent.append((now, text))
            recent = recent[-5:]
        _burst_state[sid] = {"items": recent, "last_len": len(text)}
        if len(_burst_state) > 64:
            oldest = next(iter(_burst_state))
            if oldest != sid:
                _burst_state.pop(oldest, None)
        return prev_len, burst_context


def run_worker(state_dir, request):
    args = [
        sys.executable, "-I", "-B", "-X", "utf8", "-c", BOOTSTRAP, str(WORKER),
        str(Path(state_dir) / "jianji-portrait.sqlite3"),
    ]
    if request["op"] == "view":
        args.append("--chart")
    try:
        done = subprocess.run(
            args,
            input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=3.5,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        value = json.loads(done.stdout)
        if isinstance(value, dict) and value.get("version") == 1:
            return value
    except (OSError, ValueError, subprocess.SubprocessError):
        log.warning("见己画像请求暂时不可用。")
    return {}


def chart_snapshot(state_dir, session):
    sid = str(session.get("id") or "local-chart")
    return run_worker(
        state_dir,
        dict(version=1, op="view", owner=owner_id(session, "desktop", sid), session=sid, turn="local-chart"),
    )


def set_learning(state_dir, session, enabled):
    sid = str(session.get("id") or "local-chart")
    return run_worker(
        state_dir,
        dict(
            version=1,
            op="turn",
            owner=owner_id(session, "desktop", sid),
            session=sid,
            turn=uuid.uuid4().hex,
            text="开启自然画像学习" if enabled else "暂停自然画像学习",
        ),
    )


def submit_learning(state_dir, preference_path, cfg, jobs):
    global _running
    model = {key: cfg[key] for key in MODEL_KEYS if key in cfg}
    if not jobs or not model.get("model") or not model.get("base_url"):
        return
    with _lock:
        if len(_pending) >= 12:
            return
        _pending.append((state_dir, preference_path, model, jobs[0]))
        if not _running:
            _running = True
            threading.Thread(target=_learn_next, daemon=True, name="jianji-learning").start()


def _learn_next():
    global _running
    with _lock:
        state_dir, preference_path, cfg, request = _pending.popleft()

    def available():
        options = read_settings(preference_path)
        return options.get("learning_enabled", True) and options.get("jianji_portrait_enabled", False)

    try:
        if not available():
            return
        task = run_worker(state_dir, dict(request, op="learn_prepare")).get("extraction")
        if not task:
            return
        from . import model_client
        messages = [{"role": "system", "text": task["system"]}, {"role": "user", "text": task["input"]}]
        cfg.update(request_timeout_sec=12, max_tokens=1600, _purpose="见己自然画像")
        # 同一模型路由的独立文本提取，不带入 Coco 人设、工具、主对话状态或原始历史。
        result = model_client.stream_chat(cfg, messages, [], lambda kind, data: None)
        raw = result.get("text", "")
        if available():
            safe_raw = raw if isinstance(raw, str) and len(raw) <= 10000 else ""
            run_worker(state_dir, dict(request, op="learn_apply", extraction=safe_raw))
    except Exception:
        log.warning("见己本轮自然画像提取未完成。")
    finally:
        with _lock:
            if _pending:
                threading.Thread(target=_learn_next, daemon=True, name="jianji-learning").start()
            else:
                _running = False


def turn_prompt(
    *, state_dir, session, turn, text, previous, condition, origin, trusted_mobile, enabled, learning_jobs=None
):
    if not WORKER.is_file() or not enabled or not session or (origin != "desktop" and not (origin == "mobile" and trusted_mobile)):
        return ""
    sid = session.get("id")
    command = text.strip()
    explicit = bool(CHARACTER_COMMAND.match(command) or REASONING_COMMAND.match(command))
    if not sid or condition == "story" and not (local_command(command) or explicit):
        return ""
    filters = (AUTHORITY, PORTRAIT_SENSITIVE) if explicit else (AUTHORITY, QUOTED_SOURCE, PORTRAIT_SENSITIVE, SOURCE)
    if any(p.search(text) for p in filters) or redact(text) != text:
        if explicit:
            return LOCAL_RECEIPT + "请删去敏感信息，再发送这条画像请求。"
        return ""
    prev_user_len, burst_context = _record_burst(str(sid), "" if explicit else text)
    # 未绑定帐号的桌面会话归本机主人。未绑定的移动会话即使获准反馈也只在本会话积累。
    request = dict(
        version=1,
        op="turn",
        owner=owner_id(session, origin, sid),
        session=str(sid),
        turn=str(turn),
        text=text if len(text) <= 8000 else "",
        context=CONTEXT.get(condition, "通用"),
        previous=(
            previous[-600:]
            if previous and redact(previous) == previous and not (PORTRAIT_SENSITIVE.search(previous) or AUTHORITY.search(previous))
            else ""
        ),
        prev_user_len=prev_user_len,
        burst_context=burst_context,
        agent_names=AGENT_NAMES,
        background=learning_jobs is not None,
    )
    response = run_worker(state_dir, request)
    if learning_jobs is not None and type(response.get("learn_epoch")) is int:
        learning_jobs.append(dict(request, epoch=response["learn_epoch"]))
    local = response.get("local_reply")
    if isinstance(local, str) and local:
        return LOCAL_RECEIPT + local
    if not response and explicit:
        return LOCAL_RECEIPT + "画像暂时无法读取，请稍后再试。"
    prompt = response.get("prompt")
    return prompt if isinstance(prompt, str) else ""
