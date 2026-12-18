"""GPT-SoVITS 轻量推理工作进程；不启动 WebUI、服务器或外部连接。"""
import base64
import json
import os
from pathlib import Path
import sys
import time


def main():
    protocol = sys.stdout
    sys.stdout = sys.stderr
    def emit(item):
        protocol.write(json.dumps(item, ensure_ascii=True) + "\n")
        protocol.flush()
    root = Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(root))
    source = root / "audio" / "gpt-sovits-src"
    sys.path.insert(0, str(source))
    sys.path.insert(0, str(source / "GPT_SoVITS"))
    os.chdir(source)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["TORCH_FORCE_WEIGHTS_ONLY_LOAD"] = "1"
    os.environ["MPLCONFIGDIR"] = str(root / "audio" / "gpt-cache" / "matplotlib")
    try:
        from butler.gpt_sovits_backend import load_profile
        profile = load_profile(root, sys.argv[1])
        os.environ["SV_MODEL_PATH"] = profile["speaker"]
        os.environ["bert_path"] = profile["bert"]
        import numpy as np
        import logging
        logging.disable(logging.CRITICAL)
        from scipy.signal import resample_poly
        from run_optimized_inference import GPTSoVITSOptimizedInference
        engine = GPTSoVITSOptimizedInference(profile["gpt"], profile["sovits"], profile["hubert"], profile["bert"])
        rate = int(engine.hps.data.sampling_rate)
        if rate not in (24000, 32000, 48000):
            raise ValueError("sample rate")
        emit({"type": "ready"})
        deadline = time.monotonic() + 7200
        for _ in range(1000):
            if time.monotonic() > deadline:
                break
            line = sys.stdin.readline(100001)
            if not line:
                break
            request = json.loads(line)
            text = request.get("text")
            if not isinstance(text, str) or not text.strip() or len(text) > 2000:
                raise ValueError("text")
            sent = 0
            chunks = engine.infer_optimized(profile["reference"], profile["reference_text"], "all_zh", text, "all_zh")
            for index, samples in enumerate(chunks):
                if index >= 10000:
                    raise RuntimeError("chunk limit")
                samples = np.asarray(samples, dtype=np.float32).reshape(-1)
                if rate != 24000:
                    from math import gcd
                    divisor = gcd(rate, 24000)
                    samples = resample_poly(samples, 24000 // divisor, rate // divisor)
                pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
                for offset in range(0, len(pcm), 96000):
                    emit({"type": "audio", "data": base64.b64encode(pcm[offset:offset+96000]).decode("ascii")})
                    sent += 1
            if not sent:
                raise RuntimeError("empty audio")
            emit({"type": "done"})
    except Exception:
        emit({"type": "error", "message": "GPT-SoVITS 无法运行，请检查模型、音色和依赖"})


if __name__ == "__main__":
    main()
