"""Obsidian-vault exporter for Jarvis sessions.

Read-only consumer of `~/Jarvis_Logs/sessions/<id>/` that writes
self-contained markdown into a user-chosen Obsidian vault. Source files
are NEVER modified — the export is a write-only sidecar, safe to run as
many times as you want.

Output layout (PR 1):

    <vault>/<subfolder>/
    ├── Meetings/
    │   └── <YYYY-MM-DD> <safe-title>.md
    └── People/
        └── <Canonical>.md

The meeting note carries:
  - YAML frontmatter (date, duration, participants, source_app, session_id).
  - A summary callout sourced from `<id>.summary.md`.
  - A participants list with `[[wikilinks]]` to per-person notes.
  - Decisions and action items rendered as bullet / Obsidian-Tasks lines.
  - The transcript embedded according to `cfg.export.obsidian.transcript_mode`
    ("collapsed" by default — folded `> [!example]-` callout).

The People notes are deliberately minimal "stubs" in PR 1: just a
canonical title and aliases. PR 2 will add managed-section blocks with
auto-populated `## Meetings` backlinks lists; this module already
writes the right *filename* so those future blocks slot in without a
rename.

Identity model:
  - Per-session `<id>.speakers.toml` maps SPEAKER_XX → human name.
  - The cross-session catalog `~/.config/jarvis/people.toml` collapses
    aliases to a single canonical name (e.g. "Robert" → "Bob").
  - Wikilinks in the meeting note use the canonical name so Obsidian's
    graph view shows a single node per person even when sessions used
    different aliases. People notes are written under the canonical
    filename for the same reason.

The "you" speaker (Jarvis's owner) is intentionally NOT wikilinked nor
written as a People note: linking the writer to every one of their own
meetings adds noise without information. If/when we add a config knob
for the user's own canonical name, that decision is reversed in one
place.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config
from .people import (
    Person,
    default_people_path,
    load_people,
    resolve_canonical,
)
from .storage import resolve_session_dir


# ---------- Errors ----------


class ObsidianExportError(Exception):
    """Raised on unrecoverable export errors (vault missing, IO failure)."""


# ---------- Path resolution ----------


@dataclass
class ExportPaths:
    """All the directories the exporter writes into for one run.

    Each is an absolute, expanded `Path`. The exporter creates any
    missing parent directories at write time so a brand-new vault works
    on first run.
    """

    vault_root: Path           # e.g. /home/me/obsidian_vault
    jarvis_root: Path          # e.g. /home/me/obsidian_vault/Jarvis
    meetings_dir: Path         # e.g. /home/me/obsidian_vault/Jarvis/Meetings
    people_dir: Path           # e.g. /home/me/obsidian_vault/Jarvis/People


def resolve_paths(cfg: Config, vault_override: str | None = None) -> ExportPaths:
    """Compute and return the full set of paths from config + CLI override.

    Args:
        cfg: loaded Jarvis config (uses `cfg.export.obsidian.*`).
        vault_override: when non-empty, replaces `cfg.export.obsidian.vault_path`.
            Comes from `--vault PATH` on the CLI; lets the user one-shot
            export to a scratch vault for testing.

    Raises:
        ObsidianExportError: when the resolved vault_path is empty.
    """
    obs = cfg.export.obsidian
    raw_vault = (vault_override or obs.vault_path or "").strip()
    if not raw_vault:
        raise ObsidianExportError(
            "Obsidian vault path is empty. Set `[export.obsidian].vault_path` "
            "in your config.toml or pass `--vault PATH` on the CLI."
        )
    vault_root = Path(raw_vault).expanduser().resolve()
    jarvis_root = vault_root / obs.subfolder if obs.subfolder else vault_root
    meetings_dir = jarvis_root / obs.meetings_subdir
    people_dir = jarvis_root / obs.people_subdir
    return ExportPaths(
        vault_root=vault_root,
        jarvis_root=jarvis_root,
        meetings_dir=meetings_dir,
        people_dir=people_dir,
    )


# ---------- Filename / wikilink sanitization ----------


# Characters illegal on at least one major filesystem (Windows is the
# strictest) plus a couple Obsidian dislikes inside wikilinks: '#' starts
# a heading link, '[' / ']' break the [[…]] syntax, '|' is the alias
# separator. We strip them from BOTH filenames and the visible part of
# wikilinks so the same name renders consistently.
_ILLEGAL_FS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_ILLEGAL_LINK_CHARS = re.compile(r"[\[\]|#^]")
_MULTI_SPACE = re.compile(r"\s+")


def _safe_filename(name: str, *, fallback: str = "untitled") -> str:
    """Render `name` as a safe filename component (no extension).

    - Strips characters illegal on Windows / macOS / Linux.
    - Collapses whitespace runs and trims edges.
    - Removes trailing dots and spaces (Windows hates those).
    - Replaces empty results with `fallback`.

    Output is never empty and never contains a path separator, so the
    caller can safely do `directory / (out + ".md")`.
    """
    cleaned = _ILLEGAL_FS_CHARS.sub("-", name or "")
    cleaned = _MULTI_SPACE.sub(" ", cleaned).strip(" .")
    return cleaned or fallback


def _safe_wikilink_text(name: str) -> str:
    """Strip characters that would corrupt an Obsidian `[[…]]` link."""
    return _ILLEGAL_LINK_CHARS.sub("", name or "").strip()


# ---------- Session input loading ----------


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

    speakers_path = session_dir / f"{session_id}.speakers.toml"
    inputs.speakers_map = _load_speakers_toml(speakers_path)

    md_path = session_dir / f"{session_id}.md"
    if md_path.exists():
        inputs.md_path = md_path

    return inputs


def _load_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict)]


def _load_speakers_toml(path: Path) -> dict[str, str]:
    """Parse `[speakers]` mapping from `<id>.speakers.toml`."""
    if not path.exists():
        return {}
    try:
        try:
            import tomllib
        except ImportError:  # pragma: no cover
            import tomli as tomllib  # type: ignore[no-redef]
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except Exception:
        return {}
    raw = data.get("speakers", data)
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and v is not None:
            name = str(v).strip()
            if name:
                out[k] = name
    return out


# ---------- Participants resolution ----------


@dataclass
class Participant:
    """One human participant of a meeting, post-canonicalization.

    `display_name` is what we render inside a wikilink (`[[<display_name>]]`)
    and what the People note is filenamed after. `aliases` carries the
    raw names found in the session for downstream debugging / future
    "alternate names" sections.

    For the user themselves (speaker == "you") we record `is_self=True`
    and skip wikilinking and skip writing a People note — see module
    docstring for rationale.
    """

    display_name: str
    is_self: bool = False
    aliases: list[str] = field(default_factory=list)
    person: Person | None = None    # the entry from the cross-session catalog, if any


def _resolve_participants(
    speakers_map: dict[str, str],
    people_catalog: dict[str, Person],
) -> list[Participant]:
    """Turn a `{SPEAKER_XX: "name"}` mapping into deduped, canonicalized Participants.

    - Empty / unknown names (SPEAKER_UNKNOWN, missing label) are dropped.
    - "you" (case-insensitive) is recognized as the recorder and gets
      `is_self=True`.
    - All other names are passed through `resolve_canonical()` so aliases
      collapse to one canonical entry.
    - Order is preserved (the speakers.toml is already sorted by talk
      time in the writer, so the most-spoken participant ends up first).
    """
    seen: dict[str, Participant] = {}      # canonical_lower → Participant
    for raw_name in speakers_map.values():
        name = (raw_name or "").strip()
        if not name:
            continue
        if name.lower() == "you":
            key = "__self__"
            if key not in seen:
                seen[key] = Participant(display_name="You", is_self=True)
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
    """Build a case-insensitive lookup that resolves any alias to its Participant.

    Used while rendering the transcript so a turn labeled with a raw
    alias still gets wikilinked to the canonical name. Includes the
    canonical itself, every alias collected at resolve time, and every
    alias known to the catalog entry — covering both "raw name we saw in
    this session" and "anything the catalog says is the same person".
    """
    out: dict[str, Participant] = {}
    for p in participants:
        for name in [p.display_name, *p.aliases]:
            if name:
                out[name.lower()] = p
        if p.person is not None:
            for alias in p.person.aliases:
                if alias:
                    out[alias.lower()] = p
    return out


# ---------- Rendering helpers ----------


def _format_hms(total_seconds: float) -> str:
    """Format `1234.5` seconds as `HH:MM:SS` (e.g. `00:20:34`)."""
    if total_seconds is None or total_seconds <= 0:
        return "00:00:00"
    s = int(round(total_seconds))
    h, rem = divmod(s, 3600)
    m, ss = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{ss:02d}"


def _date_from_session_id(session_id: str) -> str:
    """Pull `YYYY-MM-DD` out of `session_YYYYMMDD_HHMMSS`. Empty on mismatch."""
    m = re.match(r"^session_(\d{4})(\d{2})(\d{2})_", session_id)
    if not m:
        return ""
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def _yaml_str(value: str) -> str:
    """Render a Python string as a double-quoted YAML scalar."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _yaml_list(values: list[str]) -> str:
    """Render a Python list of strings as a YAML flow sequence."""
    if not values:
        return "[]"
    return "[" + ", ".join(_yaml_str(v) for v in values) + "]"


