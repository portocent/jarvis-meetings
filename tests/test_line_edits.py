"""Line edits from the panel (<id>.edits.json) reach the regenerated transcript."""

from __future__ import annotations

import json
from pathlib import Path

from jarvis.storage import load_line_edits, re_finalize_session, save_line_edits

SID = "session_20270105_090000"


def _session(root: Path) -> Path:
    sdir = root / SID
    sdir.mkdir()
    seg = {"lang": "en", "timestamp": "", "no_speech_prob": 0.0, "avg_logprob": -0.2}
    (sdir / f"{SID}.json").write_text(json.dumps({"metadata": {"meeting_title": "Sync"}, "segments": [
        {**seg, "speaker": "others", "speaker_id": "SPEAKER_00", "start": 1.0, "end": 2.0, "text": "Hello all."},
        {**seg, "speaker": "others", "speaker_id": "SPEAKER_01", "start": 3.0, "end": 4.0, "text": "I cant hear.",
         "words": [{"word": "I", "start": 3.0, "end": 3.1}]},
        {**seg, "speaker": "others", "speaker_id": "SPEAKER_00", "start": 5.0, "end": 6.0, "text": "Background TV."},
    ]}))
    (sdir / f"{SID}.speakers.toml").write_text('[speakers]\nSPEAKER_00 = "Ana"\nSPEAKER_01 = "Luis"\n')
    return sdir


def test_edits_change_the_transcript_but_not_the_json(tmp_path):
    sdir = _session(tmp_path)
    before = json.loads((sdir / f"{SID}.json").read_text())
    save_line_edits(sdir, SID, {
        1: {"start": 3.0, "speaker": "Ana", "text": "I can't hear you."},
        2: {"start": 5.0, "hidden": True},
    })
    re_finalize_session(tmp_path, SID, people_path=tmp_path / "people.toml")
    md = (sdir / f"{SID}.md").read_text()
    assert "**Ana**: Hello all." in md and "**Ana**: I can't hear you." in md
    assert "Luis" not in md.split("## Transcript")[1] and "Background TV" not in md
    assert json.loads((sdir / f"{SID}.json").read_text()) == before                 # the source stays as transcribed


def test_an_edit_whose_line_moved_is_ignored(tmp_path):
    sdir = _session(tmp_path)
    save_line_edits(sdir, SID, {0: {"start": 9.5, "hidden": True}})       # made before a re-transcription
    re_finalize_session(tmp_path, SID, people_path=tmp_path / "people.toml")
    assert "**Ana**: Hello all." in (sdir / f"{SID}.md").read_text()


def test_edits_file_round_trip_and_bad_content(tmp_path):
    save_line_edits(tmp_path, SID, {2: {"start": 5.0, "hidden": True}})
    assert load_line_edits(tmp_path, SID) == {2: {"start": 5.0, "hidden": True}}
    save_line_edits(tmp_path, SID, {})
    assert load_line_edits(tmp_path, SID) == {} and (tmp_path / f"{SID}.edits.json").exists()
    (tmp_path / f"{SID}.edits.json").write_text('{"lines": {"x": {}, "1": {"text": "no start"}}}')
    assert load_line_edits(tmp_path, SID) == {}
