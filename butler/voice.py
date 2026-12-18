"""语音输入输出。

两条链路：
- 首选：faster-whisper 识别 + edge-tts 合成（需要 pip 包和模型，装了才生效）
- 兜底：Windows 自带 System.Speech（零依赖，音色机械、识别一般）

对外只暴露 listen() / speak() / stop()，上层（overlay）不用关心用的哪条链路。
"""
from __future__ import annotations

import asyncio
import base64
import json
import re
import subprocess
import threading
import time
import uuid
import wave
from pathlib import Path

from .paths import DATA_DIR, ROOT

from . import asr_iflytek, asr_sensevoice
from .logsetup import get_logger

log = get_logger("voice")

CREATE_NO_WINDOW = 0x08000000
VOICE_DIR = DATA_DIR / "voice"
REMINDER_ALARM = ROOT / "assets" / "reminder-alarm.wav"
MODEL_DIR = ROOT / "models" / "faster-whisper-small"
MEDIUM_DIR = ROOT / "models" / "faster-whisper-medium"

SAMPLE_RATE = 16000

_lock = threading.Lock()
_play_lock = threading.Lock()   # 同一时刻只允许一段播报
_model = None                  # faster-whisper 单例，加载一次要几秒
_last_output_device = None     # 只用于记录输出设备变化，便于排查“变干”


def voice_config() -> dict:
    """config.json 里的 voice 段。"""
    try:
        data = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        return data.get("voice") or {}
    except (OSError, ValueError):
        return {}


def asr_mode() -> str:
    """auto = 有讯飞配置就用讯飞，失败退回 whisper；也可强制 iflytek / whisper。"""
    return str(voice_config().get("asr") or "auto").lower()


def iflytek_cfg() -> dict:
    return voice_config().get("iflytek") or {}


def _preferred() -> str:
    """读 config.json 的 voice.model：auto / small / medium。"""
    return str(voice_config().get("model") or "auto").lower()


def active_model_dir() -> Path:
    """按配置选模型：auto=有 medium 就用 medium；也可强制 small / medium。

    懒加载：只有第一次识别才把模型读进内存。
    """
    medium = MEDIUM_DIR / "model.bin"
    has_medium = medium.exists() and medium.stat().st_size > 1_000_000_000
    want = _preferred()
    if want == "small":
        return MODEL_DIR
    if want == "medium" and has_medium:
        return MEDIUM_DIR
    return MEDIUM_DIR if has_medium else MODEL_DIR


# ── 引擎可用性 ──────────────────────────────────────────────────────────────

def whisper_ready() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    model_file = active_model_dir() / "model.bin"
    # 下载到一半的文件不能当成品用，否则加载会报奇怪的错
    return model_file.exists() and model_file.stat().st_size > 100 * 1024 * 1024


def edge_ready() -> bool:
    try:
        import edge_tts  # noqa: F401
        import av        # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def sapi_ready() -> bool:
    try:
        code, _out, _err = _powershell(
            "Add-Type -AssemblyName System.Speech; "
            "[System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers().Count",
            timeout=20)
        return code == 0
    except Exception:  # noqa: BLE001
        return False


def status() -> dict:
    return {"whisper": whisper_ready(), "edge_tts": edge_ready(),
            "sapi": sapi_ready(), "sensevoice": sensevoice_ready(),
            "iflytek": asr_iflytek.ready(iflytek_cfg())}


def sensevoice_ready() -> bool:
    return asr_sensevoice.ready()


def sensevoice_detail() -> str:
    return asr_sensevoice.detail()


# ── PowerShell 辅助（SAPI 兜底用） ──────────────────────────────────────────

def _powershell(script: str, timeout: float = 60.0):
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW,
    )
    out = (proc.stdout or b"").decode("utf-8", "replace").strip()
    err = (proc.stderr or b"").decode("utf-8", "replace").strip()
    return proc.returncode, out, err


_SYNTH = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('%B64%'))
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
if ('%VOICE%' -ne '') { try { $s.SelectVoice('%VOICE%') } catch { } }
$s.Rate = %RATE%
$s.SetOutputToWaveFile('%OUT%')
$s.Speak($text)
Write-Output ('voice=' + $s.Voice.Name)
$s.Dispose()
"""

_REC_MIC = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$c = [System.Globalization.CultureInfo]::GetCultureInfo('zh-CN')
$r = New-Object System.Speech.Recognition.SpeechRecognitionEngine $c
$r.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
$r.SetInputToDefaultAudioDevice()
$res = $r.Recognize([TimeSpan]::FromSeconds(%SECONDS%))
if ($res) { Write-Output $res.Text }
$r.Dispose()
"""