def _wikilink(participant: Participant) -> str:
    """Render a participant as the right Obsidian markup.

    - The user themselves (`is_self`) is **not** linked; we render bold
      "You" so the meeting note still reads naturally without putting
      the user as a node in the graph.
    - Anyone else becomes `[[Canonical]]`, sanitized to avoid breaking
      the wikilink syntax on weird names.
    """
    if participant.is_self:
        return f"**{participant.display_name}**"
    text = _safe_wikilink_text(participant.display_name) or participant.display_name
    return f"[[{text}]]"


def _wikilink_name(name: str, lookup: dict[str, Participant]) -> str:
    """Wikilink a raw name when we can resolve it; else render it bold.

    `lookup` is the index built by `_name_to_participant_index`. Falling
    back to bold means an unknown alias (e.g. someone the user never
    labeled) still appears in the text but doesn't create a phantom
    [[Phantom]] note in the graph.

    The string "you" is recognized as the recorder even when no `you`
    participant was derived from `speakers.toml` — the diarizer only
    sees the "others" side of the call, so "you" can appear in the
    transcript as a virtual speaker that never made it into the per-
    session mapping. We normalize it to bold **You** for consistency.
    """
    raw = (name or "").strip()
    key = raw.lower()
    if key == "you":
        return "**You**"
    p = lookup.get(key)
    if p is not None:
        return _wikilink(p)
    safe = _safe_wikilink_text(name) or name
    return f"**{safe}**"


