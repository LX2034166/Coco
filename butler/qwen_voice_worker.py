"""隔离进程内运行 Qwen GGUF；标准输出只用于音频协议。"""
import base64
import json
import sys
import time
from pathlib import Path


def main():
    protocol = sys.stdout
    sys.stdout = sys.stderr  # 上游诊断不能混入音频协议。
    def emit(payload):
        protocol.write(json.dumps(payload, ensure_ascii=True) + "\n")
        protocol.flush()
    root = Path(__file__).resolve().parent.parent
    audio = root / "audio"
    sys.path.insert(0, str(audio / "qwen-runtime-src"))
    engine = None
    try:
        import numpy as np
        from qwen3_tts_gguf.inference import TTSEngine, TTSConfig
        import logging
        # 上游会记录待朗读文字；Coco 的聊天不能进入供应库的日志文件。
        logger = logging.getLogger("qwen3_tts_gguf")
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        logger.disabled = True
        engine = TTSEngine(model_dir=str(audio / "qwen-base-small-gguf"), onnx_provider="DML",
                           subprocess_decoder=False, verbose=False)
        decoder_backend = "DML"
        if not engine:
            # 某些显卡/驱动不能执行动态形状 FP16 图。只回退解码器，
            # Talker/Predictor 仍使用 Vulkan，不回退到外部语音服务。
            engine.shutdown()
            engine = TTSEngine(model_dir=str(audio / "qwen-base-small-gguf"), onnx_provider="CPU",
                               subprocess_decoder=False, verbose=False)
            decoder_backend = "CPU"
        if not engine:
            raise RuntimeError("engine unavailable")
        stream = engine.create_stream(n_ctx=1024)
        if stream is None or not stream.set_voice(audio / "voices" / "Vivian-0.6B.json"):
            raise RuntimeError("voice unavailable")
        emit({"type": "ready", "decoder_backend": decoder_backend})
        deadline = time.monotonic() + 7200
        for _ in range(1000):
            if time.monotonic() >= deadline:
                break
            line = sys.stdin.readline(100001)
            if not line:
                break
            try:
                request = json.loads(line)
                text = request.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 2000:
                    raise ValueError("text")
                sent = [0]
                original = engine.decoder.decode
                def decode(*args, **kwargs):
                    result = original(*args, **kwargs)
                    samples = result.audio
                    if samples is not None:
                        # 最终回执包含前面所有分片，仅发送尚未交付的部分。
                        samples = samples[sent[0]:] if kwargs.get("is_final") else samples
                        if len(samples):
                            data = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
                            emit({"type": "audio", "data": base64.b64encode(data).decode("ascii")})
                            sent[0] += len(samples)
                    return result
                engine.decoder.decode = decode
                try:
                    limit = min(800, max(100, len(text) * 6 + 60))
                    result = stream.clone(text=text, language="chinese", zero_shot=False,
                        config=TTSConfig(max_steps=limit, temperature=.6, sub_temperature=.6,
                                         seed=42, sub_seed=45, streaming=True))
                finally:
                    engine.decoder.decode = original
                if result is None or not sent[0]:
                    raise RuntimeError("synthesis failed")
                if len(getattr(result, "codes", [])) >= limit:
                    raise RuntimeError("speech did not finish within its duration limit")
                stats = getattr(result, "stats", None)
                timing = {}
                if stats is not None:
                    for key in ("prefill_time", "total_talker_time", "total_predictor_time", "total_decoder_time"):
                        timing[key] = round(float(getattr(stats, key, 0)), 3)
                emit({"type": "done", "timing": timing})
            except Exception:
                emit({"type": "error", "message": "本地语音合成未完成"})
    except Exception:
        emit({"type": "error", "message": "本地语音模型无法启动，请检查模型和运行环境"})
    finally:
        if engine is not None:
            engine.shutdown()


if __name__ == "__main__":
    main()
