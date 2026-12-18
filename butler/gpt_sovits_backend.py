"""GPT-SoVITS 独立进程适配；复用可取消的 PCM 协议。"""
import json
import re
from pathlib import Path
import uuid
import wave

from .qwen_voice_backend import QwenVoiceBackend


def create_profile(root, reference, text):
    reference = Path(reference).resolve()
    if not isinstance(text, str) or not text.strip() or len(text) > 500:
        raise ValueError("请填写参考音频里实际说出的文字，最多 500 字")
    try:
        if reference.stat().st_size > 20_000_000:
            raise ValueError()
        with wave.open(str(reference)) as audio:
            duration = audio.getnframes() / audio.getframerate()
            if not 3 <= duration <= 10 or audio.getnchannels() not in (1, 2):
                raise ValueError()
    except (OSError, wave.Error, ValueError):
        raise ValueError("请选择 3～10 秒的 PCM WAV 参考音频") from None
    audio_dir = Path(root) / "audio"
    folder = audio_dir / "gpt-voices"
    folder.mkdir(exist_ok=True)
    name = "voice_" + uuid.uuid4().hex
    profile = {"gpt": "gpt-models/gsv-v2final-pretrained/s1bert25hz-5kh-longer-epoch=12-step=369668.ckpt",
               "sovits": "gpt-models/v2Pro/s2Gv2Pro.pth", "hubert": "gpt-models/chinese-hubert-base",
               "bert": "gpt-models/chinese-roberta-wwm-ext-large",
               "speaker": "gpt-models/sv/pretrained_eres2netv2w24s4ep4.ckpt",
               "reference": str(reference), "reference_text": text.strip()}
    with (folder / (name + ".json")).open("x", encoding="utf-8") as output:
        json.dump(profile, output, ensure_ascii=False, indent=2)
    return name


def load_profile(root, voice):
    if not isinstance(voice, str) or not re.fullmatch(r"[\w-]{1,80}", voice):
        raise ValueError("请先为 GPT-SoVITS 选择参考声音")
    audio = Path(root) / "audio"
    path = audio / "gpt-voices" / (voice + ".json")
    try:
        if path.stat().st_size > 65536:
            raise ValueError()
        profile = json.loads(path.read_text(encoding="utf-8"))
        for key in ("gpt", "sovits", "hubert", "bert", "speaker", "reference", "reference_text"):
            if not isinstance(profile.get(key), str) or not profile[key].strip():
                raise ValueError()
        if len(profile["reference_text"]) > 500:
            raise ValueError()
        for key in ("gpt", "sovits", "hubert", "bert", "speaker", "reference"):
            value = Path(profile[key])
            profile[key] = str(value if value.is_absolute() else audio / value)
            if not Path(profile[key]).exists():
                raise ValueError()
        for key in ("gpt", "sovits", "speaker", "reference"):
            if not Path(profile[key]).is_file() or not Path(profile[key]).stat().st_size:
                raise ValueError()
    except (OSError, ValueError, TypeError, AttributeError):
        raise RuntimeError("GPT-SoVITS 音色配置或模型尚未准备完成") from None
    return profile


class GPTSoVITSBackend(QwenVoiceBackend):
    def __init__(self, root, voice, **kwargs):
        super().__init__(root, **kwargs)
        self.voice = voice

    def check_available(self):
        load_profile(self.root, self.voice)
        audio = self.root / "audio"
        python = audio / "gpt-env" / "Scripts" / "python.exe"
        if not python.is_file() or not (audio / "gpt-sovits-src" / "run_optimized_inference.py").is_file():
            raise RuntimeError("GPT-SoVITS 运行环境尚未准备完成")
        return python

    def _command(self, python):
        return [str(python), "-u", str(self.root / "butler" / "gpt_sovits_worker.py"), self.voice]
