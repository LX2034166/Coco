"""配置与人设装载。

常规配置在 core/config.json 中，模型连接由项目根目录 settings.json 管理。
persona.md 每轮对话开始时重新读取，所以你改完不用重启程序。
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
PERSONA_PATH = BASE_DIR / "persona.md"
SKILLS_DIR = BASE_DIR / "skills"
DATA_DIR = BASE_DIR / "data"
SESSIONS_DIR = DATA_DIR / "sessions"
JOBS_DIR = DATA_DIR / "jobs"
STATIC_DIR = BASE_DIR / "static"

DEFAULT_CONFIG = {
    "app_name": "私人助手",
    "backend": "deepseek",
    "base_url": "",
    "model": "",
    "api_key": "",
    "workspace": str(BASE_DIR.parent / "workspace"),
    "temperature": 0.3,
    "max_steps": 40,
    "host": "127.0.0.1",
    "port": 8765,
    "file_access": "workspace",
    "shell": "none",
    "command_timeout_sec": 300,
    "max_tool_output_chars": 30000,
    "context_char_budget": 400000,   # 超过后自动裁剪较早的工具输出
    "keep_recent_messages": 24,
    "subagent_max_depth": 1,
    "request_timeout_sec": 300,
    "fetch_timeout_sec": 15,         # web_fetch 单次抓取超时（境外站点常直接超时）
    "web_via_proxy": False,          # 抓网页/搜索是否走环境变量里的代理；默认直连
    "search_timeout_sec": 15,        # web_search 单次搜索超时
    "web_domestic_only": True,       # 只允许访问中国大陆网段的站点（境外地址直接拒绝，不等超时）
    "web_allow_domains": [],         # 例外放行的域名后缀，例如 ["mysite.com"]
    "web_block_domains": [],         # 明确禁止的域名后缀
    "web_search_enabled": True,      # 关掉后只剩 web_fetch，且只能抓国内网址
    "cn_ip_list_ttl_days": 30,       # 中国 IP 段清单多久更新一次
    "tools_enabled": True,           # false = 纯聊天，不给模型任何工具（小模型适用）
    "public_mode": False,            # true = 已暴露公网：Cookie 加 Secure、信任 X-Forwarded-*
}

_lock = threading.Lock()

DEFAULT_PERSONA = """# 我的私人助手

（这里是空壳。请把下面替换成你自己写的人设，改完保存即可，下一轮对话生效。）

## 身份
- 名字：
- 你是谁：

## 说话方式
- 语言：
- 语气：
- 回答长度：

## 称呼
- 你怎么称呼我：

## 行为准则
- 必须：
- 禁止：

## 我的一贯偏好
- 技术栈：
- 常用目录：
"""


def _ensure_dirs() -> None:
    for d in (SKILLS_DIR, SESSIONS_DIR, JOBS_DIR, STATIC_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_config() -> dict:
    """读取 config.json，缺失字段用默认值补齐（不写回）。"""
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update({k: v for k, v in raw.items() if k != "api_key" and v is not None})
        except (OSError, ValueError):
            pass
    return cfg


def save_config(patch: dict) -> dict:
    """把 patch 合并进 config.json 并写盘，返回合并后的完整配置。"""
    with _lock:
        cfg = load_config()
        for k, v in patch.items():
            if k in DEFAULT_CONFIG and k != "api_key" and v is not None:
                cfg[k] = v
        CONFIG_PATH.write_text(
            json.dumps({k: v for k, v in cfg.items() if k != "api_key"}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return cfg


def load_persona() -> str:
    try:
        return PERSONA_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""


def strip_comments(text: str) -> str:
    """去掉 <!-- --> 注释：人设文件是给你写笔记用的，注释不该进提示词。"""
    return re.sub(r"(?s)<!--.*?-->", "", text or "")


def persona_for_prompt() -> str:
    """真正拼进系统提示词的人设正文。"""
    return strip_comments(load_persona()).strip()


def save_persona(text: str) -> None:
    with _lock:
        PERSONA_PATH.write_text(text, encoding="utf-8")


def persona_name(text: str) -> str:
    """从人设里取一个显示名：优先 '名字：xxx'，否则第一个 # 标题，否则默认。"""
    text = strip_comments(text)
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("名字：") or s.startswith("名字:"):
            name = s.split("：", 1)[-1].split(":", 1)[-1].strip()
            if name:
                return name
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()
    return DEFAULT_CONFIG["app_name"]


def list_skills() -> list:
    """扫描 skills/<name>/SKILL.md，解析 YAML front matter 的 name/description。"""
    out = []
    if not SKILLS_DIR.exists():
        return out
    for skill_md in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        name = skill_md.parent.name
        desc = ""
        try:
            head = skill_md.read_text(encoding="utf-8", errors="replace")[:1200]
            if head.startswith("---"):
                fm = head.split("---", 2)[1]
                for line in fm.splitlines():
                    if line.lower().startswith("name:"):
                        name = line.split(":", 1)[1].strip().strip('"\'') or name
                    elif line.lower().startswith("description:"):
                        desc = line.split(":", 1)[1].strip().strip('"\'')
        except OSError:
            continue
        out.append({"name": name, "description": desc, "path": str(skill_md)})
    return out


def read_skill(name: str):
    """按名字（或目录名）读取技能正文，找不到返回 None。"""
    if not SKILLS_DIR.exists():
        return None
    for skill_md in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        if skill_md.parent.name == name:
            return skill_md.read_text(encoding="utf-8", errors="replace")
    for skill in list_skills():
        if skill["name"] == name:
            return Path(skill["path"]).read_text(encoding="utf-8", errors="replace")
    return None


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


_ensure_dirs()
