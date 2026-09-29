"""Mic-speaker display name ([speakers] me / --me / speakers.toml `you`)."""

from __future__ import annotations

import json
from pathlib import Path

from jarvis.storage import (
    SessionWriter,
    TranscribedSegment,
    re_finalize_session,
    resolve_you_name,
)
from jarvis.transcribe import TranscribedSegment as TS


def _seg(speaker: str = "you", speaker_id: str | None = None) -> TranscribedSegment:
    return TranscribedSegment(
        speaker=speaker,
        start=0.0, end=1.0, text="hola", lang="es",
        timestamp="00:00:01", no_speech_prob=0.0, avg_logprob=-0.5,
        speaker_id=speaker_id,
    )


# ----- resolve_you_name precedence -----

def test_you_name_defaults_to_role():
    assert resolve_you_name(None) == "you"
    assert resolve_you_name(None, "") == "you"


def test_you_name_config_wins():
    assert resolve_you_name(None, "Jacobo") == "Jacobo"
    assert resolve_you_name({"SPEAKER_01": "Jon"}, "Jacobo") == "Jacobo"


def test_you_name_speakers_toml_wins():
    assert resolve_you_name({"you": "Otter", "SPEAKER_01": "Jon"}, "Jacobo") == "Otter"


# ----- SessionWriter render -----

def _writer(tmp_path: Path, me_name: str) -> SessionWriter:
    return SessionWriter(tmp_path, "s1", log_dir=tmp_path, me_name=me_name)


def test_finalize_renders_me_name(tmp_path: Path):
    w = _writer(tmp_path, "Jacobo")
    w.add_segment(_seg())
    w.add_segment(_seg("others", "SPEAKER_01"))
    outputs = w.finalize()

    md = Path(outputs["md"]).read_text(encoding="utf-8")
    txt = Path(outputs["txt"]).read_text(encoding="utf-8")
    srt = Path(outputs["srt"]).read_text(encoding="utf-8")
    assert "**Jacobo**:" in md
    assert "**you**:" not in md
    assert "(es/Jacobo)" in txt
    assert "[Jacobo]" in srt
    # Per-speaker table: you first even under the display name.
    assert "| Jacobo | you |" in md

    # JSON keeps the raw role as source of truth.
    data = json.loads(Path(outputs["json"]).read_text(encoding="utf-8"))
    assert data["segments"][0]["speaker"] == "you"


def test_finalize_unnamed_keeps_you(tmp_path: Path):
    w = _writer(tmp_path, "")
    w.add_segment(_seg())
    outputs = w.finalize()
    md = Path(outputs["md"]).read_text(encoding="utf-8")
    assert "**you**:" in md


def test_speaker_id_not_shadowed_by_me_name(tmp_path: Path):
    w = _writer(tmp_path, "Jacobo")
    w.add_segment(_seg("others", "Jacobo"))
    md = w.finalize()["md"].read_text(encoding="utf-8")
    assert "**Jacobo**:" in md  # diarized id wins, unchanged behavior


# ----- re_finalize_session: per-session override -----

def _write_session_json(session_dir: Path, session_id: str, me_name: str = "") -> None:
    data = {
        "session_id": session_id,
        "metadata": {"started_at": "2026-09-21T16:30:37"},
        "speakers": [],
        "bookmarks": [],
        "segments": [
            {
                "speaker": "you", "start": 0.0, "end": 1.0, "text": "hola",
                "lang": "es", "timestamp": "00:00:01",
                "no_speech_prob": 0.0, "avg_logprob": -0.5, "speaker_id": None,
            },
            {
                "speaker": "others", "start": 2.0, "end": 3.0, "text": "hey",
                "lang": "es", "timestamp": "00:00:03",
                "no_speech_prob": 0.0, "avg_logprob": -0.5, "speaker_id": "SPEAKER_01",
            },
        ],
    }
    (session_dir / f"{session_id}.json").write_text(
        json.dumps(data), encoding="utf-8"
    )
    if me_name:
        (session_dir / f"{session_id}.speakers.toml").write_text(
            '[speakers]\nyou = "%s"\n' % me_name, encoding="utf-8"
        )


def test_re_finalize_uses_speakers_toml_you(tmp_path: Path):
    session_id = "s1"
    sdir = tmp_path / session_id
    sdir.mkdir()
    _write_session_json(sdir, session_id, me_name="Jacobo")
    outputs = re_finalize_session(tmp_path, session_id, me_name="Otto")
    md = Path(outputs["md"]).read_text(encoding="utf-8")
    # speakers.toml `you` beats the configured me_name.
    assert "**Jacobo**:" in md
    assert "**Otto**" not in md
    assert "**SPEAKER_01**" in md


def test_re_finalize_falls_back_to_me_name(tmp_path: Path):
    session_id = "s1"
    sdir = tmp_path / session_id
    sdir.mkdir()
    _write_session_json(sdir, session_id)
    outputs = re_finalize_session(tmp_path, session_id, me_name="Jacobo")
    md = Path(outputs["md"]).read_text(encoding="utf-8")
    assert "**Jacobo**:" in md


# round-trip guard: TranscribedSegment alias used above stays the same type
def test_segment_type_matches():
    assert TS is TranscribedSegment
