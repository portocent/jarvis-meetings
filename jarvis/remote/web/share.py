"""Share a meeting from the session page: one plain-text message (copy or mail draft).

Title, date, attendees, summary, decisions and action items. The transcript
goes in only if the user ticks it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ...obsidian.wikilinks import _TURN_HEADER, _extract_transcript_block
from ...people import is_unknown_label

_UNNAMED = re.compile(r"^SPEAKER_(\d+|UNKNOWN)$")  # the diarizer's ids, before labeling

_LABELS = {
    "es": {"who": "Asistentes", "decisions": "Decisiones", "actions": "Tareas", "transcript": "Transcripción",
           "due": "para el"},
    "en": {"who": "Attendees", "decisions": "Decisions", "actions": "Action items", "transcript": "Transcript",
           "due": "due"},
}


def _load(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def share_text(sdir: Path, sid: str, title: str, when: str, summary: str,
               language: str = "") -> dict[str, str]:
    """`{"text", "transcript", "transcript_heading"}` for the session page's share box."""
    L = _LABELS["en" if (language or "").lower().startswith("en") else "es"]
    turns = [_TURN_HEADER.match(line) for line in _extract_transcript_block(sdir / f"{sid}.md").splitlines()]
    names = list(dict.fromkeys(m.group(2).strip() for m in turns if m and not is_unknown_label(m.group(2))
                                     and not _UNNAMED.match(m.group(2).strip())))
    transcript = "\n".join(f"{m.group(1).strip('`')} {m.group(2)}:{m.group(3)}" for m in turns if m)

    out = [title or sid, when]
    if names:
        out.append(f"{L['who']}: {', '.join(names)}")
    out += ["", summary.strip()]
    decisions = [d for d in _load(sdir / f"{sid}.decisions.json") if d.get("text")]
    if decisions:
        out += ["", L["decisions"]]
        out += [f"- {d['text']}" + (f" ({d['owner']})" if d.get("owner") else "") for d in decisions]
    actions = [a for a in _load(sdir / f"{sid}.action_items.json") if a.get("task")]
    if actions:
        out += ["", L["actions"]]
        out += [f"- {a['assignee'] + ': ' if a.get('assignee') else ''}{a['task']}"
                + (f" ({L['due']} {a['due']})" if a.get("due") else "") for a in actions]
    return {"text": "\n".join(out).strip() + "\n", "transcript": transcript,
            "transcript_heading": L["transcript"]}
