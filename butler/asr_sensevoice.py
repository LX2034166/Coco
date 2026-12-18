"""SenseVoiceSmall 本地语音识别（sherpa-onnx）。

用途：替代/优先于 faster-whisper-medium 做中文短指令听写。
- 模型：sensevoice-small-int8-2024-07-17（model.int8.onnx + tokens.txt）
- 输入：16 kHz 单声道 float32，范围 [-1, 1]
- 特点：非自回归，CPU 上通常 0.1 秒级；支持中/英/日/韩/粤，自带标点（use_itn）

模型目录按以下顺序查找，第一个存在的生效：
1. config.json 的 voice.sensevoice_dir
2. models/sensevoice-small-int8-2024-07-17
3. 本机 Coopanian 已下载的位置（用户指定，避免重复下载）

只读模型，不复制、不修改。
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from .logsetup import get_logger
from .paths import ROOT

log = get_logger("asr")

MODEL_NAME = "sensevoice-small-int8-2024-07-17"
KNOWN_DIRS = (
    ROOT / "models" / MODEL_NAME,
)

_lock = threading.Lock()
_recognizer = None


def _voice_cfg() -> dict:
    try:
        data = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        return data.get("voice") or {}
    except (OSError, ValueError):
        return {}


def model_files(folder: Path) -> tuple[Path, Path] | None:
    """返回 (onnx, tokens)；目录不完整时返回 None。"""
    tokens = folder / "tokens.txt"
    for name in ("model.int8.onnx", "model.onnx"):
        onnx = folder / name
        if onnx.is_file() and tokens.is_file():
            return onnx, tokens
    return None


def model_dir() -> Path | None:
    """找到第一个完整的模型目录。"""
    candidates: list[Path] = []
    configured = str(_voice_cfg().get("sensevoice_dir") or "").strip()
    if configured:
        candidates.append(Path(configured))
    candidates.append(ROOT / "models" / MODEL_NAME)
    candidates.extend(KNOWN_DIRS)
    for folder in candidates:
        try:
            if model_files(folder):
                return folder
        except OSError:
            continue
    return None


def ready() -> bool:
    try:
        import sherpa_onnx  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return model_dir() is not None


def detail() -> str:
    folder = model_dir()
    if folder is None:
        return "未找到模型"
    files = model_files(folder)
    if not files:
        return "模型文件不完整"
    size = files[0].stat().st_size / (1024 * 1024)
    return "%s（%.0f MB）" % (folder.name, size)


def _language() -> str:
    return str(_voice_cfg().get("sensevoice_language") or "zh").lower()


def _threads() -> int:
    try:
        value = int(_voice_cfg().get("sensevoice_threads", 2) or 2)
    except (TypeError, ValueError):
        value = 2
    return max(1, min(value, 8))


def recognizer():
    """懒加载单例；模型只读一遍（int8 约 240 MB，1~2 秒）。"""
    global _recognizer
    if _recognizer is not None:
        return _recognizer
    with _lock:
        if _recognizer is not None:
            return _recognizer
        folder = model_dir()
        files = model_files(folder) if folder else None
        if not files:
            raise RuntimeError("没有找到 SenseVoice 模型文件")
        import sherpa_onnx

        onnx, tokens = files
        log.info("语音：加载 SenseVoice（%s，language=%s）", folder.name, _language())
        _recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(onnx), tokens=str(tokens), num_threads=_threads(),
            use_itn=True, language=_language(), debug=False, provider="cpu",
        )
        return _recognizer


def _to_16k(audio, sample_rate: int):
    import numpy as np

    data = np.asarray(audio, dtype=np.float32)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sample_rate != 16000 and data.size:
        count = int(len(data) * 16000 / sample_rate)
        data = np.interp(np.linspace(0, len(data) - 1, count),
                         np.arange(len(data)), data).astype(np.float32)
    return data


def recognize(audio, sample_rate: int = 16000) -> str:
    """识别一段音频，返回文本；没有模型时抛 RuntimeError。"""
    import numpy as np

    data = _to_16k(audio, sample_rate)
    if not data.size:
        return ""
    # 纯数字静音会被模型幻觉成“没。”“嗯。”之类的短词，直接挡掉
    if float(np.max(np.abs(data))) < 1e-4:
        return ""
    rec = recognizer()
    stream = rec.create_stream()
    stream.accept_waveform(16000, data)
    rec.decode_stream(stream)
    text = (stream.result.text or "").strip()
    log.info("语音：SenseVoice 识别 %d 字", len(text))
    return text
