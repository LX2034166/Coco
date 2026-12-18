"""日志：写 data/logs/app.log，并把三类"平时根本看不见"的异常接进来。

pythonw 下没有控制台，线程异常、tkinter 回调异常、开屏时序问题全都无处可查，
这是转接文档里排在最前面的工程债。这里做三件事：

1. RotatingFileHandler（5MB × 3）落盘，控制台也留一份（用 run.py 启动时可见）；
2. 接 sys.excepthook / threading.excepthook / Tk.report_callback_exception；
3. 写盘前脱敏：配置里的密钥按字面量替换，另加一条通用模式兜底。
"""
from __future__ import annotations

import base64
import json
import logging
import logging.handlers
import re
import sys
import threading
import traceback
from pathlib import Path

from .paths import AGENT_HOME, DATA_DIR

LOGGER_NAME = "coco"
LOG_DIR = DATA_DIR / "logs"
LOG_FILE = LOG_DIR / "app.log"
MAX_BYTES = 5 * 1024 * 1024
BACKUPS = 3

# 通用模式：api_key="xxx" / api_secret: xxx / password=xxx / token=xxx
_GENERIC = re.compile(
    r"(?i)\b(api[_-]?key|api[_-]?secret|app[_-]?id|secret|password|passwd|token)"
    r"([\"']?\s*[:=]\s*[\"']?)([A-Za-z0-9+/=_\-.%]{6,})"
)

_SECRET_FIELDS = ("api_key", "api_secret", "app_id", "password", "token", "secret")
_SECRET_KEY = re.compile(r"(?i)(api[_-]?key|api[_-]?secret|private[_-]?key|credential|secret|token|password|passwd|app[_-]?id)")

# 长得像 base64 的长串（URL 里的 authorization=... 就是这种）。
# 字符表故意不含 "/"，否则会沿着 wss://host/path 一路吃过去，解码必然失败。
_B64ISH = re.compile(r"[A-Za-z0-9+=_\-]{24,}")
# URL 里的敏感查询参数，不管值是明文还是 base64，一律抹掉
_URL_SECRET = re.compile(
    r"(?i)([?&;](?:authorization|signature|token|key|api[_-]?key|api[_-]?secret|secret)=)"
    r"([A-Za-z0-9+/=_\-.%]{12,})"
)


def _collect_secrets(node, found: set) -> None:
    """只收"键名看起来像密钥"的字符串。

    只采集密钥字段，避免把模型名称和目录这类正常值当成密钥，
    日志里出现 *** 反而更难读。
    """
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, str) and _SECRET_KEY.search(str(key)) and len(value) >= 6:
                found.add(value)
            else:
                _collect_secrets(value, found)
    elif isinstance(node, (list, tuple)):
        for value in node:
            _collect_secrets(value, found)


def secret_values(paths=None) -> list[str]:
    """读配置，取需要从日志里抹掉的密钥字面量。"""
    found: set[str] = set()
    for path in paths or (Path(__file__).resolve().parent.parent / "config.json",
                          Path(__file__).resolve().parent.parent / "settings.json",
                          AGENT_HOME / "settings.json", AGENT_HOME / "config.json"):
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        _collect_secrets(data, found)
    return sorted(found, key=len, reverse=True)


def _redact_encoded(text: str, secrets: list[str]) -> str:
    """抹掉编码后藏着的密钥。

    只按字面量替换挡不住这种：讯飞 401 的报错带着整条 WebSocket URL，
    authorization 是一串 base64，解码出来就是 api_key="sk-..."。
    两条路：URL 里的敏感参数直接抹；其余长 base64 串解一次，含密钥才抹。
    """
    out = _URL_SECRET.sub(lambda m: m.group(1) + "***", text)
    if not secrets:
        return out

    def repl(match: "re.Match[str]") -> str:
        token = match.group(0)
        probe = token.replace("-", "+").replace("_", "/")
        probe += "=" * (-len(probe) % 4)
        try:
            raw = base64.b64decode(probe, validate=False).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001  解不出来就当普通文本放过
            return token
        if any(value and value in raw for value in secrets):
            return "***"
        return token

    return _B64ISH.sub(repl, out)


def redact(text: str, secrets: list[str] | None = None) -> str:
    """把密钥字面量、base64 里的密钥、api_key=xxx 这类结构都换成 ***。"""
    if not text:
        return text
    found = secrets if secrets is not None else secret_values()
    out = _redact_encoded(text, found)
    for value in found:
        if value and value in out:
            out = out.replace(value, "***")
    out = _GENERIC.sub(lambda m: m.group(1) + m.group(2) + "***", out)
    return out


class _RedactingFormatter(logging.Formatter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def setup(level: str | int = "info") -> logging.Logger:
    """创建（幂等）主日志器，返回它。调用一次即可。"""
    logger = logging.getLogger(LOGGER_NAME)
    if getattr(logger, "_coco_ready", False):
        return logger

    if isinstance(level, str):
        level = getattr(logging, level.upper(), logging.INFO)

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger.setLevel(level)
    logger.propagate = False

    fmt = _RedactingFormatter(
        "%(asctime)s %(levelname)-5s [%(threadName)s] %(name)s: %(message)s",
        "%Y-%m-%d %H:%M:%S")

    file_handler = logging.handlers.RotatingFileHandler(
        LOG_FILE, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    # 有控制台时（run.py）也打一份，方便当场看。
    # pythonw 下 sys.stderr 可能是 None，GBK 控制台也打不出 ✓ 这类字符，
    # 所以先判空、再尽量改成 utf-8/replace，避免 logging 自己报 "Logging error"。
    stream = sys.stderr
    if stream is not None:
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
        console = logging.StreamHandler(stream)
        console.setFormatter(fmt)
        logger.addHandler(console)

    logger._coco_ready = True     # type: ignore[attr-defined]
    return logger


def install_hooks(logger: logging.Logger) -> None:
    """把主线程、子线程、tkinter 回调里的异常都写进日志。"""

    def excepthook(exc_type, exc, tb):
        logger.error("未捕获异常：%s", exc_type.__name__,
                     exc_info=(exc_type, exc, tb))
        try:
            traceback.print_exception(exc_type, exc, tb)
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = excepthook

    def thread_hook(args):
        if args.exc_type is SystemExit:
            return
        name = getattr(getattr(args, "thread", None), "name", "?")
        logger.error("线程未捕获异常（%s）：%s", name, args.exc_type.__name__,
                     exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    threading.excepthook = thread_hook


def attach_tk(root, logger: logging.Logger) -> None:
    """tkinter 回调里的异常默认只 print，这里转进日志。"""
    def report(exc, value, tb):
        logger.error("Tk 回调异常：%s", exc.__name__, exc_info=(exc, value, tb))

    try:
        root.report_callback_exception = report
    except Exception:  # noqa: BLE001
        pass


def get_logger(suffix: str = "") -> logging.Logger:
    return logging.getLogger("%s.%s" % (LOGGER_NAME, suffix) if suffix else LOGGER_NAME)
