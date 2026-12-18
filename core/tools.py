"""工具集：与 DSH 对齐的本地能力，全部只用 Python 标准库实现。

每个工具 = 一段 OpenAI function schema + 一个 handler(rt, args) -> 文本输出。
handler 抛 ToolError 表示可预期的失败（会作为 ok=false 的工具结果回给模型）。
"""
from __future__ import annotations

import base64
import fnmatch
import html
import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import config as cfgmod
import db
import netpolicy
from task_result import TaskResult

SUBAGENT_READ_TOOLS = frozenset(("read", "glob", "grep", "web_fetch", "web_search", "memory_search", "memory_read"))


def child_path_allowed(rt, path):
    if not rt.cfg.get("_subagent_readonly"):
        return True
    try:
        relative = Path(path).resolve().relative_to(Path(rt.workspace).resolve())
    except (ValueError, OSError):
        return False
    parts = [p.lower() for p in relative.parts]
    return not any(p in {"data", ".git", ".codex", ".agents", ".aws", ".ssh"}
                   or p in {"settings.json", "config.json", ".env"} or p.startswith(".env.")
                   or p.startswith("settings.json.") for p in parts)

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env",
    "dist", "build", ".next", ".cache", ".idea", ".vscode", "site-packages",
    ".ollama.data", ".mypy_cache", ".pytest_cache", ".ruff_cache", "target",
}


class ToolError(Exception):
    """可预期的工具失败：回给模型，让它自己改。"""


def truncate(text: str, limit: int, note: str = "输出") -> str:
    if text is None:
        return ""
    if len(text) <= limit:
        return text
    head = text[: limit - 400]
    tail = text[-200:]
    return "%s\n\n…[%s过长，已截断：共 %d 字符]…\n\n%s" % (head, note, len(text), tail)


def spill(content: str, name: str) -> str:
    """把完整结果落盘，返回路径，供截断时提示。"""
    out = cfgmod.DATA_DIR / "spill"
    out.mkdir(parents=True, exist_ok=True)
    path = out / ("%s-%s.txt" % (name, uuid.uuid4().hex[:8]))
    path.write_text(content, encoding="utf-8", errors="replace")
    return str(path)


# ── 路径与权限 ───────────────────────────────────────────────────────────────

def resolve_path(rt: "ToolRuntime", raw: str, for_write: bool = False) -> Path:
    if not raw or not isinstance(raw, str):
        raise ToolError("缺少文件路径")
    p = Path(os.path.expandvars(os.path.expanduser(raw.strip().strip('"'))))
    if not p.is_absolute():
        p = Path(rt.workspace) / p
    p = p.resolve()
    if rt.cfg.get("file_access") == "workspace":
        root = Path(rt.workspace).resolve()
        try:
            p.relative_to(root)
        except ValueError:
            raise ToolError("工作目录之外没有权限：%s（当前配置 file_access=workspace）"
                            % rt.virt(root))
    if not child_path_allowed(rt, p):
        raise ToolError("子代理不能读取此配置、私人存储或工作目录之外的文件")
    return p


# ── 后台任务 ────────────────────────────────────────────────────────────────

class Job:
    def __init__(self, job_id: str, command: str, log_path: Path, proc: subprocess.Popen):
        self.id = job_id
        self.command = command
        self.log_path = log_path
        self.proc = proc
        self.started = time.time()
        self.finished = None
        self.exit_code = None
        self._read_offset = 0
        self._lock = threading.Lock()
        self._watcher = threading.Thread(target=self._watch, daemon=True)
        self._watcher.start()

    def _watch(self) -> None:
        code = self.proc.wait()
        with self._lock:
            self.exit_code = code
            self.finished = time.time()

    @property
    def running(self) -> bool:
        return self.finished is None

    def status_line(self) -> str:
        if self.running:
            return "运行中（已 %.1fs）" % (time.time() - self.started)
        return "已结束（退出码 %s，耗时 %.1fs）" % (self.exit_code, (self.finished or 0) - self.started)

    def read_new(self) -> str:
        try:
            data = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        with self._lock:
            new = data[self._read_offset :]
            self._read_offset = len(data)
        return new


class JobRegistry:
    def __init__(self) -> None:
        self._jobs: dict = {}
        self._lock = threading.Lock()

    def add(self, job_id: str, command: str, proc: subprocess.Popen, log_path: Path) -> Job:
        job = Job(job_id, command, log_path, proc)
        with self._lock:
            self._jobs[job.id] = job
        return job

    def get(self, job_id: str) -> Job:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise ToolError("没有这个后台任务：%s" % job_id)
        return job

    def list(self) -> list:
        with self._lock:
            return list(self._jobs.values())


JOBS = JobRegistry()


# ── shell ───────────────────────────────────────────────────────────────────

_shell_cache: list = []


def shell_command(cfg: dict) -> list:
    """返回可执行前缀，例如 ['pwsh','-NoProfile','-NonInteractive','-Command']。"""
    if _shell_cache:
        return _shell_cache
    want = (cfg.get("shell") or "auto").lower()
    candidates = []
    if want in ("auto", "pwsh"):
        candidates.append(["pwsh", "-NoProfile", "-NonInteractive", "-Command"])
    if want in ("auto", "powershell"):
        candidates.append(["powershell", "-NoProfile", "-NonInteractive", "-Command"])
    if want in ("auto", "bash"):
        candidates.append(["bash", "-lc"])
    if want == "none":
        candidates = []
    for cand in candidates:
        if shutil.which(cand[0]):
            _shell_cache.extend(cand)
            return _shell_cache
    return []


