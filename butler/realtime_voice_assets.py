"""检查本地语音资产；不会加载模型或启动下载。"""
from pathlib import Path


def qwen_status(audio_dir, source_dir):
    audio, source = Path(audio_dir), Path(source_dir)
    model = audio / "qwen-base-small-gguf"
    source_model = audio / "Qwen3-TTS-12Hz-0.6B-Base"
    files = ("qwen3_tts_talker.q5_k.gguf", "qwen3_tts_predictor.q8_0.gguf",
             "qwen3_tts_decoder.fp16.onnx", "tokenizer.json", "embeddings/text_embedding_projected.npy")
    files += tuple("embeddings/codec_embedding_%d.npy" % i for i in range(16))
    def present(path):
        try:
            return path.is_file() and path.stat().st_size > 0
        except OSError:
            return False
    missing = [name for name in files if not present(model / name)]
    native = source / "qwen3_tts_gguf" / "inference" / "bin"
    dlls = ("ggml.dll", "ggml-base.dll", "llama.dll")
    absent_dlls = [name for name in dlls if not present(native / name)]
    source_code = present(source / "qwen3_tts_gguf" / "inference" / "engine.py")
    return {"source_code": source_code,
            "source_model": present(source_model / "model.safetensors"),
            "reference": present(audio / "voices" / "Vivian-0.6B.json"),
            "converted_assets_missing": missing, "native_libraries_missing": absent_dlls,
            "ready": source_code and not missing and not absent_dlls and present(audio / "voices" / "Vivian-0.6B.json")}
