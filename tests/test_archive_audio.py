"""Tests for archiving old session audio to Opus month folders.

The guarantees that matter: a WAV is only deleted once its Opus copy exists
and has the same duration, nothing is touched when the archive disk is not
mounted, and month folders older than the retention window are removed.
"""
from __future__ import annotations

import datetime
import shutil
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jarvis.commands import sessions  # noqa: E402
from jarvis.config import Config  # noqa: E402

NOW = datetime.datetime(2026, 10, 8, 12, 0)
# CI runners ship without ffmpeg; Jarvis itself cannot record without it.
needs_ffmpeg = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg/ffprobe")


def _session(root: Path, sid: str, seconds: float = 2.0) -> Path:
    d = root / sid
    d.mkdir(parents=True)
    (d / f"{sid}.json").write_text("{}")
    tone = (np.sin(np.arange(int(16000 * seconds)) / 10) * 8000).astype(np.int16)
    for kind in ("mic", "others"):
        with wave.open(str(d / f"{sid}.{kind}.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(tone.tobytes())
    return d


@pytest.fixture
def cfg(tmp_path):
    c = Config()
    c.paths.sessions_dir = tmp_path / "sessions"
    c.paths.audio_archive_dir = tmp_path / "archive"
    c.paths.audio_archive_dir.mkdir()
    return c


@needs_ffmpeg
def test_old_session_moves_recent_stays(cfg):
    old = _session(cfg.paths.sessions_dir, "session_20260815_100000")
    new = _session(cfg.paths.sessions_dir, "session_20261001_100000")
    res = sessions.archive_session_audio(cfg, now=NOW)
    assert res["archived"] == [old.name] and res["failed"] == []
    dest = cfg.paths.audio_archive_dir / "2026-08" / old.name
    assert sorted(p.name for p in dest.iterdir()) == [
        f"{old.name}.mic.opus", f"{old.name}.others.opus"]
    assert not list(old.glob("*.wav")) and (old / f"{old.name}.json").exists()
    assert len(list(new.glob("*.wav"))) == 2


def test_missing_archive_dir_touches_nothing(cfg):
    old = _session(cfg.paths.sessions_dir, "session_20260815_100000")
    cfg.paths.audio_archive_dir.rmdir()
    assert sessions.archive_session_audio(cfg, now=NOW)["archived"] == []
    assert len(list(old.glob("*.wav"))) == 2


@needs_ffmpeg
def test_duration_mismatch_keeps_wavs(cfg, monkeypatch):
    old = _session(cfg.paths.sessions_dir, "session_20260815_100000")
    real = sessions._audio_duration
    monkeypatch.setattr(sessions, "_audio_duration",
                        lambda p: real(p) + (5 if str(p).endswith(".part") else 0))
    res = sessions.archive_session_audio(cfg, now=NOW)
    assert res["failed"] == [old.name]
    assert len(list(old.glob("*.wav"))) == 2
    assert not list(cfg.paths.audio_archive_dir.rglob("*.opus*"))


def test_old_months_deleted(cfg):
    root = cfg.paths.audio_archive_dir
    for name in ("2025-09", "2025-10", "2026-09", "notes"):
        (root / name).mkdir()
    res = sessions.archive_session_audio(cfg, now=NOW)
    assert res["months_deleted"] == ["2025-09"]
    assert sorted(p.name for p in root.iterdir()) == ["2025-10", "2026-09", "notes"]


@needs_ffmpeg
def test_restore_round_trip(cfg):
    old = _session(cfg.paths.sessions_dir, "session_20260815_100000")
    sessions.archive_session_audio(cfg, now=NOW)
    with pytest.raises(SystemExit) as e:
        sessions.handle_restore_audio(cfg, old.name)
    assert e.value.code == 0
    for kind in ("mic", "others"):
        got = sessions._audio_duration(old / f"{old.name}.{kind}.wav")
        assert got == pytest.approx(2.0, abs=0.1)


@needs_ffmpeg
def test_rearchive_after_restore_reuses_opus(cfg):
    old = _session(cfg.paths.sessions_dir, "session_20260815_100000")
    sessions.archive_session_audio(cfg, now=NOW)
    opus = cfg.paths.audio_archive_dir / "2026-08" / old.name / f"{old.name}.mic.opus"
    before = opus.stat().st_mtime_ns
    with pytest.raises(SystemExit):
        sessions.handle_restore_audio(cfg, old.name)
    res = sessions.archive_session_audio(cfg, now=NOW)
    assert res["archived"] == [old.name] and not list(old.glob("*.wav"))
    assert opus.stat().st_mtime_ns == before


@needs_ffmpeg
def test_find_session_audio_follows_the_archive(cfg):
    # The web labeler cuts clips from whatever copy exists: WAV before
    # archiving, the Opus copy after (it lives outside the session folder).
    sid = "session_20260815_100000"
    d = _session(cfg.paths.sessions_dir, sid)
    assert sessions.find_session_audio(cfg, d, sid, "others") == d / f"{sid}.others.wav"
    sessions.archive_session_audio(cfg, now=NOW)
    opus = cfg.paths.audio_archive_dir / "2026-08" / sid / f"{sid}.others.opus"
    assert sessions.find_session_audio(cfg, d, sid, "others") == opus
    cfg.paths.audio_archive_dir = None
    assert sessions.find_session_audio(cfg, d, sid, "others") is None


@needs_ffmpeg
def test_archived_session_audio_is_decoded_for_voice_learning(cfg):
    # After archiving, others.wav is gone; voice learning decodes the Opus
    # copy to a temporary 16 kHz WAV instead of skipping the session.
    import wave as _wave

    from jarvis.voiceid import _archived_others_wav

    sid = "session_20260815_100000"
    d = _session(cfg.paths.sessions_dir, sid)
    assert _archived_others_wav(cfg, d, sid) is None   # WAV still there: nothing to decode
    sessions.archive_session_audio(cfg, now=NOW)
    tmp = _archived_others_wav(cfg, d, sid)
    try:
        with _wave.open(str(tmp)) as w:
            assert (w.getnchannels(), w.getframerate()) == (1, 16000)
            assert abs(w.getnframes() / 16000 - 2.0) < 0.1
    finally:
        tmp.unlink()


def test_learn_from_sessions_uses_archived_audio(cfg, tmp_path, monkeypatch):
    # No WAV in the session folder: the loop must embed from the decoded
    # archive copy (and delete it), not count the session as "no audio".
    import numpy as np

    from jarvis import voiceid
    from jarvis.people import Person

    sid = "session_20260815_100000"
    d = cfg.paths.sessions_dir / sid
    d.mkdir(parents=True)
    (d / f"{sid}.json").write_text("{}")
    (d / f"{sid}.speakers.toml").write_text('[speakers]\nSPEAKER_00 = "Gonzalo"\n')
    cfg.diarize.voiceid.store_dir = tmp_path / "voices"
    decoded = tmp_path / "decoded.wav"
    decoded.write_bytes(b"RIFF" + b"\0" * 100)
    seen = {}

    monkeypatch.setattr(voiceid, "VoiceEmbedder", lambda vcfg: object())
    monkeypatch.setattr(voiceid, "_archived_others_wav", lambda cfg, sdir, s: decoded)

    def fake_embed(sdir, s, vcfg, *, embedder=None, wav=None, segments=None):
        seen["wav"] = wav
        return {"SPEAKER_00": np.ones(4, dtype=np.float32)}

    monkeypatch.setattr(voiceid, "embed_session", fake_embed)
    people = {"gonzalo": Person(slug="gonzalo", canonical="Gonzalo")}
    store, stats = voiceid.learn_from_sessions(cfg, rebuild=True, people=people,
                                               printer=lambda *_: None)
    assert seen["wav"] == decoded and not decoded.exists()
    assert (stats.sessions_used, stats.sessions_from_archive, stats.skipped_no_wav) == (1, 1, 0)
    assert set(store.entries) == {"gonzalo"}