def _shell_env() -> dict:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _shell_argv(cfg: dict, command: str) -> list:
    prefix = shell_command(cfg)
    if not prefix:
        raise ToolError("本机找不到可用的 shell（pwsh / powershell / bash）")
    if prefix[0] in ("pwsh", "powershell"):
        command = "$OutputEncoding=[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command
    return prefix + [command]


def _creation_flags() -> int:
    return 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW


# ── 工具运行时 ───────────────────────────────────────────────────────────────

class ToolRuntime:
    """一次对话轮次内共享的工具上下文；子代理会拿到 depth+1 的副本。"""

    def __init__(self, cfg: dict, workspace: str, emit, abort: threading.Event,
                 session_id: str, depth: int = 0, todos: list | None = None,
                 ask=None, allowed=None, user_id=None, user_role=None, deliver=None):
        self.cfg = cfg
        self.workspace = workspace
        self.emit = emit          # emit(event: dict) -> None，用于把界面事件推给前端
        self.abort = abort
        self.session_id = session_id
        self.depth = depth
        self.todos = list(todos or [])
        self._ask = ask           # callable(questions) -> answers
        self.allowed = allowed    # None = 全部允许；否则是允许的工具名集合
        self.user_id = user_id    # 当前登录用户（保存人设等按账号生效的功能要用）
        self.user_role = user_role
        self._deliver = deliver   # callable(filename, content) -> dict，内存里交付文档
        # 只有管理员看得到真实磁盘路径；其他用户一律看虚拟的 /workspace
        self.show_real_paths = (user_role == "admin")
        self.output_limit = int(cfg.get("max_tool_output_chars", 30000))

    def virt(self, path_text) -> str:
        """真实路径 -> 给用户看的路径。管理员原样返回，其他人一律虚拟化。"""
        if path_text is None:
            return ""
        text = str(path_text)
        if self.show_real_paths:
            return text
        root = str(self.workspace or "")
        if root and text.lower().startswith(root.lower()):
            text = "/workspace" + text[len(root):]
        else:
            text = re.sub(r"[A-Za-z]:\\[^\s，。；、）)\]】]*", "/…", text)
        return text.replace("\\", "/")

    def permits(self, name: str) -> bool:
        return self.allowed is None or name in self.allowed

    def child(self, emit=None, allowed=None, memory_ids=None) -> "ToolRuntime":
        permitted = set(SUBAGENT_READ_TOOLS if allowed is None else allowed) & SUBAGENT_READ_TOOLS
        if self.allowed is not None:
            permitted &= set(self.allowed)
        cfg = dict(self.cfg, _subagent_readonly=True, file_access="workspace", _abort_event=self.abort)
        cfg["_accounting_session_id"] = self.session_id
        access = cfg.get("_memory_access")
        if memory_ids:
            if access is None:
                raise ToolError("本任务未开放个人记忆")
            cfg["_memory_access"] = access.fork(memory_ids)
        else:
            cfg["_memory_access"] = None
            permitted -= {"memory_search", "memory_read"}
        # 子任务只拿任务说明和授权ID，不带主Coco的私人上下文或写入服务。
        for key in tuple(cfg):
            if key.endswith("_prompt") or key in ("_personal_memory", "_self_context_service", "_emotion_store",
                    "_emotion_service", "_learning_service", "_user_request", "_memory_question_context", "_reply_reviewer",
                    "_calendar_store", "_calendar_context", "_calendar_current", "_calendar_enabled", "_calendar_tools_available"):
                cfg.pop(key, None)
        return ToolRuntime(cfg, self.workspace, emit or (lambda e: None), self.abort,
                           self.session_id, depth=self.depth + 1, todos=self.todos,
                           ask=self._ask, allowed=permitted, user_id=self.user_id,
                           user_role=self.user_role, deliver=None)

    def check_abort(self) -> None:
        if self.abort.is_set():
            raise ToolError("用户已中断本次执行")
        if time.monotonic() >= self.cfg.get("_subagent_deadline", float("inf")):
            raise ToolError("子任务已达到时间上限")


# ── 具体工具 ────────────────────────────────────────────────────────────────

