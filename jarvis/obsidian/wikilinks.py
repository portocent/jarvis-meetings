"""Participant modeling and Obsidian wikilink rewriting."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..people import Person, is_unknown_label, resolve_canonical
from .paths import _safe_wikilink_text

_WIKILINK_GUARD_RE = re.compile(r"\[\[[^\[\]]+\]\]")
_TURN_HEADER = re.compile(r"^(`\[[^`]+\]`)\s+\*\*([^*]+)\*\*:(.*)$")


@dataclass
class Participant:
    """One human participant of a meeting, post-canonicalization."""

    display_name: str
    is_self: bool = False
    aliases: list[str] = field(default_factory=list)
    person: Person | None = None


def _resolve_participants(
    speakers_map: dict[str, str],
    people_catalog: dict[str, Person],
    me_name: str = "",
) -> list[Participant]:
    """Turn a `{SPEAKER_XX: "name"}` mapping into deduped, canonicalized Participants."""
    seen: dict[str, Participant] = {}
    for raw_name in speakers_map.values():
        name = (raw_name or "").strip()
        if not name:
            continue
        if is_unknown_label(name):
            continue
        if name.lower() == "you":
            key = "__self__"
            if key not in seen:
                seen[key] = Participant(display_name=me_name or "You", is_self=True)
            continue
        canonical, person = resolve_canonical(name, people_catalog)
        display = canonical or name
        key = display.lower()
        if key in seen:
            if name not in seen[key].aliases and name.lower() != display.lower():
                seen[key].aliases.append(name)
            continue
        seen[key] = Participant(
            display_name=display,
            person=person,
            aliases=[name] if name.lower() != display.lower() else [],
        )
    return list(seen.values())


def _name_to_participant_index(
    participants: list[Participant],
) -> dict[str, Participant]:
    """Build a case-insensitive lookup that resolves any alias to its Participant."""
    out: dict[str, Participant] = {}
    for p in participants:
        for name in [p.display_name, *p.aliases]:
            if name:
                out[name.lower()] = p
        if p.is_self:
            out.setdefault("you", p)
            out.setdefault("self", p)
        if p.person is not None:
            for alias in p.person.aliases:
                if alias:
                    out[alias.lower()] = p
    return out


def _extended_name_lookup(
    participants: list[Participant],
    people_catalog: dict[str, Person],
) -> dict[str, Participant]:
    """Like `_name_to_participant_index` but also includes non-participants."""
    out = _name_to_participant_index(participants)
    for person in people_catalog.values():
        synthetic = Participant(
            display_name=person.canonical,
            is_self=False,
            aliases=list(person.aliases),
            person=person,
        )
        for name in [person.canonical, *person.aliases]:
            key = (name or "").strip().lower()
            if not key:
                continue
            out.setdefault(key, synthetic)
    return out


def _wikilink(participant: Participant) -> str:
    """Render a participant as Obsidian markup (`[[Name]]` or bold **You**)."""
    if participant.is_self:
        return f"**{participant.display_name}**"
    text = _safe_wikilink_text(participant.display_name) or participant.display_name
    return f"[[{text}]]"


def _wikilink_name(name: str, lookup: dict[str, Participant]) -> str:
    """Wikilink a raw name when we can resolve it; else render it bold."""
    raw = (name or "").strip()
    key = raw.lower()
    if is_unknown_label(raw):
        return "**Unknown**"
    p = lookup.get(key)
    if p is not None:
        return _wikilink(p)
    if key == "you":
        return "**You**"
    safe = _safe_wikilink_text(name) or name
    return f"**{safe}**"


def _wikilink_names_in_text(
    text: str,
    lookup: dict[str, Participant],
) -> str:
    """Auto-wikilink participant names found inside free-form text."""
    if not text or not lookup:
        return text

    names_sorted = sorted(
        (k for k in lookup if k),
        key=len,
        reverse=True,
    )
    if not names_sorted:
        return text
    pattern_alt = "|".join(re.escape(n) for n in names_sorted)
    name_re = re.compile(rf"\b(?:{pattern_alt})\b", re.IGNORECASE)

    segments = _WIKILINK_GUARD_RE.split(text)
    delimiters = _WIKILINK_GUARD_RE.findall(text)

    out_parts: list[str] = []
    for i, seg in enumerate(segments):
        if seg:
            seg = name_re.sub(
                lambda m: _wikilink_name(m.group(0), lookup),
                seg,
            )
        out_parts.append(seg)
        if i < len(delimiters):
            out_parts.append(delimiters[i])
    return "".join(out_parts)


def _extract_transcript_block(md_path: Path | None) -> str:
    """Return the text under `## Transcript` in `<id>.md`, verbatim."""
    if md_path is None or not md_path.exists():
        return ""
    try:
        lines = md_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    out: list[str] = []
    inside = False
    for line in lines:
        if line.startswith("## Transcript"):
            inside = True
            continue
        if inside and line.startswith("## "):
            break
        if inside:
            out.append(line)
    return "\n".join(out).strip("\n")


def _wikilink_transcript(transcript: str, lookup: dict[str, Participant]) -> str:
    """Rewrite `[ts] **Name**: text` lines so `**Name**` becomes a wikilink."""
    out_lines: list[str] = []
    for line in transcript.splitlines():
        m = _TURN_HEADER.match(line)
        if not m:
            out_lines.append(line)
            continue
        ts, speaker, rest = m.group(1), m.group(2), m.group(3)
        linked = _wikilink_name(speaker, lookup)
        out_lines.append(f"{ts} {linked}:{rest}")
    return "\n".join(out_lines)


def _embed_transcript(
    transcript: str,
    mode: str,
) -> str:
    """Wrap the transcript according to configured `transcript_mode`."""
    if not transcript:
        return ""
    normalized = (mode or "collapsed").lower().strip()
    if normalized in ("summary_only", "none"):
        return ""
    if normalized == "full":
        return "## Transcript\n\n" + transcript + "\n"
    body = "\n".join(("> " + line) if line else ">" for line in transcript.splitlines())
    return "## Transcript\n\n> [!example]- Transcript\n" + body + "\n"