_REC_FILE = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
Add-Type -AssemblyName System.Speech
$c = [System.Globalization.CultureInfo]::GetCultureInfo('zh-CN')
$r = New-Object System.Speech.Recognition.SpeechRecognitionEngine $c
$r.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar))
$r.SetInputToWaveFile('%WAV%')
$res = $r.Recognize([TimeSpan]::FromSeconds(%TIMEOUT%))
if ($res) { Write-Output $res.Text }
$r.Dispose()
"""


# ── 合成：edge-tts 优先，SAPI 兜底 ──────────────────────────────────────────

def _edge_proxy() -> str:
    """edge-tts 的合成服务器在国内直连会超时，走本地代理才通。

    顺序：config.json 的 voice.proxy → 环境变量 HTTPS_PROXY / HTTP_PROXY → 空（不代理）。
    """
    import os

    cfg = voice_config().get("proxy")
    if cfg:
        return str(cfg)
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        value = os.environ.get(key)
        if value:
            return value
    return ""


# 线路偏好：直连通常最快，但刚失败过就先把代理排前面；冷却很短，避免一次抖动
# 就把整段朗读长期赶到慢代理上。旧实现把直连封 5 分钟，代理再抖一次就掉 SAPI。
_route_lock = threading.Lock()
_direct_fail_until = 0.0         # 直连刚失败过：短时间内把它排到代理后面
_DIRECT_COOLDOWN_SECONDS = 45.0


def _edge_routes() -> list[tuple[str, str, float]]:
    """本次合成按顺序尝试的路线：(标签, 代理参数, 单次超时秒数)。"""
    proxy = _edge_proxy()
    proxy_on = bool(proxy) and proxy.strip().lower() not in ("direct", "none", "off")
    direct = ("直连", "", 6.0)
    via_proxy = ("代理", proxy, 8.0)
    if not proxy_on:
        return [direct]
    with _route_lock:
        direct_cooling = time.monotonic() < _direct_fail_until
    return [via_proxy, direct] if direct_cooling else [direct, via_proxy]


async def _edge_save(communicate, out_mp3: Path, timeout: float) -> None:
    await asyncio.wait_for(communicate.save(str(out_mp3)), timeout=timeout)


def _edge_synthesize(text: str, out_mp3: Path, voice_name: str, rate: int,
                     max_attempts: int = 3) -> Path:
    """edge-tts 合成：按最近表现排路线，失败换另一条再试。

    实测（2026-10-26，本机）：同一句 16 字，走 127.0.0.1:7890 要 6.2~10.6 秒，
    直连只要 1.7 秒，所以正常情况下直连优先。但直连和代理都会偶发超时，
    单次失败不能代表整条路不可用：这里最多试三次（两路轮换 + 第一条再来一次），
    避免一次抖动就掉到 SAPI 换音色。
    """
    global _direct_fail_until
    import edge_tts

    rate_pct = "%+d%%" % (int(rate) * 5)      # SAPI 的 -10~10 映射成 -50%~+50%
    name = voice_name or "zh-CN-XiaoxiaoNeural"

    routes = _edge_routes()
    attempts = (routes + routes[:1])[:max(1, int(max_attempts))]  # 最多 3 次，给瞬时抖动一次机会
    last_error = None
    for label, proxy_arg, timeout in attempts:
        kwargs = {"rate": rate_pct}
        if proxy_arg:
            kwargs["proxy"] = proxy_arg
        t0 = time.monotonic()
        try:
            communicate = edge_tts.Communicate(text, name, **kwargs)
            asyncio.run(_edge_save(communicate, out_mp3, timeout=timeout))
            log.info("语音：edge 合成 %d 字 %.2fs（%s）", len(text),
                     time.monotonic() - t0, label)
            with _route_lock:
                if not proxy_arg:
                    _direct_fail_until = 0.0
            return out_mp3
        except Exception as exc:  # noqa: BLE001  换下一条路再试
            last_error = exc
            log.info("语音：edge %s失败（%s，%.1fs）", label, type(exc).__name__,
                     time.monotonic() - t0)
            if not proxy_arg:
                with _route_lock:
                    _direct_fail_until = time.monotonic() + _DIRECT_COOLDOWN_SECONDS
            out_mp3.unlink(missing_ok=True)
    raise last_error if last_error else RuntimeError("edge 合成失败")


def _mp3_to_wav(src: Path, dst: Path) -> Path:
    """edge-tts 只给 MP3，用已经装好的 av 解码成 WAV（Windows 播放更省事）。"""
    import av

    chunks: list[bytes] = []
    with av.open(str(src)) as container:
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=24000)
        for frame in container.decode(stream):
            for piece in resampler.resample(frame):
                chunks.append(piece.to_ndarray().tobytes())
        for piece in resampler.resample(None):
            chunks.append(piece.to_ndarray().tobytes())

    with wave.open(str(dst), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(24000)
        handle.writeframes(b"".join(chunks))
    return dst


_sapi_voice_cache = None


def _sapi_installed_voices() -> list[tuple[str, str, str]]:
    """枚举 SAPI 语音（名称, 区域, 性别）；结果缓存，避免每次兜底都起一遍 PowerShell。"""
    global _sapi_voice_cache
    if _sapi_voice_cache is not None:
        return _sapi_voice_cache
    script = ("Add-Type -AssemblyName System.Speech; "
              "(New-Object System.Speech.Synthesis.SpeechSynthesizer)"
              ".GetInstalledVoices() | ForEach-Object { "
              "$_.VoiceInfo.Name + '|' + $_.VoiceInfo.Culture.Name + '|' + $_.VoiceInfo.Gender }")
    voices: list[tuple[str, str, str]] = []
    try:
        code, out, _err = _powershell(script, timeout=25)
    except Exception:  # noqa: BLE001  枚举失败就按“没有可用中文语音”处理
        code, out = 1, ""
    if code == 0:
        for line in out.splitlines():
            parts = [part.strip() for part in line.split("|")]
            if len(parts) >= 3 and parts[0]:
                voices.append((parts[0], parts[1], parts[2]))
    _sapi_voice_cache = voices
    return voices


def _sapi_pick_voice(voice_name: str) -> str:
    """给 SAPI 挑一个中文女声。

    `voice_name` 平时是 edge 的神经语音名（如 zh-CN-XiaoxiaoNeural），
    SAPI 并不认识；旧实现 SelectVoice 失败后静默用了系统默认音色，
    中文可能落到英文语音上，听起来会非常干、非常机械。
    这里显式映射到本机已安装的中文语音，优先 Xiaoxiao/Huihui/Yaoyao。
    """
    voices = _sapi_installed_voices()
    names = [name for name, _culture, _gender in voices]
    if voice_name and voice_name in names:
        return voice_name
    zh = [item for item in voices if item[1].lower().startswith("zh")]
    if not zh:
        return ""
    for keyword in ("xiaoxiao", "huihui", "yaoyao", "xiaoyi"):
        for name, _culture, _gender in zh:
            if keyword in name.lower():
                return name
    female = [item for item in zh if item[2].lower() == "female"]
    return (female or zh)[0][0]


def _sapi_synthesize(text: str, out_wav: Path, voice_name: str, rate: int) -> Path:
    chosen = _sapi_pick_voice(voice_name)
    encoded = base64.b64encode(text.encode("utf-8")).decode("ascii")
    script = (_SYNTH
              .replace("%B64%", encoded)
              .replace("%VOICE%", chosen.replace("'", "''"))
              .replace("%RATE%", str(int(rate)))
              .replace("%OUT%", str(out_wav).replace("'", "''")))
    log.info("语音：系统语音 %s（请求音色 %s）",
             chosen or "系统默认", voice_name or "默认")
    code, out, err = _powershell(script, timeout=90)
    if code != 0 or not out_wav.exists():
        raise RuntimeError("SAPI 合成失败：%s" % (err[:300] or "未知错误"))
    actual = next((line.split("=", 1)[1].strip() for line in out.splitlines()
                   if line.startswith("voice=")), "")
    if actual and chosen and actual != chosen:
        log.warning("语音：系统语音未选中「%s」，实际用了「%s」", chosen, actual)
    return out_wav


# 同一次朗读（speak_stream）内锁定引擎：第一段用什么，后面就尽量用什么。
# 一段回答里从 Xiaoxiao 突然换成 SAPI，比整段都用 SAPI 更刺耳。
_tls = threading.local()


def _engine_hint() -> str:
    return str(getattr(_tls, "engine", "") or "")


def _remember_engine(name: str) -> None:
    _tls.used_engine = name


def _tts_fallback() -> str:
    """voice.fallback：edge=只用网络音色（默认）；sapi=允许整段退系统语音。"""
    return str(voice_config().get("fallback") or "edge").strip().lower()


def synthesize(text: str, out_path=None, voice_name: str = "", rate: int = 0) -> Path:
    """合成语音，返回 WAV 路径。

    默认只用 edge-tts 的 Xiaoxiao：网络失败时跳过该段并报错，
    不退回 SAPI——那正是“念着念着突然变干”的来源。
    需要离线兜底时把 config.json 的 voice.fallback 设为 "sapi"。

    `speak_stream` 会给合成线程设一个引擎提示（见 _engine_hint）：
    - 第一段决定整段朗读用 edge 还是 SAPI；
    - 已经用 edge 时，中途失败会再重试一次，仍失败则跳过本段。
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("没有可合成的文字")
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = "%s-%s" % (time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:12])
    hint = _engine_hint()
    allow_sapi = _tts_fallback() not in ("edge", "none", "off", "false", "0")

    if hint != "sapi" and not edge_ready() and not allow_sapi:
        log.warning("语音：edge-tts / av 不可用，跳过朗读（不改用系统音色）")
        raise RuntimeError("edge-tts 不可用，已跳过本段")

    if hint != "sapi" and edge_ready():
        mp3 = VOICE_DIR / ("tts-%s.mp3" % stamp)
        wav = Path(out_path) if out_path else (VOICE_DIR / ("tts-%s.wav" % stamp))
        edge_error = None
        for attempt in range(2 if hint == "edge" else 1):
            try:
                _edge_synthesize(text, mp3, voice_name, rate,
                                 max_attempts=2 if attempt else 3)
                try:
                    _mp3_to_wav(mp3, wav)
                finally:
                    mp3.unlink(missing_ok=True)
                _remember_engine("edge")
                return wav
            except Exception as exc:  # noqa: BLE001  edge 依赖网络
                edge_error = exc
                mp3.unlink(missing_ok=True)
                if hint == "edge" and attempt == 0:
                    log.warning("语音：edge 合成失败（%s），本段再试一次",
                                type(exc).__name__)
        if hint == "edge" or not allow_sapi:
            # 用户明确不要系统音色：宁可少念一句，也不换声音
            log.warning("语音：edge 不可用（%s），跳过本段（不改用系统音色）",
                        type(edge_error).__name__ if edge_error else "未知原因")
            raise RuntimeError("网络语音不可用，已跳过本段") from edge_error
        log.warning("语音：edge 不可用（%s），整段改用系统语音",
                    type(edge_error).__name__ if edge_error else "未知原因")

    target = Path(out_path) if out_path else (VOICE_DIR / ("tts-%s.wav" % stamp))
    try:
        wav = _sapi_synthesize(text, target, voice_name, rate)
    except Exception as exc:  # noqa: BLE001  网络和本地都没声时，日志里要留下原因
        log.warning("语音：系统语音也失败（%s）", exc)
        raise
    _remember_engine("sapi")
    return wav