def tool_read(rt: ToolRuntime, args: dict) -> str:
    path = resolve_path(rt, args.get("file_path"))
    if not path.exists():
        raise ToolError("文件不存在：%s" % path)
    if path.is_dir():
        raise ToolError("%s 是目录，请用 glob 或 pwsh 列目录" % path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ToolError("读取失败：%s" % exc)
    if b"\x00" in raw[:4096]:
        raise ToolError("这是二进制文件（%d 字节）：%s" % (len(raw), path))
    text = raw.decode("utf-8", "replace")
    lines = text.splitlines()
    total = len(lines)
    offset = max(1, int(args.get("offset") or 1))
    limit = int(args.get("limit") or 2000)
    chunk = lines[offset - 1 : offset - 1 + limit]
    if not chunk:
        return "文件共 %d 行；offset=%d 超出范围，没有内容。" % (total, offset)
    body = "\n".join("%5d\u2192%s" % (offset + i, line) for i, line in enumerate(chunk))
    head = "%s（共 %d 行，显示第 %d-%d 行）\n" % (rt.virt(path), total, offset, offset + len(chunk) - 1)
    return truncate(head + body, rt.output_limit, "文件内容")


def tool_write(rt: ToolRuntime, args: dict) -> str:
    path = resolve_path(rt, args.get("file_path"), for_write=True)
    content = args.get("content")
    if content is None:
        raise ToolError("缺少 content")
    existed = path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(content, encoding="utf-8")
    except OSError as exc:
        raise ToolError("写入失败：%s" % exc)
    lines = content.count("\n") + (1 if content else 0)
    return "%s %s（%d 行，%d 字符）" % ("已覆盖写入" if existed else "已新建", rt.virt(path), lines, len(content))


def tool_edit(rt: ToolRuntime, args: dict) -> str:
    path = resolve_path(rt, args.get("file_path"), for_write=True)
    old = args.get("old_string")
    new = args.get("new_string")
    if old is None or new is None:
        raise ToolError("edit 需要 old_string 与 new_string")
    if not path.exists():
        raise ToolError("文件不存在：%s" % rt.virt(path))
    text = path.read_text(encoding="utf-8", errors="replace")
    count = text.count(old)
    if count == 0:
        raise ToolError("在 %s 里找不到要替换的文本（注意缩进与换行必须完全一致）" % rt.virt(path))
    if count > 1 and not args.get("replace_all"):
        raise ToolError("要替换的文本在 %s 里出现 %d 次；请给出更长的唯一片段，或设置 replace_all=true" % (rt.virt(path), count))
    updated = text.replace(old, new) if args.get("replace_all") else text.replace(old, new, 1)
    path.write_text(updated, encoding="utf-8")
    return "已修改 %s（替换 %d 处）" % (rt.virt(path), count if args.get("replace_all") else 1)


def tool_glob(rt: ToolRuntime, args: dict) -> str:
    pattern = args.get("pattern")
    if not pattern:
        raise ToolError("缺少 pattern，例如 **/*.py")
    base = resolve_path(rt, args.get("path") or rt.workspace)
    if not base.exists():
        raise ToolError("目录不存在：%s" % rt.virt(base))
    limit = int(args.get("limit") or 100)
    hits = []
    try:
        for p in base.glob(pattern):
            rt.check_abort()
            if p.is_file() and child_path_allowed(rt, p):
                try:
                    hits.append((p.stat().st_mtime, p))
                except OSError:
                    continue
    except (ValueError, OSError) as exc:
        raise ToolError("glob 模式无效：%s" % exc)
    hits.sort(key=lambda x: x[0], reverse=True)
    paths = [str(p) for _, p in hits]
    shown = [rt.virt(p) for p in paths][:limit]
    out = "%d 个匹配（按修改时间倒序，最多显示 %d 个）\n" % (len(paths), limit)
    out += "\n".join(shown)
    if len(paths) > limit:
        out += "\n\n（共 %d 个匹配，这里只显示前 %d 个）" % (len(paths), limit)
    return truncate(out, rt.output_limit, "匹配结果")


def tool_grep(rt: ToolRuntime, args: dict) -> str:
    pattern = args.get("pattern")
    if not pattern:
        raise ToolError("缺少 pattern（正则表达式）")
    try:
        rx = re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise ToolError("正则表达式无效：%s" % exc)
    base = resolve_path(rt, args.get("path") or rt.workspace)
    include = args.get("include")
    patterns = [s.strip() for s in re.split(r"[,;]", include)] if include else []
    max_results = int(args.get("max_results") or 250)
    matches = []
    scanned = 0
    for root, dirs, files in os.walk(base):
        rt.check_abort()
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".git")]
        dirs[:] = [d for d in dirs if child_path_allowed(rt, Path(root) / d)]
        for name in files:
            rt.check_abort()
            if patterns and not any(fnmatch.fnmatch(name, pat) for pat in patterns):
                continue
            fpath = Path(root) / name
            if not child_path_allowed(rt, fpath):
                continue
            try:
                if fpath.stat().st_size > 2_000_000:
                    continue
                raw = fpath.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw[:4096]:
                continue
            scanned += 1
            text = raw.decode("utf-8", "replace")
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    matches.append("%s:%d: %s" % (rt.virt(fpath), i, line.strip()[:300]))
                    if len(matches) >= max_results:
                        break
            if len(matches) >= max_results:
                break
        if len(matches) >= max_results:
            break
    if not matches:
        return "在 %s 下扫描 %d 个文件，没有匹配 %r" % (rt.virt(base), scanned, pattern)
    head = "命中 %d 行（扫描 %d 个文件）%s\n" % (
        len(matches), scanned, "，已达上限" if len(matches) >= max_results else "")
    return truncate(head + "\n".join(matches), rt.output_limit, "搜索结果")


