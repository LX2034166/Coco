"""使用合成音频验证分段；不访问麦克风。"""
import unittest
import numpy as np
from unittest.mock import patch
from butler.realtime_vad import SpeechSegmenter, recognize_local


class RealtimeVadTests(unittest.TestCase):
    def test_short_pause_does_not_end_speech_and_preroll_survives(self):
        vad = SpeechSegmenter(silence_seconds=.5)
        quiet = np.zeros(1600, dtype=np.float32)
        loud = np.ones(1600, dtype=np.float32) * .1
        for _ in range(3):
            self.assertEqual(vad.push(quiet), (False, None))
        started, audio = vad.push(loud)
        self.assertTrue(started)
        self.assertIsNone(audio)
        self.assertIsNone(vad.push(loud)[1])
        for _ in range(4):
            self.assertIsNone(vad.push(quiet)[1])
        audio = vad.push(quiet)[1]
        self.assertGreater(len(audio), 7 * len(quiet))
        self.assertEqual(vad.push(quiet), (False, None))

    def test_short_noise_not_returned_and_reset_clears_audio(self):
        vad = SpeechSegmenter(silence_seconds=.5)
        loud, quiet = np.ones(1600) * .1, np.zeros(1600)
        vad.push(loud)
        for _ in range(5):
            result = vad.push(quiet)
        self.assertIsNone(result[1])
        vad.push(loud)
        vad.reset()
        self.assertEqual(vad.push(quiet), (False, None))

    def test_local_recognition_never_falls_back_to_cloud(self):
        with patch("butler.asr_sensevoice.ready", return_value=False), patch("butler.voice.whisper_ready", return_value=False), patch("butler.asr_iflytek.recognize") as cloud:
            with self.assertRaisesRegex(RuntimeError, "本地语音识别"):
                recognize_local(np.ones(1600))
            cloud.assert_not_called()
