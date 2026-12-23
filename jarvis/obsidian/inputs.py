"""What a session export reads, and the meeting/architecture note file names."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .index import (
    _date_from_session_id,
    _load_json_list,
    _load_json_object,
    _load_session_topics,
    _load_speakers_toml,
)
from .paths import (
    _safe_filename,
)


@dataclass
class SessionInputs:
    """Everything the renderer needs about one session, materialized.

    Loaded once from disk and passed around so each renderer is a pure
    function over an in-memory snapshot — easier to test and keeps the
    IO surface small.
    """

    session_id: str
    session_dir: Path
    meta: dict[str, Any] = field(default_factory=dict)
    speakers_map: dict[str, str] = field(default_factory=dict)   # SPEAKER_XX → raw name
    summary_text: str = ""
    decisions: list[dict[str, Any]] = field(default_factory=list)
    action_items: list[dict[str, Any]] = field(default_factory=list)
    architecture_md: str = ""
    architecture: dict[str, Any] = field(default_factory=dict)
    bookmarks: list[dict[str, Any]] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)              # raw strings, post-LLM
    topic_state: dict[str, Any] = field(default_factory=dict)    # topic → state fields
    md_path: Path | None = None                                  # for transcript extraction


def _load_session_inputs(session_dir: Path, session_id: str) -> SessionInputs:
    """Read JSON + summary + structured outputs + speakers TOML.

    Best-effort: missing optional files (summary, decisions, action_items,
    speakers.toml) yield empty defaults so a session that was only
    transcribed (no `--summarize`, no `--label-speakers`) still exports
    cleanly with whatever metadata is available.
    """
    inputs = SessionInputs(session_id=session_id, session_dir=session_dir)

    json_path = session_dir / f"{session_id}.json"
    if json_path.exists():
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                md = data.get("metadata") or {}
                if isinstance(md, dict):
                    inputs.meta = md
                # Bookmarks live at the JSON top level (`writer.bookmarks`
                # in storage.py), not under `metadata`. Each entry has
                # `ts`, `label` and optionally `offset_s`.
                bms = data.get("bookmarks") or []
                if isinstance(bms, list):
                    inputs.bookmarks = [b for b in bms if isinstance(b, dict)]
        except (OSError, json.JSONDecodeError):
            pass

    summary_path = session_dir / f"{session_id}.summary.md"
    if summary_path.exists():
        try:
            inputs.summary_text = summary_path.read_text(encoding="utf-8").strip()
        except OSError:
            pass

    decisions_path = session_dir / f"{session_id}.decisions.json"
    inputs.decisions = _load_json_list(decisions_path)

    actions_path = session_dir / f"{session_id}.action_items.json"
    inputs.action_items = _load_json_list(actions_path)

    architecture_md_path = session_dir / f"{session_id}.architecture.md"
    if architecture_md_path.exists():
        try:
            inputs.architecture_md = architecture_md_path.read_text(
                encoding="utf-8"
            ).strip()
        except OSError:
            pass

    architecture_json_path = session_dir / f"{session_id}.architecture.json"
    inputs.architecture = _load_json_object(architecture_json_path)

    speakers_path = session_dir / f"{session_id}.speakers.toml"
    inputs.speakers_map = _load_speakers_toml(speakers_path)

    inputs.topics = _load_session_topics(session_dir, session_id)
    inputs.topic_state = _load_json_object(session_dir / f"{session_id}.topic_state.json")

    md_path = session_dir / f"{session_id}.md"
    if md_path.exists():
        inputs.md_path = md_path

    return inputs




def _meeting_filename(inputs: SessionInputs) -> str:
    """Build the meeting filename: `YYYY-MM-DD <safe-title>.md`.

    Falls back to `<YYYY-MM-DD> (untitled - session_…).md` so untitled
    sessions still get unique filenames (avoids overwriting each other
    when you have several untitled meetings on the same day).
    """
    date = _date_from_session_id(inputs.session_id) or "0000-00-00"
    raw_title = str(inputs.meta.get("meeting_title") or "").strip()
    if raw_title:
        return f"{date} {_safe_filename(raw_title)}.md"
    short_id = inputs.session_id.replace("session_", "")
    return f"{date} (untitled - {short_id}).md"


def _architecture_filename(inputs: SessionInputs) -> str:
    """Filename for the standalone architecture note.

    Mirrors `_meeting_filename` but adds a ` (Architecture)` suffix so it
    gets its OWN unique Obsidian basename (no wikilink collision with the
    meeting note) and lives in its own folder.
    """
    return _meeting_filename(inputs)[: -len(".md")] + " (Architecture).md"