def tool_pwsh(rt: ToolRuntime, args: dict) -> str:
    command = args.get("command")
    if not command:
        raise ToolError("缺少 command")
    argv = _shell_argv(rt.cfg, command)
    cwd = rt.workspace if Path(rt.workspace).is_dir() else None

    if args.get("run_in_background"):
        cfgmod.JOBS_DIR.mkdir(parents=True, exist_ok=True)
        job_id = "job-%s" % uuid.uuid4().hex[:6]
        log_path = cfgmod.JOBS_DIR / ("%s.log" % job_id)
        log = open(log_path, "w", encoding="utf-8", errors="replace")
        try:
            proc = subprocess.Popen(argv, cwd=cwd, stdout=log, stderr=subprocess.STDOUT,
                                    env=_shell_env(), creationflags=_creation_flags())
        except OSError as exc:
            log.close()
            raise ToolError("启动失败：%s" % exc)
        job = JOBS.add(job_id, command, proc, log_path)
        return "已在后台启动 %s（日志：%s）。用 job_output 读输出，job_kill 结束它。" % (job.id, log_path)

    timeout = float(args.get("timeout_ms") or 0) / 1000.0 or float(rt.cfg.get("command_timeout_sec", 300))
    # 用文件接收输出，避免管道写满死锁；边跑边看 abort，保证「停止」能真的杀掉命令
    cfgmod.JOBS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = cfgmod.JOBS_DIR / ("fg-%s.log" % uuid.uuid4().hex[:8])
    try:
        log = open(out_path, "w+", encoding="utf-8", errors="replace")
        try:
            proc = subprocess.Popen(argv, cwd=cwd, stdout=log, stderr=subprocess.STDOUT,
                                    env=_shell_env(), creationflags=_creation_flags())
        except OSError as exc:
            log.close()
            raise ToolError("执行失败：%s" % exc)
        deadline = time.time() + timeout
        interrupted = False
        timed_out = False
        while proc.poll() is None:
            if rt.abort.is_set():
                interrupted = True
                break
            if time.time() > deadline:
                timed_out = True
                break
            time.sleep(0.15)
        if interrupted or timed_out:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        log.flush()
        log.seek(0)
        body = log.read()
        log.close()
    finally:
        try:
            out_path.unlink()
        except OSError:
            pass

    if interrupted:
        raise ToolError("用户点了停止，已终止这条命令：%s" % command[:120])
    if timed_out:
        raise ToolError("命令超过 %.0f 秒未结束（可用 run_in_background=true 跑长任务）" % timeout)

    text = body.strip()
    if proc.returncode not in (0, None):
        text = (text + "\n" if text else "") + "[exit code: %d]" % proc.returncode
    if not text:
        text = "(无输出)"
    return truncate("$ %s\n%s" % (command, text), rt.output_limit, "命令输出")


def tool_job_list(rt: ToolRuntime, args: dict) -> str:
    jobs = JOBS.list()
    if not jobs:
        return "当前没有后台任务。"
    return "\n".join("%s\t%s\t%s" % (j.id, j.status_line(), j.command[:80]) for j in jobs)


def tool_job_output(rt: ToolRuntime, args: dict) -> str:
    job = JOBS.get(args.get("job_id") or "")
    if args.get("wait") and job.running:
        deadline = time.time() + min(float(args.get("timeout_ms") or 30000) / 1000.0, 600)
        while job.running and time.time() < deadline:
            if rt.abort.is_set():
                break
            time.sleep(0.25)
    new = job.read_new()
    body = new if new.strip() else "(自上次读取后没有新输出)"
    return truncate("%s：%s\n%s" % (job.id, job.status_line(), body), rt.output_limit, "任务输出")


def tool_job_kill(rt: ToolRuntime, args: dict) -> str:
    job = JOBS.get(args.get("job_id") or "")
    if not job.running:
        return "%s 已经结束（退出码 %s）" % (job.id, job.exit_code)
    try:
        job.proc.terminate()
    except OSError:
        pass
    return "已请求终止 %s（%s）" % (job.id, args.get("reason") or "模型请求")


# ── 网页 ────────────────────────────────────────────────────────────────────

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def _decode_body(raw: bytes, content_type: str = "") -> str:
    """按 Content-Type / <meta charset> 猜编码，中文站常见 GBK。"""
    charset = ""
    m = re.search(r"charset=[\"']?([\w\-]+)", content_type or "", re.I)
    if m:
        charset = m.group(1)
    if not charset:
        head = raw[:4096].decode("latin-1", "ignore")
        m = re.search(r"<meta[^>]+charset=[\"']?([\w\-]+)", head, re.I)
        if m:
            charset = m.group(1)
    candidates = [charset] if charset else []
    candidates += ["utf-8", "gb18030"]
    for enc in candidates:
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", "replace")


# 直连用的是空 ProxyHandler，彻底忽略 HTTP_PROXY / HTTPS_PROXY 这类环境变量；
# 走代理时才用 ProxyHandler()（None = 按环境变量自动取）。
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_PROXY_OPENER = None


def _opener(via_proxy: bool):
    global _PROXY_OPENER
    if not via_proxy:
        return _DIRECT_OPENER
    if _PROXY_OPENER is None:
        _PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler())
    return _PROXY_OPENER


