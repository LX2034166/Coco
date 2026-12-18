"""分片播放 24kHz PCM；中断时停止消费并关闭音频流。"""


def play_pcm(chunks, *, cancelled=lambda: False, device=None, stream_factory=None, on_frame=None):
    if stream_factory is None:
        import sounddevice
        stream_factory = sounddevice.RawOutputStream
    played = 0
    try:
        with stream_factory(samplerate=24000, channels=1, dtype="int16", device=device) as output:
            for index, data in enumerate(chunks):
                if index >= 10000:
                    raise RuntimeError("语音分片超过限制")
                if cancelled():
                    break
                if not isinstance(data, bytes) or len(data) % 2 or len(data) > 1_000_000:
                    raise ValueError("播放音频格式无效")
                # 每次约 100ms，以便插话时及时停止后续数据。
                for offset in range(0, len(data), 4800):
                    if cancelled():
                        return played
                    piece = data[offset:offset + 4800]
                    if on_frame is not None:
                        on_frame(piece)
                    output.write(piece)
                    played += len(piece) // 2
    finally:
        close = getattr(chunks, "close", None)
        if callable(close):
            close()
    return played