# ---------- Transcript embedding ----------


def _extract_transcript_block(md_path: Path | None) -> str:
    """Return the text under `## Transcript` in `<id>.md`, verbatim.

    Mirrors `jarvis.rag.transcripts._extract_transcript_section`; kept
    local so this module has no dep on the RAG package (which imports
    LEANN). Returns an empty string if the file is missing or has no
    transcript heading.
    """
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


_TURN_HEADER = re.compile(r"^(`\[[^`]+\]`)\s+\*\*([^*]+)\*\*:(.*)$")


def _wikilink_transcript(transcript: str, lookup: dict[str, Participant]) -> str:
    """Rewrite `[ts] **Name**: text` lines so `**Name**` becomes a wikilink.

    Only the speaker header is rewritten — body text is left alone, so
    a transcript that happens to contain the literal word "Benny" in a
    quote does NOT get linked. That's intentional: we want clean edges,
    not noisy ones.
    """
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
    """Wrap the transcript according to the configured `transcript_mode`.

    - "collapsed" (default): folded Obsidian callout `> [!example]-`.
      Each line is prefixed with `> ` so it stays inside the callout.
    - "full": included expanded, no callout.
    - "summary_only" / "none" / empty transcript: emits nothing.

    Returns the empty string when nothing should be written — the
    caller skips the section entirely so the meeting note doesn't end
    on an empty heading.
    """
    if not transcript:
        return ""
    normalized = (mode or "collapsed").lower().strip()
    if normalized in ("summary_only", "none"):
        return ""
    if normalized == "full":
        return "## Transcript\n\n" + transcript + "\n"
    # default: collapsed
    body = "\n".join(("> " + line) if line else ">" for line in transcript.splitlines())
    return "## Transcript\n\n> [!example]- Transcript\n" + body + "\n"


# ---------- Meeting note rendering ----------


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


def _render_frontmatter(
    inputs: SessionInputs,
    participants: list[Participant],
) -> str:
    """Build the YAML frontmatter block.

    Includes only fields with non-empty values so the user doesn't see
    `language: ""` noise. `tags` are bare strings (no `#`) because
    Obsidian's frontmatter tag list uses bare names; inline tags inside
    the body would use `#meeting`, but we keep tagging exclusively in
    frontmatter for cleanness.
    """
    meta = inputs.meta
    date = _date_from_session_id(inputs.session_id)
    started_at = str(meta.get("started_at") or "").strip()
    duration_s = float(meta.get("duration_s") or 0.0)
    language = str(meta.get("language") or "").strip().lower()
    source_app = str(meta.get("source_app") or "").strip()

    lines = ["---"]
    if date:
        lines.append(f"date: {date}")
    if started_at:
        lines.append(f"started_at: {_yaml_str(started_at)}")
    if duration_s > 0:
        lines.append(f"duration: {_yaml_str(_format_hms(duration_s))}")
        lines.append(f"duration_s: {int(round(duration_s))}")
    if language:
        lines.append(f"language: {_yaml_str(language)}")
    if source_app:
        lines.append(f"source_app: {_yaml_str(source_app)}")
    lines.append(f"session_id: {_yaml_str(inputs.session_id)}")

    wikilinked = [
        f"[[{_safe_wikilink_text(p.display_name) or p.display_name}]]"
        for p in participants if not p.is_self
    ]
    lines.append(f"participants: {_yaml_list(wikilinked)}")

    tags = ["meeting"]
    if source_app:
        tags.append(f"source/{_safe_wikilink_text(source_app).lower()}")
    if language:
        tags.append(f"lang/{language}")
    lines.append(f"tags: {_yaml_list(tags)}")
    lines.append("---\n")
    return "\n".join(lines)