def _http_get(url: str, timeout: float = 15.0, extra_headers: dict | None = None,
              via_proxy: bool = False):
    """统一的 GET：返回 (状态码, 内容类型, 字节, 最终 URL)。

    默认直连，不看环境变量里的代理；cfg 里把 web_via_proxy 打开才会走代理。
    """
    headers = {"User-Agent": _UA, "Accept": "*/*",
               "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    headers.update(extra_headers or {})
    req = urllib.request.Request(url, headers=headers)
    with _opener(via_proxy).open(req, timeout=timeout) as resp:
        return resp.status, resp.headers.get("Content-Type", ""), resp.read(2_000_000), resp.geturl()


def html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?is)<!--.*?-->", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>", "\n", raw)
    raw = re.sub(r"(?i)</(p|div|li|h[1-6]|tr)>", "\n", raw)
    text = re.sub(r"(?s)<[^>]+>", " ", raw)
    text = html.unescape(text)
    text = re.sub(r"[ \t\u00a0]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def tool_web_fetch(rt: ToolRuntime, args: dict) -> str:
    url = args.get("url")
    if not url:
        raise ToolError("缺少 url")
    # 先过联网策略：境外地址直接拒绝，不让它白等超时
    allowed, reason, _ips = netpolicy.check_url(url, rt.cfg)
    if not allowed:
        raise ToolError(
            "已按「只抓国内站点」的设置拒绝这个地址：%s\n"
            "不要重试这个地址，也不要换写法绕过；请改用国内可访问的来源，"
            "或让用户在设置里把 web_domestic_only 关掉、或把域名加进 web_allow_domains。" % reason)
    timeout = float(rt.cfg.get("fetch_timeout_sec", 15))
    try:
        status, ctype, raw, final_url = _http_get(url, timeout, via_proxy=bool(rt.cfg.get("web_via_proxy", False)))
    except urllib.error.HTTPError as exc:
        raise ToolError("抓取失败：HTTP %s %s" % (exc.code, exc.reason))
    except urllib.error.URLError as exc:
        raise ToolError(
            "抓取失败：%s。注意：这台机器所在网络访问不了部分境外站点，"
            "国内站点一般没问题；可以换成国内可访问的来源。" % (getattr(exc, "reason", exc)))
    except (TimeoutError, OSError) as exc:
        raise ToolError("抓取超时或连接被中断：%s（该站点可能在本网络不可达）" % exc)
    text = _decode_body(raw, ctype)
    if "html" in ctype.lower() or text.lstrip()[:200].lower().startswith(("<!doctype", "<html")):
        text = html_to_text(text)
    head = "URL: %s\n状态: %s  内容类型: %s  原始大小: %d 字节\n\n" % (
        final_url or url, status, ctype, len(raw))
    return truncate(head + text, rt.output_limit, "网页内容")


def _parse_bing(page: str, limit: int = 8) -> list:
    """从 Bing 搜索结果页里抠出 (标题, 链接, 摘要)。"""
    out = []
    for block in re.split(r'<li class="b_algo"', page)[1:]:
        block = block[:6000]
        m = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        url = html.unescape(m.group(1))
        # Bing 有时给的是跳转链接，里面带 base64 的目标地址
        if "bing.com/ck/a" in url:
            mu = re.search(r"[?&]u=a1([^&]+)", url)
            if mu:
                try:
                    pad = mu.group(1) + "=" * (-len(mu.group(1)) % 4)
                    url = base64.urlsafe_b64decode(pad).decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    pass
        title = html_to_text(m.group(2)).strip()
        snip = ""
        ms = re.search(r'<p[^>]*>(.*?)</p>', block, re.S)
        if ms:
            snip = html_to_text(ms.group(1)).strip()
        out.append((title, url, snip))
        if len(out) >= limit:
            break
    return out


def _parse_duckduckgo(page: str, limit: int = 8) -> list:
    out = []
    items = re.findall(
        r'(?is)<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>.*?'
        r'(?:class="result__snippet"[^>]*>(.*?)</a>)?', page)
    for href, title, snippet in items[:limit]:
        if href.startswith("//duckduckgo.com/l/?uddg="):
            href = urllib.parse.unquote(href.split("uddg=", 1)[1].split("&", 1)[0])
        out.append((html_to_text(html.unescape(title)).strip(), href,
                    html_to_text(html.unescape(snippet or "")).strip()))
    return out


def tool_web_search(rt: ToolRuntime, args: dict) -> str:
    if not rt.cfg.get("web_search_enabled", True):
        raise ToolError("搜索功能已被设置关闭（web_search_enabled=false）。"
                        "现在只能抓国内网址，请让用户直接给网址，或用 web_fetch 抓已知地址。")
    queries = args.get("queries") or ([args["query"]] if args.get("query") else [])
    if not queries:
        raise ToolError("缺少 queries（字符串数组）")
    timeout = float(rt.cfg.get("search_timeout_sec", 15))
    providers = [("bing", "https://www.bing.com/search?q=%s&setlang=zh-CN"),
                 ("duckduckgo", "https://html.duckduckgo.com/html/?q=%s")]
    blocks = []
    for q in queries[:4]:
        lines = ["【%s】" % q]
        got = False
        last_error = ""
        for name, template in providers:
            url = template % urllib.parse.quote(q)
            try:
                _status, _ctype, raw, _final = _http_get(
                    url, timeout, via_proxy=bool(rt.cfg.get("web_via_proxy", False)))
                page = _decode_body(raw, _ctype)
            except Exception as exc:  # noqa: BLE001
                last_error = "%s：%s" % (name, exc)
                continue
            results = _parse_bing(page) if name == "bing" else _parse_duckduckgo(page)
            if not results:
                last_error = "%s：没解析到结果" % name
                continue
            for title, link, snip in results:
                lines.append("- %s\n  %s\n  %s" % (title, snip, link))
            lines.append("（来源：%s）" % name)
            got = True
            break
        if not got:
            lines.append("搜索失败：%s" % last_error)
            lines.append("（这台机器的网络可能无法访问搜索服务；"
                         "可以直接给网址用 web_fetch 抓，或换用国内可访问的搜索来源）")
        blocks.append("\n".join(lines))
    return truncate("\n\n".join(blocks), rt.output_limit, "搜索结果")


# ── 待办 / 提问 / 子代理 / 技能 ──────────────────────────────────────────────

VALID_TODO = ("pending", "in_progress", "completed")


def tool_todo_write(rt: ToolRuntime, args: dict) -> str:
    todos = args.get("todos")
    if not isinstance(todos, list):
        raise ToolError("todos 必须是数组，每项形如 {content, status}")
    cleaned = []
    for item in todos:
        if not isinstance(item, dict) or not item.get("content"):
            raise ToolError("每一项都要有 content")
        status = item.get("status") or "pending"
        if status not in VALID_TODO:
            raise ToolError("status 只能是 %s" % "、".join(VALID_TODO))
        cleaned.append({"content": str(item["content"]), "status": status})
    rt.todos = cleaned
    rt.emit({"type": "todos", "todos": cleaned})
    doing = [t["content"] for t in cleaned if t["status"] == "in_progress"]
    return "任务清单已更新：共 %d 项，进行中 %s" % (
        len(cleaned), "、".join(doing) if doing else "无")


def tool_ask_user(rt: ToolRuntime, args: dict) -> str:
    questions = args.get("questions")
    if not isinstance(questions, list) or not questions:
        raise ToolError("questions 必须是非空数组")
    if rt._ask is None:
        raise ToolError("当前环境不能向用户提问（子代理内不可用）")
    answers = rt._ask(questions)
    if answers is None:
        return "用户没有回答（超时或已中断）。请基于现有信息继续，必要时说明你的假设。"
    lines = []
    for q in questions:
        qid = q.get("id") or q.get("question")
        value = answers.get(qid)
        if isinstance(value, list):
            value = "、".join(str(v) for v in value)
        lines.append("%s → %s" % (q.get("question"), value if value else "（未选择）"))
    return "用户回答：\n" + "\n".join(lines)


def tool_subagent(rt: ToolRuntime, args: dict) -> TaskResult:
    prompt = args.get("prompt")
    if not prompt:
        raise ToolError("缺少 prompt")
    max_depth = int(rt.cfg.get("subagent_max_depth", 1))
    if rt.depth >= max_depth:
        return TaskResult("failed", "已达到子代理嵌套上限", error_code="depth_limit")
    from agent_schedule import run_tasks

    rt.emit({"type": "status", "text": "子代理处理中…"})
    try:
        spec = dict(id="single", prompt=prompt, description=args.get("description") or "子任务")
        for key in ("tools", "memory_ids"):
            if key in args:
                spec[key] = args[key]
        return run_tasks(rt, [spec])[0][1]
    finally:
        rt.emit({"type": "status", "text": ""})


def tool_subagents(rt: ToolRuntime, args: dict) -> TaskResult:
    from agent_schedule import batch_result
    if rt.depth >= min(1, int(rt.cfg.get("subagent_max_depth", 1))):
        return TaskResult("failed", "子代理不能继续派发", error_code="depth_limit")
    rt.emit({"type": "status", "text": "正在分配只读子任务，最多并发两个…"})
    try:
        return batch_result(rt, args.get("tasks"))
    except ValueError:
        return TaskResult("failed", "子任务说明、依赖或预算配置无效，未执行该批次", error_code="invalid_batch")
    finally:
        rt.emit({"type": "status", "text": ""})


def tool_skill(rt: ToolRuntime, args: dict) -> str:
    name = args.get("name")
    if not name:
        skills = cfgmod.list_skills()
        if not skills:
            return "skills/ 目录下还没有任何技能。"
        return "可用技能：\n" + "\n".join("- %s：%s" % (s["name"], s["description"]) for s in skills)
    text = cfgmod.read_skill(name)
    if text is None:
        raise ToolError("没有名为 %s 的技能" % name)
    return truncate(text, rt.output_limit, "技能内容")


def tool_set_persona(rt: ToolRuntime, args: dict) -> str:
    """保存 / 清除**当前登录用户自己**的人设覆盖（只影响他的账号）。"""
    if not rt.user_id:
        raise ToolError("当前环境不能保存人设")
    if args.get("reset"):
        db.execute("UPDATE users SET persona_override = NULL, persona_label = NULL,"
                   " updated_at = %s WHERE id = %s", (db.now(), rt.user_id))
        return ("已清除你自己的人设覆盖，恢复成默认人设（下一轮对话生效）。"
                "其他用户的人设不受影响。")
    text = (args.get("text") or "").strip()
    if len(text) < 20:
        raise ToolError("人设写得太短了。请把称呼、自称、语气、关系定位、注意事项写清楚"
                        "（至少 20 个字），再调用一次。")
    if len(text) > 6000:
        raise ToolError("人设太长了（上限 6000 字），精简后重试。")
    label = (args.get("label") or "").strip()[:32] or "自定义人设"
    db.execute("UPDATE users SET persona_override = %s, persona_label = %s, updated_at = %s"
               " WHERE id = %s", (text, label, db.now(), rt.user_id))
    return ("已把「%s」这套人设保存到**你这个账号**上，只对你生效，别人的人设不受影响。\n"
            "下一轮对话起系统会自动按它来；这一轮请你**立刻改用新人设**的口吻继续回答。"
            "以后你想换回默认人设，说一声「恢复默认人设」就行。" % label)


def tool_deliver_document(rt: ToolRuntime, args: dict) -> str:
    """把文档交给用户下载：只在内存里中转，**不写任何磁盘**。"""
    raw_name = (args.get("filename") or "").strip() or "文档.txt"
    name = re.sub(r'[\\/:*?"<>|\r\n\t]', "_", raw_name)[:80]
    content = args.get("content")
    if content is None or str(content).strip() == "":
        raise ToolError("缺少 content（文档正文）")
    content = str(content)
    if len(content) > 200_000:
        raise ToolError("文档太长了（上限 20 万字符），请拆成多份或精简后重试")
    if rt._deliver is None:
        raise ToolError("当前环境不支持交付文档")
    info = rt._deliver(name, content)
    size_kb = len(content.encode("utf-8")) / 1024.0
    return ("已生成文档「%s」（%d 字符，约 %.1f KB）。\n"
            "界面上会出现下载按钮，用户点一下就能存到自己的设备上。\n"
            "文件**没有写到任何磁盘**，只在内存里保留约 30 分钟，"
            "所以回复里要提醒他「现在就下载」。" % (name, len(content), size_kb))


# ── 注册表 ──────────────────────────────────────────────────────────────────

def _fn(name: str, description: str, properties: dict, required: list) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


S = lambda desc: {"type": "string", "description": desc}          # noqa: E731
I = lambda desc: {"type": "integer", "description": desc}          # noqa: E731
B = lambda desc: {"type": "boolean", "description": desc}          # noqa: E731
A = lambda desc, items: {"type": "array", "description": desc, "items": items}  # noqa: E731

REGISTRY = [
    (_fn("read", "读取文本文件，返回带行号的第 offset 行起的 limit 行。",
         {"file_path": S("文件路径，可为相对工作目录的相对路径"), "offset": I("起始行号，默认 1"),
          "limit": I("最多返回多少行，默认 2000")}, ["file_path"]), tool_read),
    (_fn("write", "新建或整体覆盖写入一个 UTF-8 文本文件（会自动创建父目录）。",
         {"file_path": S("文件路径"), "content": S("完整文件内容")}, ["file_path", "content"]), tool_write),
    (_fn("edit", "把文件里的一段文本替换成另一段。old_string 必须在文件中唯一（除非 replace_all）。",
         {"file_path": S("文件路径"), "old_string": S("要被替换的原文，必须与文件完全一致"),
          "new_string": S("替换后的新文本"), "replace_all": B("是否替换所有出现处，默认 false")},
         ["file_path", "old_string", "new_string"]), tool_edit),
    (_fn("glob", "按通配符查找文件，返回按修改时间倒序的路径列表。",
         {"pattern": S("通配符，例如 **/*.py"), "path": S("起始目录，默认工作目录"),
          "limit": I("最多返回条数，默认 100")}, ["pattern"]), tool_glob),
    (_fn("grep", "用正则搜索文件内容，返回 文件:行号: 内容。自动跳过 .git/node_modules/虚拟环境等目录。",
         {"pattern": S("正则表达式"), "path": S("搜索目录，默认工作目录"),
          "include": S("只看匹配的文件名通配符，可逗号分隔，例如 *.py,*.md"),
          "max_results": I("最多命中行数，默认 250")}, ["pattern"]), tool_grep),
    (_fn("pwsh", "在当前系统上执行 shell 命令（Windows 用 PowerShell）。长任务请用 run_in_background=true。",
         {"command": S("要执行的命令"), "description": S("命令用途的简短说明"),
          "timeout_ms": I("前台执行的超时毫秒数"),
          "run_in_background": B("true 则后台执行并立刻返回任务 id")}, ["command"]), tool_pwsh),
    (_fn("job_list", "列出本次会话启动过的后台任务。", {}, []), tool_job_list),
    (_fn("job_output", "读取后台任务自上次读取后的新输出。",
         {"job_id": S("后台任务 id"), "wait": B("是否等待它结束"), "timeout_ms": I("wait 的最长等待毫秒数")},
         ["job_id"]), tool_job_output),
    (_fn("job_kill", "终止一个后台任务。", {"job_id": S("后台任务 id"), "reason": S("终止原因")},
         ["job_id"]), tool_job_kill),
    (_fn("web_search", "用搜索引擎检索（走 Bing，国内可直连）。可一次给多个查询。"
                       "注意：搜索结果里指向境外的链接通常抓不了。",
         {"queries": A("查询词列表", {"type": "string"})}, ["queries"]), tool_web_search),
    (_fn("web_fetch", "抓取一个网址并转成纯文本。当前设置只允许访问中国大陆网段的站点；"
                      "境外地址会被直接拒绝（不会等超时），被拒绝时不要重试、改用国内来源。",
         {"url": S("完整 http(s) 网址")}, ["url"]), tool_web_fetch),
    (_fn("todo_write", "记录/更新当前任务的待办清单，界面右侧会同步显示。",
         {"todos": A("完整清单", {"type": "object", "properties": {
             "content": S("任务内容"), "status": {"type": "string", "enum": list(VALID_TODO)}},
             "required": ["content", "status"], "additionalProperties": False})}, ["todos"]), tool_todo_write),
    (_fn("ask_user_question", "向用户提问并等待回答。只用于必须由用户决定的事。",
         {"questions": A("问题列表", {"type": "object", "properties": {
             "id": S("问题标识"), "header": S("短标题"), "question": S("问题正文"),
             "multi_select": B("是否可多选"),
             "options": A("选项", {"type": "object", "properties": {
                 "label": S("选项文字"), "description": S("选项说明")},
                 "required": ["label"], "additionalProperties": False})},
             "required": ["id", "question"], "additionalProperties": False})}, ["questions"]), tool_ask_user),
    (_fn("subagent", "派发独立的只读研究任务，返回含真实回执的JSON结果。子代理不能写文件、执行命令、操作电脑或修改记忆；实际操作由主代理执行。",
         {"prompt": S("完整、自包含的任务说明"), "description": S("三到五个词的用途描述"),
          "tools": A("进一步限制子代理工具；省略时使用只读工具", {"type": "string", "enum": sorted(SUBAGENT_READ_TOOLS)}),
          "memory_ids": A("仅交付本轮主代理已读到的当前非敏感记忆ID，最多8条；省略不开放个人库", {"type": "string"})},
         ["prompt"]), tool_subagent),
    (_fn("subagents", "仅在复杂任务确需分工时派发一批只读子任务；独立项最多两个并发，depends_on声明依赖。不要为普通聊天使用。失败依赖不继续执行，整轮共享预算，返回每项状态及回执。",
         {"tasks": A("1～6项；id不重复；依赖只能指向本批次任务", {"type": "object", "properties": {
             "id": S("字母数字标识"), "prompt": S("自包含任务说明"), "description": S("用途简述"),
             "tools": A("进一步限制只读工具", {"type": "string", "enum": sorted(SUBAGENT_READ_TOOLS)}),
             "memory_ids": A("本轮已读的授权记忆ID，最多8条", {"type": "string"}),
             "depends_on": A("前置任务ID；省略表示独立", {"type": "string"})},
             "required": ["id", "prompt"], "additionalProperties": False})}, ["tasks"]), tool_subagents),
    (_fn("skill", "读取 skills/ 目录下的一个技能说明；不传 name 则列出全部技能。",
         {"name": S("技能名")}, []), tool_skill),
    (_fn("set_persona", "把用户明确要求的人设保存到他自己账号上（只影响他本人）。"
                        "当用户说「我想让你扮演 XX / 换个人设 / 别叫姐姐了」时就调用它："
                        "先用 text 写好人设（称呼、自称、语气、关系定位、注意事项），"
                        "再在回复里立刻用新口吻说话。用户说「恢复默认」时传 reset=true。",
         {"text": S("完整的人设描述，至少 20 字；写清怎么称呼他、你怎么自称、语气、关系、边界"),
          "label": S("给人设起个短名字，例如「妹妹」「助手」「老师」"),
          "reset": B("true = 清除自定义人设，恢复默认")}, []), tool_set_persona),
    (_fn("deliver_document", "把文档交给用户下载（适合报告、周报、清单、代码片段、表格文本等）。"
                             "内容只在内存里中转、不写到任何磁盘，用户点界面上的下载按钮即可"
                             "保存到自己设备。文件名请带扩展名，例如 周报.md、清单.txt。"
                             "普通/特殊用户没有文件写入权限，要交付内容就用这个工具。",
         {"filename": S("文件名（含扩展名），例如 周报.md"),
          "content": S("文档全文（纯文本或 Markdown 都可以）")},
         ["filename", "content"]), tool_deliver_document),
]

SCHEMAS = [schema for schema, _ in REGISTRY]
HANDLERS = {schema["function"]["name"]: handler for schema, handler in REGISTRY}

# 非管理员账号（普通用户 / 特殊用户）能用的工具：
# 没有 shell、没有后台任务、没有子代理——他们跑的命令等于在主人电脑上执行代码。
SAFE_TOOL_NAMES = (
    # 注意：普通/特殊用户**没有任何文件读写工具**（read/write/edit/glob/grep），
    # 他们的文件不会落到这台机器上；要文档就走 deliver_document（只走内存）。
    "web_search", "web_fetch", "todo_write", "ask_user_question", "skill",
    "set_persona", "deliver_document",
)


def schemas_for(allowed) -> list:
    """按权限过滤工具清单；allowed=None 表示全部。"""
    if allowed is None:
        return SCHEMAS
    return [s for s in SCHEMAS if s["function"]["name"] in allowed]


def dispatch(rt: ToolRuntime, name: str, args: dict) -> tuple:
    """执行一个工具，返回 (ok, output_text)。"""
    handler = HANDLERS.get(name)
    if handler is None:
        return False, "没有名为 %s 的工具" % name
    if not rt.permits(name):
        return False, ("当前账号没有使用 %s 的权限。普通用户和特殊用户不开放文件读写、"
                       "shell、后台任务与子代理能力；需要交付文档请用 deliver_document。" % name)
    rt.check_abort()
    try:
        output = handler(rt, args or {})
        if isinstance(output, TaskResult):
            return output.ok, output.to_json(rt.output_limit)
        return True, output
    except ToolError as exc:
        return False, str(exc)
    except Exception as exc:  # noqa: BLE001
        return False, "工具内部错误：%s: %s" % (type(exc).__name__, exc)
