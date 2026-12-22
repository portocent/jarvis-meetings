"""WhisperX failure handling: OOM restart and partial (others) failures."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from jarvis.reprocess import run_whisperx_on_session_wavs

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import run_whisperx  # noqa: E402


def test_restart_overrides_the_original_batch(monkeypatch):
    calls = []
    monkeypatch.setattr(run_whisperx.os, "execv", lambda exe, argv: calls.append((exe, argv)))
    monkeypatch.setattr(sys, "argv", ["run_whisperx.py", "--batch-size", "16"])
    run_whisperx._restart_with_batch(8)
    exe, argv = calls[0]
    assert exe == argv[0] == sys.executable
    assert argv[1:] == ["run_whisperx.py", "--batch-size", "16", "--batch-size", "8"]


@pytest.mark.parametrize("others_result, expected", [
    (None, None),  # failed: never pass off mic-only as the full meeting
    (([], []), "mic"),  # silent: mic-only is the correct result
])
def test_others_failure_is_not_the_same_as_silence(tmp_path, others_result, expected):
    mic, others = tmp_path / "s.mic.wav", tmp_path / "s.others.wav"
    for p in (mic, others):
        p.write_bytes(b"\0" * 128)
    seg = SimpleNamespace(start=0.0, speaker_id="SPEAKER_00")

    def run_on_wav(audio_path, **kw):
        return ([seg], []) if audio_path == mic else others_result

    result = run_whisperx_on_session_wavs(
        SimpleNamespace(run_on_wav=run_on_wav), mic, others, "en", printer=lambda _: None
    )
    assert result == (None if expected is None else ([seg], []))