def _render_decisions(
    decisions: list[dict[str, Any]],
    lookup: dict[str, Participant],
) -> str:
    if not decisions:
        return ""
    parts = ["## Decisions", ""]
    for d in decisions:
        text = str(d.get("text") or "").strip()
        if not text:
            continue
        bits = [f"- **{d.get('id') or '?'}** — {text}"]
        owner = (d.get("owner") or "").strip() if isinstance(d.get("owner"), str) else ""
        if owner:
            bits.append(f"— owner: {_wikilink_name(owner, lookup)}")
        ts = str(d.get("source_ts") or "").strip()
        if ts:
            bits.append(f"`[{ts}]`")
        parts.append(" ".join(bits))
    parts.append("")
    return "\n".join(parts)


def _render_action_items(
    actions: list[dict[str, Any]],
    lookup: dict[str, Participant],
) -> str:
    r"""Render action items as Obsidian-Tasks-compatible checkboxes.

    Syntax: ``- [ ] <task> [due:: <date>] — [[Assignee]] `[ts]` ``.
    The ``[due:: ...]`` inline field is what the Tasks plugin reads, so
    the user gets a unified TODO view across all their meetings for
    free, without us shipping the plugin ourselves.
    """
    if not actions:
        return ""
    parts = ["## Action items", ""]
    for a in actions:
        task = str(a.get("task") or "").strip()
        if not task:
            continue
        bits = [f"- [ ] {task}"]
        due = (a.get("due") or "").strip() if isinstance(a.get("due"), str) else ""
        if due:
            bits.append(f"[due:: {due}]")
        assignee = (a.get("assignee") or "").strip() if isinstance(a.get("assignee"), str) else ""
        if assignee:
            bits.append(f"— {_wikilink_name(assignee, lookup)}")
        ts = str(a.get("source_ts") or "").strip()
        if ts:
            bits.append(f"`[{ts}]`")
        parts.append(" ".join(bits))
    parts.append("")
    return "\n".join(parts)


def _render_participants_section(participants: list[Participant]) -> str:
    if not participants:
        return ""
    bits = ["## Participants", ""]
    for p in participants:
        bits.append(f"- {_wikilink(p)}")
    bits.append("")
    return "\n".join(bits)


def _render_summary_callout(summary_text: str) -> str:
    if not summary_text:
        return ""
    body = "\n".join("> " + line if line else ">" for line in summary_text.splitlines())
    return "> [!summary]\n" + body + "\n"


def _render_meeting_note(
    inputs: SessionInputs,
    participants: list[Participant],
    transcript_mode: str,
) -> str:
    """Compose the full markdown body of one meeting note."""
    lookup = _name_to_participant_index(participants)

    title = (inputs.meta.get("meeting_title") or "").strip() or "(untitled meeting)"

    transcript_raw = _extract_transcript_block(inputs.md_path)
    transcript_linked = (
        _wikilink_transcript(transcript_raw, lookup) if transcript_raw else ""
    )

    pieces: list[str] = [
        _render_frontmatter(inputs, participants),
        f"# {title}\n",
        _render_summary_callout(inputs.summary_text),
        _render_participants_section(participants),
        _render_decisions(inputs.decisions, lookup),
        _render_action_items(inputs.action_items, lookup),
        _embed_transcript(transcript_linked, transcript_mode),
    ]
    return "\n".join(p for p in pieces if p)


# ---------- People stub rendering ----------


