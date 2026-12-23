"""Share a meeting from the session page: an email-ready, formatted (HTML) message.

Title, date, attendees, summary, decisions and action items. The transcript
goes in only if the user ticks it. The page copies it as rich text, which
mail apps and documents keep formatted; a mailto: link cannot carry HTML,
so «Correo» copies it and opens a draft with only the subject.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from html import escape
from pathlib import Path

from markdown_it import MarkdownIt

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


def share_message(sdir: Path, sid: str, title: str, when: str, summary: str,
                  language: str = "") -> dict[str, str]:
    """`{"html", "transcript_html", "mailto"}` for the session page's share box. All text escaped."""
    L = _LABELS["en" if (language or "").lower().startswith("en") else "es"]
    turns = [_TURN_HEADER.match(line) for line in _extract_transcript_block(sdir / f"{sid}.md").splitlines()]
    turns = [m for m in turns if m]
    names = list(dict.fromkeys(m.group(2).strip() for m in turns if not is_unknown_label(m.group(2))
                               and not _UNNAMED.match(m.group(2).strip())))

    out = [f"<h2>{escape(title or sid)}</h2>", f"<p>{escape(when)}"
           + (f"<br><b>{L['who']}:</b> {escape(', '.join(names))}" if names else "") + "</p>",
           MarkdownIt("commonmark", {"html": False}).render(summary.strip())]  # the LLM writes Markdown
    decisions = [d for d in _load(sdir / f"{sid}.decisions.json") if d.get("text")]
    if decisions:
        out.append(f"<h3>{L['decisions']}</h3><ul>" + "".join(
            f"<li>{escape(str(d['text']))}" + (f" <i>({escape(str(d['owner']))})</i>" if d.get("owner") else "")
            + "</li>" for d in decisions) + "</ul>")
    actions = [a for a in _load(sdir / f"{sid}.action_items.json") if a.get("task")]
    if actions:
        out.append(f"<h3>{L['actions']}</h3><ul>" + "".join(
            "<li>" + (f"<b>{escape(str(a['assignee']))}:</b> " if a.get("assignee") else "")
            + escape(str(a["task"])) + (f" <i>({L['due']} {escape(str(a['due']))})</i>" if a.get("due") else "")
            + "</li>" for a in actions) + "</ul>")
    transcript = "".join(
        f'<p><span class="ts">{escape(m.group(1).strip("`"))}</span> <b>{escape(m.group(2))}</b>:'
        f"{escape(m.group(3))}</p>" for m in turns)
    return {"html": "\n".join(out),
            "transcript_html": (f'<div data-share-transcript><h3>{L["transcript"]}</h3>{transcript}</div>'
                                if transcript else ""),
            "mailto": "mailto:?subject=" + urllib.parse.quote(title or sid)}
