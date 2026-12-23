"""Correct a transcript line by line in the panel (who said it, what was said, or hide it).

The edits live in `<id>.edits.json`; the session's JSON stays as transcribed.
`re_finalize_session` applies them when the summary job regenerates the
transcript, so the summary and the Obsidian note follow.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from ...config import Config
from ...label_speakers import read_speakers_toml
from ...people import load_people
from ...storage import (
    EDITS_SUFFIX,
    display_segments,
    edit_fits,
    format_hms,
    load_line_edits,
    resolve_you_name,
    save_line_edits,
)
from ..errors import HttpError

MAX_LINE_CHARS = 5000
# shortcut: the page has one small form per line (~0.8 KB; 700 KB for a 2-hour meeting);
# one shared form filled by app.js if it gets slow on a phone.
_lock = threading.Lock()  # one read-modify-write of an edits file at a time


def _session(cfg: Config, sid: str) -> tuple[Path, dict[str, Any]]:
    from ..pipeline import _sdir

    sdir = _sdir(cfg, sid)
    jpath = sdir / f"{sid}.json" if sdir else None
    if jpath is None or not jpath.exists():
        raise HttpError(404, "session not found")
    return sdir, json.loads(jpath.read_text(encoding="utf-8"))


def _lines(cfg: Config, sdir: Path, sid: str, data: dict, edits: dict | None):
    mapping = read_speakers_toml(sdir / f"{sid}.speakers.toml")
    me = resolve_you_name(mapping, cfg.speakers.me) or "you"
    people = load_people(cfg.paths.resolve_people_file())
    out = []
    for i, seg, edit in display_segments(data, mapping, people, edits):
        who = seg.speaker_id or (me if seg.speaker == "you" else seg.speaker)
        out.append({"i": i, "start": seg.start, "t": int(seg.start), "hms": format_hms(seg.start),
                    "who": who, "text": seg.text, "edited": bool(edit),
                    "hidden": bool(edit and edit.get("hidden"))})
    return sorted(out, key=lambda x: x["start"]), people


def transcript_context(cfg: Config, sid: str) -> dict[str, Any]:
    sdir, data = _session(cfg, sid)
    edits = load_line_edits(sdir, sid)
    lines, people = _lines(cfg, sdir, sid, data, edits)
    edits_p, md_p = sdir / f"{sid}{EDITS_SUFFIX}", sdir / f"{sid}.md"
    pending = edits_p.exists() and (not md_p.exists() or edits_p.stat().st_mtime > md_p.stat().st_mtime)
    names = sorted({x["who"] for x in lines} | {p.canonical for p in people.values()}, key=str.lower)
    return {"lines": lines, "names": names, "pending": pending,
            "stale": len(edits) - sum(1 for x in lines if x["edited"])}


def save_line(cfg: Config, sid: str, form: dict[str, str]) -> int:
    """Store (or undo) the user's correction of one line; returns its index."""
    try:
        i, start = int(form.get("i", "")), float(form.get("start", ""))
    except ValueError:
        raise HttpError(400, "bad line") from None
    speaker = " ".join(form.get("speaker", "").split())[:120]
    text = " ".join(form.get("text", "").split())
    if len(text) > MAX_LINE_CHARS:
        raise HttpError(413, f"line too long (max {MAX_LINE_CHARS:,} characters)")
    with _lock:
        sdir, data = _session(cfg, sid)
        segs = data.get("segments") or []
        if not 0 <= i < len(segs) or not edit_fits(segs[i], {"start": start}):
            raise HttpError(409, "the transcript changed since this page was loaded; reload it")
        edits = load_line_edits(sdir, sid)
        edit: dict[str, Any] = {"start": float(segs[i].get("start", 0.0))}
        if form.get("do") != "undo":
            orig, _ = _lines(cfg, sdir, sid, data, None)  # the line as transcribed and named
            o = next(x for x in orig if x["i"] == i)
            if speaker and speaker != o["who"]:
                edit["speaker"] = speaker
            if text and text != " ".join(o["text"].split()):
                edit["text"] = text
            if form.get("hidden"):
                edit["hidden"] = True
        if len(edit) > 1:
            edits[i] = edit
        else:
            edits.pop(i, None)
        save_line_edits(sdir, sid, edits)
    return i
