"""Ghost-session recovery: detection, discard and full re-transcription."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest

from jarvis.config import Config
from jarvis.recovery import (
    discard_session,
    find_ghost_sessions,
    retranscribe_session,
)
from jarvis.transcribe import stream_is_silent
from jarvis.whisper_backends.base import BackendSegment, WhisperBackend


def _write_wav(path: Path, seconds: float = 1.0, voiced: bool = True,
               rate: int = 16000) -> Path:
    """Write a real WAV (16-bit mono). Voiced = loud tone; silent = zeros."""
    import numpy as np

    n = int(rate * seconds)
    if voiced:
        t = np.linspace(0, seconds, n, endpoint=False)
        samples = (np.sin(2 * np.pi * 440 * t) * 12000).astype("<i2")
    else:
        samples = np.zeros(n, dtype="<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    return path


class StubBackend(WhisperBackend):
    """Records the files it was asked to transcribe; emits fixed segments."""

    def __init__(self):
        self.calls: list[Path] = []
        self.device = "stub"
        self.compute_type = "stub"

    def load(self) -> None:  # pragma: no cover - no model in the stub
        pass

    def detect_language(self, audio_path: Path) -> str:
        return "en"

    def transcribe(self, audio_path: Path, **kw):
        self.calls.append(audio_path)
        return [
            BackendSegment(start=0.0, end=1.0, text="hello from the stub"),
            BackendSegment(start=1.0, end=2.0, text="second line"),
        ]

    def unload(self) -> dict:
        return {"freed_mb": 0}


@pytest.fixture
def sessions_dir(tmp_path: Path) -> Path:
    return tmp_path / "sessions"


def _make_ghost(sessions_dir: Path, name: str = "session_20260828_120000",
                with_mic: bool = True, with_others: bool = True) -> Path:
    d = sessions_dir / name
    d.mkdir(parents=True)
    if with_mic:
        _write_wav(d / f"{name}.mic.wav")
    if with_others:
        _write_wav(d / f"{name}.others.wav")
    return d


# ---------- detection ----------

def test_find_ghost_sessions_detects_wav_without_json(sessions_dir):
    ghost = _make_ghost(sessions_dir)
    found = find_ghost_sessions(sessions_dir)
    assert len(found) == 1
    assert found[0]["session_id"] == ghost.name
    assert set(found[0]["masters"]) == {"you", "others"}
    assert found[0]["size_mb"] > 0


def test_find_ignores_finalized_and_empty(sessions_dir):
    # Normal session: has JSON → not a ghost.
    normal = _make_ghost(sessions_dir, "session_20260828_100000")
    (normal / f"{normal.name}.json").write_text("{}", encoding="utf-8")
    # Empty-ish folder: header-only WAV → not a ghost.
    stray = _make_ghost(sessions_dir, "session_20260828_110000")
    (stray / f"{stray.name}.mic.wav").write_bytes(b"\x00" * 44)
    (stray / f"{stray.name}.others.wav").unlink()
    # Plain junk folder.
    (sessions_dir / "not_a_session").mkdir()
    assert find_ghost_sessions(sessions_dir) == []


def test_find_handles_missing_dir(tmp_path: Path):
    assert find_ghost_sessions(tmp_path / "nope") == []


def test_discard_session_removes_folder(sessions_dir):
    ghost = _make_ghost(sessions_dir)
    discard_session(ghost)
    assert not ghost.exists()


# ---------- stream_is_silent (hallucination guard) ----------

def test_stream_is_silent_true_for_zeros(tmp_path: Path):
    p = _write_wav(tmp_path / "silence.wav", seconds=2.0, voiced=False)
    assert stream_is_silent(p) is True


def test_stream_is_silent_false_for_tone(tmp_path: Path):
    p = _write_wav(tmp_path / "tone.wav", seconds=2.0, voiced=True)
    assert stream_is_silent(p) is False


def test_stream_is_silent_fail_open_on_garbage(tmp_path: Path):
    p = tmp_path / "garbage.wav"
    p.write_bytes(b"not a wav at all")
    assert stream_is_silent(p) is False  # fail open


# ---------- retranscribe_session ----------

@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    c = Config()
    c.paths.log_dir = tmp_path / "logs"
    c.paths.sessions_dir = tmp_path / "sessions"
    c.paths.temp_dir = tmp_path / "temp"
    c.diarize.backend = "noop"
    return c


def test_retranscribe_builds_full_session(cfg, sessions_dir):
    ghost = _make_ghost(sessions_dir, "session_20260828_120000")
    backend = StubBackend()
    outputs = retranscribe_session(ghost, cfg, backend=backend)

    # Both masters transcribed, all outputs written.
    assert {p.name for p in backend.calls} == {
        "session_20260828_120000.mic.wav",
        "session_20260828_120000.others.wav",
    }
    for kind in ("json", "txt", "srt", "md"):
        assert kind in outputs and outputs[kind].exists()

    data = json.loads(outputs["json"].read_text(encoding="utf-8"))
    md = data["metadata"]
    assert md["recovered"] is True
    assert md["started_at"] == "2026-08-28T12:00:00"
    speakers = {s["speaker"] for s in data["segments"]}
    assert speakers == {"you", "others"}


def test_retranscribe_skips_silent_master(cfg, sessions_dir):
    d = sessions_dir / "session_20260828_130000"
    d.mkdir(parents=True)
    _write_wav(d / f"{d.name}.mic.wav", voiced=False)    # silence → skipped
    _write_wav(d / f"{d.name}.others.wav", voiced=True)  # speech → transcribed
    backend = StubBackend()
    retranscribe_session(d, cfg, backend=backend)

    assert len(backend.calls) == 1
    assert backend.calls[0].name.endswith("others.wav")
    lines = (d / f"{d.name}.txt").read_text(encoding="utf-8")
    assert "others" in lines


def test_retranscribe_without_masters_raises(cfg, sessions_dir):
    d = sessions_dir / "session_20260828_140000"
    d.mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        retranscribe_session(d, cfg, backend=StubBackend())
