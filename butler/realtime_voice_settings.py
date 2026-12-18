"""实时语音配置：凭据仅留在 settings.json，调用方不得记录私有配置。"""
from urllib.parse import urlsplit

from .preferences import SETTINGS_LOCK, read_settings, update_settings


DEFAULTS = {
    "backend": "local", "local_model": "qwen3-tts-0.6b",
    "cloud_provider": "bailian", "cloud_model": "qwen3-tts-flash-realtime",
    "cloud_asr_model": "qwen3-asr-flash-realtime",
    "cloud_url": "",
    "voice": "Cherry", "local_voice": "Vivian", "review": "follow", "silence_seconds": 1.2,
    "audio_mode": "headphones", "gpt_voice": "",
}
SECRET_FIELD = "api_key"


def use_existing_review(is_voice_turn, settings):
    """仅明确标记的本机语音轮次允许启用快速模式。"""
    if not is_voice_turn or not isinstance(settings, dict):
        return True
    return settings.get("review") != "fast"


def _validate(data):
    if not isinstance(data, dict) or set(data) - (set(DEFAULTS) | {SECRET_FIELD}):
        raise ValueError("实时语音设置字段无效")
    value = dict(DEFAULTS, **data)
    if value["backend"] not in ("local", "cloud"):
        raise ValueError("请选择本地或云端语音")
    if value["local_model"] not in ("qwen3-tts-0.6b", "gpt-sovits"):
        raise ValueError("本地语音模型无效")
    if value["cloud_provider"] != "bailian":
        raise ValueError("当前仅支持阿里百炼适配器")
    if value["review"] not in ("follow", "fast"):
        raise ValueError("语音自检模式无效")
    if value["audio_mode"] not in ("headphones", "speakers"):
        raise ValueError("请选择耳机或外放")
    for key, limit in (("cloud_model", 120), ("cloud_asr_model", 120), ("voice", 120), ("local_voice", 120), ("gpt_voice", 120), ("api_key", 2048)):
        if key in value and (not isinstance(value[key], str) or len(value[key]) > limit or "\n" in value[key] or "\r" in value[key]):
            raise ValueError("语音设置字段无效")
    if not value["cloud_model"].strip() or not value["cloud_asr_model"].strip():
        raise ValueError("请填写云端模型名称")
    if not isinstance(value["cloud_url"], str):
        raise ValueError("云端实时语音地址无效")
    if value["cloud_url"]:
        parsed = urlsplit(value["cloud_url"])
        if parsed.scheme != "wss" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("云端地址须为不含凭据和查询参数的 WSS 地址")
    if type(value["silence_seconds"]) not in (float, int) or not .5 <= value["silence_seconds"] <= 5:
        raise ValueError("等待说完的静音时间需为 0.5～5 秒")
    return value


def load(path):
    """私有配置可能包含凭据，只能供实际连接使用。"""
    return _validate(read_settings(path).get("realtime_voice", {}))


def public(path):
    value = load(path)
    value["has_api_key"] = bool(value.pop(SECRET_FIELD, ""))
    return value


def save(path, changes, *, api_key=None):
    if not isinstance(changes, dict) or set(changes) - set(DEFAULTS):
        raise ValueError("实时语音设置字段无效")
    with SETTINGS_LOCK:
        existing = load(path)
        if api_key is None and existing.get(SECRET_FIELD):
            for field, value in changes.items():
                if ("url" in field or "endpoint" in field) and value != existing.get(field):
                    raise ValueError("更换语音接口地址时请重新填写 API Key")
        existing.update(changes)
        if api_key is not None:
            existing[SECRET_FIELD] = api_key
        clean = _validate(existing)
        update_settings({"realtime_voice": clean}, path)
    return public(path)