def _log_output_device(sd) -> None:
    """记录输出设备的切换。

    Windows 的蓝牙耳机会在 A2DP（立体声）和 Hands-Free（免提、窄带）之间切；
    一旦播报落到免提设备，同一段 Xiaoxiao 也会听起来又干又闷。这里不改路由，
    只在设备变化时留一条日志，下次再出现“变干”就能直接对上原因。
    """
    global _last_output_device
    try:
        device = sd.query_devices(kind="output")
        name = str(device.get("name") or "")
    except Exception:  # noqa: BLE001  查询失败不影响播放
        return
    if name == _last_output_device:
        return
    _last_output_device = name
    log.info("语音：输出设备切换为 %s", name)
    if "hands-free" in name.lower() or "免提" in name:
        log.warning("语音：当前输出是蓝牙免提（窄带）设备，音质会明显变干")


def play(wav_path, wait: bool = True, should_stop=None, pre_roll: float = 0.45) -> None:
    """播放 WAV。

    不用 winsound：它把文件整段交给系统音频，声卡刚从休眠唤醒时
    前一两秒会被吞掉（表现为“开头没声音，突然从中间开始”）。
    这里改用 sounddevice 流式播放，并在开头垫一小段静音等设备就绪。

    pre_roll：开头垫多长的静音（秒）。默认 450ms——实测蓝牙/小耳机（本机是
    “耳机 MINI”）唤醒常超过 200ms，垫太少就会把第一个字吞掉；连续朗读的
    段与段之间设备已经醒了，传一个小值（约 0.05）就够，别留空档。
    """
    path = str(wav_path)
    pre_roll = max(0.0, float(pre_roll))

    def cancelled() -> bool:
        return should_stop is not None and bool(should_stop())

    def _run() -> None:
        with _play_lock:
            if cancelled():
                return
            try:
                import numpy as np
                import sounddevice as sd

                with wave.open(path, "rb") as handle:
                    rate = handle.getframerate()
                    channels = handle.getnchannels()
                    frames = handle.readframes(handle.getnframes())
                _log_output_device(sd)
                data = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
                pad_frames = int(rate * pre_roll)
                if channels > 1:
                    data = data.reshape(-1, channels)
                    pad = np.zeros((pad_frames, channels), dtype=np.float32)
                else:
                    pad = np.zeros(pad_frames, dtype=np.float32)
                sd.play(np.concatenate([pad, data]), rate)
                total_frames = pad_frames + len(data)
                if cancelled():
                    sd.stop()
                    return
                if should_stop is None:
                    sd.wait()
                else:
                    stream = sd.get_stream()
                    max_checks = int(total_frames / rate / 0.05) + 43
                    for _ in range(max_checks):
                        if cancelled():
                            sd.stop()
                            return
                        if not stream.active:
                            break
                        time.sleep(0.05)
                    if stream.active:
                        sd.stop()  # 音频设备异常卡住时也有结束上限
                    sd.wait()
                return
            except Exception:  # noqa: BLE001  设备/依赖异常时退回系统播放
                pass
            if cancelled():
                return
            try:
                import winsound
                with wave.open(path, "rb") as handle:
                    duration = handle.getnframes() / handle.getframerate()
                # 异步播放才能在另一线程收到停止指令；同步 PlaySound 会一直阻塞。
                winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)
                deadline = time.monotonic() + duration + 0.1
                for _ in range(max(1, int(duration / 0.05) + 3)):
                    if cancelled():
                        winsound.PlaySound(None, 0)
                        return
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError("音频设备无法播放语音") from exc

    if wait:
        _run()
    else:
        threading.Thread(target=_run, daemon=True, name="tts-play").start()