def _render_person_stub(participant: Participant) -> str:
    """Minimal `People/<canonical>.md` stub for PR 1.

    PR 2 will append a managed-section block with the per-person
    backlinks list. For now we only write the file if it does NOT exist
    so we never overwrite a hand-curated note (see
    `_write_person_notes`).
    """
    person = participant.person
    aliases: list[str] = []
    if person is not None:
        aliases = [a for a in person.aliases if a]
    elif participant.aliases:
        aliases = list(participant.aliases)
    role = person.role if person is not None else ""

    lines = ["---", "type: person"]
    if aliases:
        lines.append(f"aliases: {_yaml_list(aliases)}")
    if role:
        lines.append(f"role: {_yaml_str(role)}")
    lines.append("---\n")
    lines.append(f"# {participant.display_name}\n")
    lines.append(
        "<!-- jarvis:managed:start:meetings -->\n"
        "<!-- PR 2 will populate this section with backlinks to every "
        "meeting where this person participated. -->\n"
        "<!-- jarvis:managed:end:meetings -->\n"
    )
    return "\n".join(lines)


# ---------- Top-level export ----------


@dataclass
class ExportResult:
    """Summary of what was written. Returned for the CLI to print."""

    session_id: str
    meeting_path: Path
    people_created: list[Path] = field(default_factory=list)
    people_skipped: list[Path] = field(default_factory=list)
    vault_root: Path = Path()


def export_session_to_obsidian(
    cfg: Config,
    session_id: str,
    *,
    sessions_root: Path | None = None,
    vault_override: str | None = None,
    people_path: Path | None = None,
) -> ExportResult:
    """Export one session into the configured Obsidian vault.

    Args:
        cfg: loaded Jarvis config (uses `cfg.export.obsidian` + `cfg.paths`).
        session_id: e.g. ``session_20260521_140028``. Resolved with
            `storage.resolve_session_dir()` so both nested and legacy
            layouts work.
        sessions_root: parent directory; defaults to `cfg.paths.sessions_dir`.
        vault_override: optional override of `cfg.export.obsidian.vault_path`.
        people_path: optional override of the people-catalog path
            (mostly for tests; production uses `default_people_path()`).

    Raises:
        ObsidianExportError: when the exporter is disabled in config,
            the vault path is missing, or filesystem writes fail.
        FileNotFoundError: when the session does not exist on disk.
    """
    if not cfg.export.obsidian.enabled:
        raise ObsidianExportError(
            "Obsidian export is disabled "
            "(`[export.obsidian].enabled = false`). Set it to true to use "
            "`--export-obsidian`, or remove the override to use the default."
        )

    sessions_root = sessions_root or cfg.paths.sessions_dir
    session_dir = resolve_session_dir(sessions_root, session_id, must_exist=True)
    paths = resolve_paths(cfg, vault_override=vault_override)

    try:
        paths.meetings_dir.mkdir(parents=True, exist_ok=True)
        paths.people_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ObsidianExportError(
            f"Could not create vault directories under {paths.jarvis_root}: {e}"
        ) from e

    people_catalog = load_people(people_path or default_people_path())
    inputs = _load_session_inputs(session_dir, session_id)
    participants = _resolve_participants(inputs.speakers_map, people_catalog)

    meeting_body = _render_meeting_note(
        inputs,
        participants,
        transcript_mode=cfg.export.obsidian.transcript_mode,
    )
    meeting_path = paths.meetings_dir / _meeting_filename(inputs)
    try:
        meeting_path.write_text(meeting_body, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write meeting note to {meeting_path}: {e}"
        ) from e

    result = ExportResult(
        session_id=session_id,
        meeting_path=meeting_path,
        vault_root=paths.vault_root,
    )
    result.people_created, result.people_skipped = _write_person_notes(
        participants, paths.people_dir
    )
    return result


def _write_person_notes(
    participants: list[Participant],
    people_dir: Path,
) -> tuple[list[Path], list[Path]]:
    """Create one `People/<canonical>.md` stub per non-self participant.

    Idempotent: if the file already exists we leave it alone (the user
    may have hand-curated it). PR 2 will introduce managed-section
    blocks that ARE refreshed on every export; until then, the safe
    default is "don't clobber".

    Returns `(created_paths, skipped_paths)` so the CLI can print which
    notes the user might want to open.
    """
    created: list[Path] = []
    skipped: list[Path] = []
    for p in participants:
        if p.is_self or not p.display_name:
            continue
        fname = _safe_filename(p.display_name) + ".md"
        target = people_dir / fname
        if target.exists():
            skipped.append(target)
            continue
        body = _render_person_stub(p)
        try:
            target.write_text(body, encoding="utf-8")
        except OSError as e:
            raise ObsidianExportError(
                f"Could not write person note to {target}: {e}"
            ) from e
        created.append(target)
    return created, skipped


__all__ = [
    "ExportPaths",
    "ExportResult",
    "ObsidianExportError",
    "export_session_to_obsidian",
    "resolve_paths",
]
