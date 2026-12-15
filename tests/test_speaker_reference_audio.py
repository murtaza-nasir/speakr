"""Check the actual reference audio for a speaker interrupted by another voice."""

import shutil
import subprocess
import wave

import numpy as np
import pytest

from src.audio_chunking import extract_speaker_samples


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg and ffprobe")
def test_reference_uses_the_clean_turn_instead_of_the_longer_mixed_one(tmp_path):
    rate = 16000
    t = np.arange(11 * rate) / rate
    samples = np.sin(2 * np.pi * 440 * t)
    samples[(6 <= t) & (t < 7)] = 0
    samples += np.sin(2 * np.pi * 880 * t) * ((2 <= t) & (t < 4))
    audio = tmp_path / "voices.wav"
    with wave.open(str(audio), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        wav.writeframes((samples * 12000).astype("<i2").tobytes())

    segments = [{"speaker": "A", "start": 0, "end": 6},
                {"speaker": "B", "start": 2, "end": 4},
                {"speaker": "A", "start": 7, "end": 11}]
    clips = extract_speaker_samples(str(audio), segments, str(tmp_path), min_duration=2)
    assert set(clips) == {"A"}
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", clips["A"], "-ar", str(rate),
                                   "-ac", "1", "-f", "f32le", "-"], timeout=15)
    decoded = np.frombuffer(raw, dtype="<f4")
    assert len(decoded) / rate == pytest.approx(4, abs=0.1)
    spectrum = abs(np.fft.rfft(decoded))
    hz = np.fft.rfftfreq(len(decoded), 1 / rate)
    assert hz[spectrum.argmax()] == pytest.approx(440, abs=1)
    assert spectrum[abs(hz - 880) < 2].max() < 0.01 * spectrum.max()