def stop() -> None:
    """打断当前播放。"""
    try:
        import sounddevice as sd
        sd.stop()
    except Exception:  # noqa: BLE001
        pass
    try:
        import winsound
        winsound.PlaySound(None, 0)
    except Exception:  # noqa: BLE001
        pass


def play_reminder_alarm(should_stop=None) -> None:
    """播放一次项目内的提醒铃声；停止播报时可中断。"""
    if should_stop is not None and should_stop():
        return
    if not REMINDER_ALARM.is_file():
        raise FileNotFoundError("提醒铃声文件缺失")
    play(REMINDER_ALARM, should_stop=should_stop)


def speak(text: str, voice_name: str = "", rate: int = 0, wait: bool = True) -> Path:
    wav = synthesize(text, voice_name=voice_name, rate=rate)
    play(wav, wait=wait)
    return wav


# ── 分段朗读 ────────────────────────────────────────────────────────────────

_SENTENCE_RE = re.compile(r"[^。！？!?；;\n]+[。！？!?；;」』】）]?")
_HEAD_STOP_RE = re.compile(r"[。！？!?；;…\n]")


def split_head(text: str, head_chars: int = 36) -> tuple[str, str]:
    """把开头切出一小段单独合成，让第一句尽量早开口。

    edge-tts 必须等一整段合成完才有声音，所以首段越短，你等得越少；
    后面再按 260 字合并，不影响整体效率。
    """
    text = (text or "").strip()
    if not text or head_chars <= 0:
        return "", text
    if len(text) <= head_chars:
        return text, ""

    match = _HEAD_STOP_RE.search(text)
    if match and match.end() <= head_chars + 12:
        return text[:match.end()].strip(), text[match.end():].strip()

    cut = text[:head_chars]
    for sep in ("，", "、", ",", " "):
        idx = cut.rfind(sep)
        if idx >= max(4, head_chars // 2):
            return text[:idx + 1].strip(), text[idx + 1:].strip()
    return cut.strip(), text[head_chars:].strip()


def split_for_speech(text: str, max_chars: int = 260) -> list[str]:
    """按句末标点切段，单段不超过 max_chars；超长句按长度硬切。

    一段一合成的好处：第一句几十毫秒就能开口，不用等整段回答都转成语音。
    """
    text = (text or "").strip()
    if not text:
        return []

    chunks: list[str] = []
    buffer = ""
    for piece in _SENTENCE_RE.findall(text):
        piece = piece.strip()
        if not piece:
            continue
        if len(buffer) + len(piece) <= max_chars:
            buffer += piece
            continue
        if buffer:
            chunks.append(buffer)
        if len(piece) <= max_chars:
            buffer = piece
        else:
            for start in range(0, len(piece), max_chars):
                chunks.append(piece[start:start + max_chars])
            buffer = ""
    if buffer:
        chunks.append(buffer)
    return chunks


def _safe_unlink(path) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def conversation_rate(text: str, rate: int = 0) -> int:
    """长解释、数字和路径稍慢一些；不推断用户情绪、不切换音色。"""
    precise = bool(re.search(r"\d{3,}|[A-Za-z]:[\\/]|https?://|```", text))
    return int(rate) - (1 if precise or len(text) > 600 else 0)


def speak_stream(text: str, voice_name: str = "", rate: int = 0,
                 should_stop=None, max_chars: int = 260,
                 head_chars: int | None = None, on_progress=None, on_playback=None) -> None:
    """边合成边播：合成线程跑在前面最多两段，播完一段删一段。

    should_stop() 返回 True 就尽快收工（用户中断、开了新回答）。

    首段单独切成短句（config.json 的 voice.head_chars，默认 36 字）先开口，
    段与段之间只垫 50ms 静音——每段都垫 450ms 会让整段朗读听起来一顿一顿。
    """
    import queue as _queue

    t_start = time.monotonic()
    if head_chars is None:
        try:
            head_chars = int(voice_config().get("head_chars", 36) or 0)
        except (TypeError, ValueError):
            head_chars = 36
    head_chars = min(int(head_chars), int(max_chars))   # 首段也不能超单段上限
    head, rest = split_head(text, head_chars=head_chars)
    chunks = ([head] if head else []) + split_for_speech(rest, max_chars=max_chars)
    if not chunks:
        return

    stop = threading.Event()
    produced = threading.Event()
    pending: "_queue.Queue[str]" = _queue.Queue(maxsize=3)
    failed_chunks = [0]

    def want_stop() -> bool:
        return stop.is_set() or (should_stop is not None and bool(should_stop()))

    def producer() -> None:
        # 引擎锁定状态只属于合成线程：第一段成功后，后面的段沿用同一条链路。
        _tls.engine = ""
        _tls.used_engine = ""
        try:
            for chunk in chunks:
                if want_stop():
                    break
                try:
                    wav = str(synthesize(chunk, voice_name=voice_name, rate=rate))
                except Exception:  # noqa: BLE001
                    # 一段在重试后仍失败，基本就是网络断了。继续给后面每段都
                    # 重试只会在两段之间留下十几秒静音，所以直接收工，让已经
                    # 排队的音频播完，并在结尾报告不完整。
                    failed_chunks[0] += 1
                    log.warning("语音：本段合成失败，停止后续合成")
                    break
                if not _tls.engine:
                    _tls.engine = str(getattr(_tls, "used_engine", "") or "")
                _tls.used_engine = ""
                if want_stop():
                    _safe_unlink(wav)
                    break
                queued = False
                for _ in range(6000):  # 最多等 5 分钟，避免设备卡住时合成线程永久排队
                    if want_stop():
                        break
                    try:
                        pending.put(wav, timeout=0.05)
                        queued = True
                        break
                    except _queue.Full:
                        continue
                if not queued or want_stop():
                    _safe_unlink(wav)
                    break
        finally:
            produced.set()

    threading.Thread(target=producer, daemon=True, name="tts-synth").start()
    played = 0
    first_voice_at = 0.0
    try:
        for _ in range((len(chunks) + 1) * 6000):
            if want_stop():
                break
            try:
                wav = pending.get(timeout=0.05)
            except _queue.Empty:
                if produced.is_set():
                    break
                continue
            try:
                if not want_stop():
                    if first_voice_at == 0.0:
                        first_voice_at = time.monotonic()
                    # 第一段等设备唤醒要宽一点，后面设备已经醒了就别再垫
                    try:
                        if on_playback is not None:on_playback(True)
                        play(wav, wait=True, should_stop=want_stop,
                             pre_roll=0.45 if played == 0 else 0.05)
                    finally:
                        if on_playback is not None:on_playback(False)
                    played += 1
                    if on_progress is not None and not want_stop():
                        on_progress("".join(chunks[played:]))
            finally:
                _safe_unlink(wav)
    finally:
        cancelled = want_stop()
        stop.set()
        while True:  # 清掉合成线程已经排进队列的剩余段
            try:
                leftover = pending.get_nowait()
            except _queue.Empty:
                break
            if leftover:
                _safe_unlink(leftover)
    if not cancelled:
        log.info("语音：共 %d 段，首段开口 %.2fs，整段念完 %.2fs", len(chunks),
                 (first_voice_at - t_start) if first_voice_at else -1.0,
                 time.monotonic() - t_start)
    if not cancelled and not played:
        raise RuntimeError("语音合成没有生成可播放的内容")
    if not cancelled and failed_chunks[0]:
        raise RuntimeError("部分语音片段合成失败")


# ── 识别：whisper 优先，SAPI 兜底 ──────────────────────────────────────────

def _get_model():
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel
            _model = WhisperModel(str(active_model_dir()), device="cpu", compute_type="int8")
    return _model


def record(seconds: int = 6, samplerate: int = SAMPLE_RATE):
    """录一段单声道音频，返回 float32 numpy 数组（已裁掉尾部静音）。"""
    import numpy as np
    import sounddevice as sd

    frames = int(max(1, seconds) * samplerate)
    audio = sd.rec(frames, samplerate=samplerate, channels=1, dtype="float32")
    sd.wait()
    data = np.asarray(audio).reshape(-1)

    threshold = 0.01                      # 说话人一停就截断，省识别时间
    loud = np.where(np.abs(data) > threshold)[0]
    if loud.size:
        data = data[:min(len(data), loud[-1] + int(0.4 * samplerate))]
    return data


def collect_until_silence(read_block, block: float = 0.1, max_seconds: float = 20.0,
                          silence: float = 1.2, start_grace: float = 2.5,
                          pre_roll: float = 0.2, should_stop=None):
    """把 read_block() 读到的音频块攒起来，说到静音为止。

    与旧实现的区别：**按下就开始缓冲**，不等音量阈值。阈值只用来判断
    「说完了没有」和「从哪儿开始算有效语音」，所以第一个字再轻也不会被吃掉。

    read_block: 无参可调用，返回一块 float32 单声道数组（长度任意，按 block 计时长）。
    start_grace: 这么多秒内一直没检测到人声就放弃（返回 None），省得白录一大段。
    返回 float32 数组或 None。
    """
    import numpy as np

    frames: list = []
    noise: list = []
    spoken = False
    quiet = 0.0
    elapsed = 0.0
    voice_at = None          # 第一次检测到人声时的块序号

    while elapsed < max_seconds:
        if should_stop is not None and should_stop():
            return None
        piece = read_block()
        if piece is None:
            break
        frames.append(piece)
        elapsed += block

        rms = float(np.sqrt(np.mean(np.square(piece)))) if piece.size else 0.0
        # 噪声本底取开头几块的中位数，但要给阈值封顶：
        # 如果一开口就说话，那几块"本底"其实是人声，不封顶的话阈值会高到永远触发不了。
        floor = float(np.median(noise)) if noise else 0.0
        speak_level = min(max(0.010, floor * 2.6), 0.05)
        quiet_level = min(max(0.007, floor * 2.0), 0.04)

        if not spoken:
            if elapsed <= 0.35:
                noise.append(rms)          # 开头 0.35 秒拿来估本底噪声
                continue
            if rms > speak_level:
                spoken = True
                voice_at = len(frames) - 1
                quiet = 0.0
            elif elapsed >= start_grace:
                return None                # 一直没人说话
        else:
            if rms < quiet_level:
                quiet += block
                if quiet >= silence:
                    break
            else:
                quiet = 0.0

    if not frames or not spoken:
        return None

    # 往前留一点余量，别把第一个字的起音切掉
    skip = 0
    if voice_at is not None:
        skip = max(0, int((voice_at * block - pre_roll) / block))
    audio = np.concatenate(frames[skip:]) if frames[skip:] else np.concatenate(frames)

    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    if peak > 0:
        audio = audio / peak * 0.95        # 音量归一，whisper 对电平敏感
    return audio


def record_until_silence(max_seconds: float = 20.0, silence: float = 1.2,
                         start_timeout: float = 2.5, samplerate: int = SAMPLE_RATE, should_stop=None):
    """开麦克风录到你说完为止（真正的采集在 collect_until_silence 里）。"""
    import numpy as np
    import sounddevice as sd

    block = 0.1
    blocksize = int(samplerate * block)
    with sd.InputStream(samplerate=samplerate, channels=1, dtype="float32",
                        blocksize=blocksize) as stream:
        def read_block():
            chunk, _overflowed = stream.read(blocksize)
            return np.asarray(chunk).reshape(-1)

        return collect_until_silence(read_block, block=block,
                                     max_seconds=max_seconds, silence=silence,
                                     start_grace=start_timeout, should_stop=should_stop)


def _load_wav(path) -> "object":
    """自己读 WAV，绕开 faster-whisper 的 PyAV 解码（新版 av 有参数不兼容）。"""
    import numpy as np

    with wave.open(str(path), "rb") as handle:
        channels = handle.getnchannels()
        width = handle.getsampwidth()
        rate = handle.getframerate()
        raw = handle.readframes(handle.getnframes())
    if width != 2:
        raise ValueError("只支持 16 位 WAV，当前是 %d 位" % (width * 8))

    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    if rate != SAMPLE_RATE and data.size:
        count = int(len(data) * SAMPLE_RATE / rate)
        grid = np.linspace(0, len(data) - 1, count)
        data = np.interp(grid, np.arange(len(data)), data).astype(np.float32)
    return data


def whisper_transcribe(audio, language: str = "zh") -> str:
    if isinstance(audio, (str, Path)):
        audio = _load_wav(audio)
    segments, _info = _get_model().transcribe(
        audio, language=language, beam_size=5, vad_filter=True,
        condition_on_previous_text=False,
        temperature=[0.0, 0.2, 0.4],
        initial_prompt=("以下是普通话句子。常见指令有：打开记事本、打开计算器、打开微信、"
                        "截个屏、把窗口切到前台、现在几点、帮我查一下天气。"),
    )
    return "".join(seg.text for seg in segments).strip()


def transcribe(wav_path, timeout_sec: int = 20) -> str:
    """识别一个 WAV 文件：SenseVoice → whisper → SAPI。"""
    if sensevoice_ready():
        return asr_sensevoice.recognize(_load_wav(wav_path), sample_rate=SAMPLE_RATE)
    if whisper_ready():
        return whisper_transcribe(str(wav_path))
    script = (_REC_FILE
              .replace("%WAV%", str(wav_path).replace("'", "''"))
              .replace("%TIMEOUT%", str(int(timeout_sec))))
    code, out, err = _powershell(script, timeout=timeout_sec + 30)
    if code != 0:
        raise RuntimeError("语音识别失败：%s" % (err[:300] or "未知错误"))
    return out.strip()


def listen(seconds: int = 6, on_status=None, should_stop=None) -> str:
    """从麦克风听一句并识别。

    默认 auto 顺序：本地 SenseVoice → 本地 whisper → 讯飞 → 系统 SAPI。
    SenseVoice 在 CPU 上通常 0.1 秒级，所以放在最前；讯飞只在
    `voice.asr` 显式设为 iflytek、或本机没有任何本地模型时才走。
    任何一步失败都会继续尝试后面的引擎，不会让你一句话都说不成。

    on_status(text) 会收到「识别中」「改用本地」这类阶段提示，
    界面拿它做可见反馈——否则用户只能盯着不动的面板猜。
    """
    def tell(message: str) -> None:
        if on_status is None:
            return
        try:
            on_status(message)
        except Exception:  # noqa: BLE001
            pass

    if should_stop is not None and should_stop():
        return ""
    mode = asr_mode()
    cfg = iflytek_cfg()
    sv_on = sensevoice_ready()
    whisper_on = whisper_ready()
    iflytek_on = asr_iflytek.ready(cfg) and mode == "iflytek"
    if mode == "auto" and not sv_on and not whisper_on:
        # 没有任何本地引擎时才用云端讯飞；它比 SAPI 识别准
        iflytek_on = asr_iflytek.ready(cfg)
    use_sv = sv_on and mode in ("auto", "sensevoice")

    if not use_sv and not iflytek_on and not whisper_on:
        # 只剩系统 SAPI：它自己会开麦录音，走老路
        script = _REC_MIC.replace("%SECONDS%", str(max(1, int(seconds))))
        code, out, err = _powershell(script, timeout=seconds + 30)
        if code != 0:
            raise RuntimeError("麦克风识别失败：%s" % (err[:300] or "未知错误"))
        return out.strip()

    # 录一次，几条链路共用同一段音频（旧实现在回落时会重录一遍）
    cfg_voice = voice_config()
    max_seconds = float(cfg_voice.get("max_record_seconds", 20) or 20)
    # 沉默多久算「说完了」：长句老被打断就把它调大（0.8~3 秒）
    silence = float(cfg_voice.get("silence_seconds", 1.2) or 1.2)
    # 打开麦克风后最多等多久开口；超过就放弃，不白录一段静音
    start_grace = float(cfg_voice.get("start_grace_seconds", 2.5) or 2.5)
    t0 = time.monotonic()
    audio = record_until_silence(max_seconds=max(6.0, max_seconds),
                                 silence=silence, start_timeout=start_grace, should_stop=should_stop)
    if audio is None or (should_stop is not None and should_stop()):
        log.info("语音：%.1fs 内没听到说话", time.monotonic() - t0)
        return ""
    log.info("语音：录到 %.1fs 音频", len(audio) / SAMPLE_RATE)

    if use_sv:
        tell("识别中（本地 SenseVoice）…")
        try:
            t1 = time.monotonic()
            text = asr_sensevoice.recognize(audio, sample_rate=SAMPLE_RATE)
            log.info("语音：SenseVoice 识别 %d 字（%.1fs，总 %.1fs）", len(text),
                     time.monotonic() - t1, time.monotonic() - t0)
            return text
        except Exception:  # noqa: BLE001
            if not whisper_on and not iflytek_on:
                raise
            log.warning("语音：SenseVoice 失败，改用后面的引擎", exc_info=True)
            tell("SenseVoice 失败，改用本地 whisper…")

    if iflytek_on:
        tell("识别中（讯飞）…")
        timeout = float(voice_config().get("iflytek_timeout", 6) or 6)
        try:
            text = asr_iflytek.recognize(audio, cfg, timeout=timeout)
            log.info("语音：讯飞识别 %d 字（%.1fs）", len(text), time.monotonic() - t0)
            return text
        except Exception as exc:  # noqa: BLE001
            if mode == "iflytek" and not whisper_on:
                raise
            detail = str(exc)
            # 鉴权失败和超时是两码事：401/403 会一直失败，提示"超时"会把人带偏；
            # 而且这类报错带着整条签名 URL，不打 traceback（日志脱敏已兜底，但没必要留）。
            auth_code = next((c for c in ("401", "403") if c in detail), "")
            if auth_code:
                log.warning("语音：讯飞鉴权失败（%s），改用本地识别——"
                            "请检查 app_id / api_key / api_secret，或本机系统时间", auth_code)
                tell("讯飞鉴权失败，改用本地识别…")
            else:
                log.warning("语音：讯飞失败，改用本地", exc_info=True)
                tell("讯飞超时，改用本地识别…")

    if whisper_on:
        tell("识别中（本地 whisper）…")
        text = whisper_transcribe(audio)
        log.info("语音：本地识别 %d 字（%.1fs，模型 %s）", len(text),
                 time.monotonic() - t0, active_model_dir().name)
        return text

    raise RuntimeError("没有可用的语音识别引擎")
