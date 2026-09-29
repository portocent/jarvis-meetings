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
    is_unknown_label,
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
    daily_dir: Path            # e.g. /home/me/obsidian_vault/Jarvis/Daily
    # Empty Path("") means topic notes are disabled (config flag
    # `topics_subdir = ""`). The exporter still writes the topics to
    # meeting frontmatter + inline `**Topics:**` line; only the
    # standalone `Topics/<Name>.md` notes are skipped.
    topics_dir: Path           # e.g. /home/me/obsidian_vault/Jarvis/Topics
    # Empty Path("") means standalone architecture notes are disabled
    # (`architecture_subdir = ""`). Only written by --export-architecture.
    architecture_dir: Path = Path()  # e.g. …/Jarvis/Architecture
    # Empty Path("") means project hub notes are disabled
    # (`projects_subdir = ""`). Maintained on every session export when
    # the session touches topics mapped via `project_map`.
    projects_dir: Path = Path()  # e.g. …/Jarvis/Projects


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
    daily_dir = jarvis_root / obs.daily_subdir
    # `topics_subdir = ""` is the documented way to disable topic
    # notes; we model that as an empty Path() the upserter checks for.
    topics_dir = (
        jarvis_root / obs.topics_subdir if obs.topics_subdir else Path("")
    )
    architecture_dir = (
        jarvis_root / obs.architecture_subdir
        if obs.architecture_subdir
        else Path("")
    )
    projects_dir = (
        jarvis_root / obs.projects_subdir
        if getattr(obs, "projects_subdir", "")
        else Path("")
    )
    return ExportPaths(
        vault_root=vault_root,
        jarvis_root=jarvis_root,
        meetings_dir=meetings_dir,
        people_dir=people_dir,
        daily_dir=daily_dir,
        topics_dir=topics_dir,
        architecture_dir=architecture_dir,
        projects_dir=projects_dir,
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


# ---------- Cross-session meeting index ----------


@dataclass
class MeetingRef:
    """A pointer to one meeting note we either wrote or could write.

    Used to populate the auto-generated lists inside `People/<X>.md`
    ("here is every meeting where this person participated") and inside
    `Daily/<YYYY-MM-DD>.md` ("here are the meetings of this day"). The
    `wikilink_target` matches the meeting note filename without ".md"
    so we can build `[[…]]` links that resolve in Obsidian.

    `participants` carries canonical names (post-`people.toml`
    resolution); the user themselves is recorded as the literal string
    "You" so the lookup logic in `_meetings_for_person()` stays simple.
    """

    session_id: str
    date: str                          # YYYY-MM-DD
    started_at: str                    # ISO 8601 from metadata, possibly empty
    duration_s: float
    title: str                         # display title, with "(untitled - …)" fallback
    wikilink_target: str               # filename-without-extension (e.g. "2026-05-21 Benny catchup")
    participants: list[str] = field(default_factory=list)
    # Lowercase-comparison list of topics tagged on this meeting.
    # Source: the session's `.topics.json` (one of the artifacts
    # written by `summarize_session()`). Empty when the session has
    # not been re-summarized with the new topic-aware prompt yet.
    topics: list[str] = field(default_factory=list)


def _meeting_title_for_ref(session_id: str, raw_title: str) -> str:
    """Mirror of the title rendered into the meeting filename.

    Keeps wikilink targets and the visible titles in sync. Empty raw
    titles become "(untitled - <short_id>)" so each untitled meeting
    has a unique, stable label even when several happen on the same
    day.
    """
    rt = (raw_title or "").strip()
    if rt:
        return rt
    short_id = session_id.replace("session_", "")
    return f"(untitled - {short_id})"


def _load_session_topics(session_dir: Path, session_id: str) -> list[str]:
    """Return the topics list persisted by `summarize_session()` for a session.

    Reads `<session_dir>/<session_id>.topics.json`, which is a flat
    JSON list of topic name strings. Tolerates:
      - missing file (older sessions not yet re-summarized) → []
      - corrupt / non-list JSON → [] with a swallowed error
      - non-string entries → filtered out

    Topics are stripped and de-duplicated case-insensitively so the
    upstream graph stays clean even if the LLM emits "AWS migration"
    and "AWS Migration" in the same response.
    """
    path = session_dir / f"{session_id}.topics.json"
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def _build_meeting_ref(
    entry: Any,
    *,
    sessions_root: Path | None = None,
) -> MeetingRef:
    """Build a MeetingRef from a `storage.SessionListEntry`.

    `entry.participants` is already canonicalized through `people.toml`
    by `list_sessions()` — we don't re-resolve here. The wikilink target
    is computed the same way `_meeting_filename()` computes the file
    name, minus the ".md" extension.

    When `sessions_root` is provided, also loads the session's topics
    list (best-effort) so the cross-session topic index can be built
    without re-walking sessions later.
    """
    title = _meeting_title_for_ref(entry.session_id, entry.meeting_title)
    date = entry.date or _date_from_session_id(entry.session_id) or "0000-00-00"
    target = f"{date} {_safe_filename(title)}"
    topics: list[str] = []
    if sessions_root is not None:
        try:
            sdir = resolve_session_dir(
                sessions_root, entry.session_id, must_exist=False
            )
            topics = _load_session_topics(sdir, entry.session_id)
        except Exception:  # noqa: BLE001 — never let topic IO break list_sessions
            topics = []
    return MeetingRef(
        session_id=entry.session_id,
        date=date,
        started_at=entry.started_at or "",
        duration_s=float(entry.duration_s or 0.0),
        title=title,
        wikilink_target=target,
        participants=list(entry.participants or []),
        topics=topics,
    )


def _load_meeting_index(
    sessions_root: Path,
    people_path: Path,
) -> list[MeetingRef]:
    """Scan every session under `sessions_root` and return MeetingRefs.

    Delegated to `storage.list_sessions()` so we reuse the exact same
    title/date/participant resolution that powers `--list-sessions` —
    including alias collapsing via the cross-session people catalog.
    Sorted most-recent-first (matching `list_sessions()`'s contract).
    """
    from .storage import list_sessions

    entries = list_sessions(sessions_root, people_path=people_path)
    return [_build_meeting_ref(e, sessions_root=sessions_root) for e in entries]


def _meetings_for_person(
    meetings: list[MeetingRef],
    canonical: str,
) -> list[MeetingRef]:
    """Return every meeting whose participants include `canonical`.

    Case-insensitive match against the (already-canonicalized)
    participant names. The "You" pseudo-participant is intentionally
    excluded: the recorder is not a node in their own graph.
    """
    needle = canonical.strip().lower()
    if not needle or needle == "you":
        return []
    out: list[MeetingRef] = []
    for m in meetings:
        for p in m.participants:
            if p.strip().lower() == needle:
                out.append(m)
                break
    return out


def _meetings_for_topic(
    meetings: list[MeetingRef],
    topic: str,
) -> list[MeetingRef]:
    """Return every meeting tagged with `topic` (case-insensitive).

    Matches against the (raw, as-written) topic strings stored in the
    session's `.topics.json`. Topic equality is purely case-folded —
    we do NOT do fuzzy matching here because the topic-reuse policy
    lives in the LLM prompt; if the model produced two near-duplicate
    spellings the user can either merge them in their vault or
    `--re-summarize` to consolidate.

    Sorted most-recent-first to match `list_sessions()`'s default.
    """
    needle = topic.strip().casefold()
    if not needle:
        return []
    out: list[MeetingRef] = []
    for m in meetings:
        for t in m.topics:
            if t.strip().casefold() == needle:
                out.append(m)
                break
    return out


def _meetings_for_date(meetings: list[MeetingRef], date: str) -> list[MeetingRef]:
    """Return every meeting that happened on `date` (YYYY-MM-DD), in time order."""
    if not date:
        return []
    bucket = [m for m in meetings if m.date == date]
    # `list_sessions()` returns DESC; flip to ASC for the daily so the
    # log reads top-to-bottom chronologically. Use `started_at` when
    # available (with the time component) and fall back to session_id
    # so untitled sessions still sort deterministically.
    bucket.sort(key=lambda m: (m.started_at or m.session_id))
    return bucket


# ---------- Managed-section helper ----------


def _managed_markers(name: str) -> tuple[str, str]:
    """Return the `(start, end)` HTML comment markers for `name`.

    Centralized so the exact wording lives in one place — if we ever
    need to rename the namespace (currently `jarvis:managed:`), no
    existing markup gets orphaned.
    """
    return (
        f"<!-- jarvis:managed:start:{name} -->",
        f"<!-- jarvis:managed:end:{name} -->",
    )


def _replace_managed_section(text: str, name: str, body: str) -> str:
    """Return `text` with the `[start … end]` block named `name` replaced.

    Behavior:
      - If both markers are found and `start` precedes `end`, replace
        the contents (everything between them, exclusive) with `body`,
        keeping the markers themselves intact.
      - If the markers are missing or out of order, **append** a fresh
        managed block at the end of `text` (preceded by a blank line
        for readability). This is what makes the export idempotent
        when the user later removes / corrupts the markers by hand:
        we re-add them rather than refusing to write.

    `body` is wrapped to make sure exactly one newline separates it
    from each marker, so re-running the export doesn't grow blank
    lines unboundedly.
    """
    start, end = _managed_markers(name)
    start_idx = text.find(start)
    end_idx = text.find(end, start_idx + len(start)) if start_idx != -1 else -1

    new_block = f"{start}\n{body.strip()}\n{end}"

    if start_idx != -1 and end_idx != -1:
        return text[:start_idx] + new_block + text[end_idx + len(end):]

    sep = "\n\n" if text and not text.endswith("\n") else ("\n" if text else "")
    return text + sep + new_block + "\n"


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
    architecture_md: str = ""
    architecture: dict[str, Any] = field(default_factory=dict)
    bookmarks: list[dict[str, Any]] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)              # raw strings, post-LLM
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


def _load_json_object(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return data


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
    me_name: str = "",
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
        # Drop the Unknown sentinel: it means "the diarizer mixed several
        # voices and the user couldn't identify them", so it is neither a
        # real participant nor a catalog entry. Letting it through would
        # create a `[[Unknown]]` wikilink and a People note for it.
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
        if p.is_self:
            # The recorder is also reachable under the internal role keys —
            # segments can still carry the raw "you"/"self" labels when no
            # me-name was configured.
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
    """Like `_name_to_participant_index` but also includes non-participants.

    Why: action items and decisions often *mention* people who weren't
    in the meeting (e.g. "Add a comment to Benny" said by you when
    Benny wasn't on the call). We still want those mentions to become
    `[[Benny]]` wikilinks in Obsidian so the graph stays connected.

    The trick is: those non-participant names exist in `people.toml`
    but not in the per-session `participants` list. We fabricate a
    lightweight `Participant` for each catalog entry so the same
    `_wikilink_name()` machinery works uniformly — `is_self` stays
    `False` (the catalog never contains "You" by convention), and
    aliases come straight from the Person.

    Participants take precedence over catalog-only entries: if "Bob"
    is both a meeting participant AND a catalog alias for someone
    else (rare but possible), the participant version wins because
    it has the correct alias resolution for this session.
    """
    out = _name_to_participant_index(participants)
    for person in people_catalog.values():
        # Fabricate a stand-in. `aliases` mirrors the catalog so
        # `_wikilink_name()` falls through to `_wikilink()` which
        # uses display_name. `is_self=False` because the catalog
        # never represents the recorder.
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


# Regex that finds existing `[[wikilinks]]` so we don't double-link
# inside them. Non-greedy + a closing-bracket-free character class
# keeps it safe even when wikilinks are stacked next to each other
# (`[[A]][[B]]` shouldn't get caught as one big match).
_WIKILINK_GUARD_RE = re.compile(r"\[\[[^\[\]]+\]\]")


def _wikilink_names_in_text(
    text: str,
    lookup: dict[str, Participant],
) -> str:
    """Auto-wikilink participant names found inside a free-form text.

    Scans `text` for substrings matching any name registered in
    `lookup` (case-insensitive, word-boundary) and replaces them with
    a wikilink via `_wikilink_name()`. The recorder ("You") is rendered
    as bold **You** (not wikilinked), matching the rest of the exporter.

    Design choices:

    - **Longest match wins.** Names are tried longest-first so
      "Mary Ann Smith" links before "Mary" or "Ann" inside the same
      run of text. Without this, the obvious alphabetical/insertion
      ordering would split a 3-word name into three separate links.
    - **Word boundaries.** Uses `\\b` so "Bob" doesn't match inside
      "Benny" or "Lobbybob". Side effect: names that start or end
      with non-word chars (rare in human names) won't auto-link;
      those still work as the speaker header in the transcript.
    - **Skips existing wikilinks.** Carves the text into wikilink /
      non-wikilink segments via `_WIKILINK_GUARD_RE` and only
      processes the non-wikilink ones, so re-running the renderer
      doesn't produce `[[[[Benny]]]]`.
    - **Conservative.** Only matches against names registered in
      `lookup` (participants + catalog entries). It does NOT capitalize-
      detect arbitrary words — "Friday" never accidentally becomes
      `[[Friday]]`.

    `lookup` keys are expected lowercased (the convention used by
    `_name_to_participant_index`); the function asserts that on first
    use rather than fixing silently so callers learn the contract.
    """
    if not text or not lookup:
        return text

    # Build one regex with all candidate names as alternations, sorted
    # longest-first. Compiling once per call is fine — the lookup has
    # at most a few dozen entries even with a fully-populated catalog.
    names_sorted = sorted(
        (k for k in lookup if k),
        key=len,
        reverse=True,
    )
    if not names_sorted:
        return text
    pattern_alt = "|".join(re.escape(n) for n in names_sorted)
    name_re = re.compile(rf"\b(?:{pattern_alt})\b", re.IGNORECASE)

    # Carve the text so we don't touch what's already inside `[[...]]`.
    # `re.split` with a capturing group keeps the matched delimiters in
    # the resulting list at odd indices, so we can rebuild the text
    # while only processing the non-wikilink segments.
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
    # The Unknown sentinel never wikilinks, regardless of whether a stale
    # catalog or lookup happens to contain an entry for it. Treat it like
    # an unresolvable raw name so the transcript shows plain **Unknown**.
    if is_unknown_label(raw):
        return "**Unknown**"
    p = lookup.get(key)
    if p is not None:
        return _wikilink(p)
    # A "you" label that didn't resolve to the recorder participant
    # (no [speakers] me configured and no speakers.toml "you" entry)
    # still renders as bold **You** for consistency.
    if key == "you":
        return "**You**"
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


def _architecture_filename(inputs: SessionInputs) -> str:
    """Filename for the standalone architecture note.

    Mirrors `_meeting_filename` but adds a ` (Architecture)` suffix so it
    gets its OWN unique Obsidian basename (no wikilink collision with the
    meeting note) and lives in its own folder.
    """
    return _meeting_filename(inputs)[: -len(".md")] + " (Architecture).md"


_TASK_LINE_RE = re.compile(r"(?m)^- \[([ xX])\] (.+)$")


def _preserve_checked_states(new_body: str, existing_note: str) -> str:
    """Carry user checkbox states across a full-body meeting re-export.

    Meeting notes are rewritten in full on every export, which used to
    reset every action item to `- [ ]` — whatever the user had checked
    off in Obsidian was silently lost. This harvests the `- [x]` task
    lines from the existing note (matched on normalized task text) and
    re-checks them in the freshly rendered body.

    Task text matching is exact-after-normalization: whitespace
    collapsed, casefolded. If Jarvis re-rendered the text (e.g. a
    re-summarize rewrote the wording), the task re-appears unchecked —
    acceptable, since the wording genuinely changed.
    """
    if not existing_note.strip():
        return new_body
    # `_TASK_LINE_RE.findall` yields (marker, text) tuples: keep `- [x]` ones.
    checked = {
        " ".join(t.casefold().split())
        for mark, t in _TASK_LINE_RE.findall(existing_note)
        if mark == "x"
    }
    if not checked:
        return new_body

    def _recheck(m: re.Match) -> str:
        task = " ".join(m.group(2).casefold().split())
        if task in checked:
            return f"- [x] {m.group(2)}"
        return m.group(0)

    return _TASK_LINE_RE.sub(_recheck, new_body)


def _find_existing_meeting(meetings_dir: Path, session_id: str) -> Path | None:
    """Locate an existing meeting note for `session_id` under `meetings_dir`.

    Matches the `session_id` frontmatter field (NOT the filename), and
    searches subfolders too. The exporter used to write to
    `meetings_dir/<filename>` only, so a note the user later moved into
    a subfolder (or renamed) got silently duplicated on re-export.
    Matching by session id makes re-exports update the note in place,
    wherever it lives now.

    Returns the existing path, or `None` when this session has no note
    yet (the caller then uses the default root-level filename).
    """
    if not meetings_dir.exists():
        return None
    quoted = f'session_id: "{session_id}"'
    bare = f"session_id: {session_id}"
    for p in sorted(meetings_dir.rglob("*.md")):
        try:
            head = p.read_text(encoding="utf-8", errors="replace")[:1200]
        except OSError:
            continue
        if quoted in head or bare in head:
            return p
    return None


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
        # Bases/queries group by these (e.g. `month: 2026-09`); cheap to
        # always emit when a date exists.
        lines.append(f"year: {date[:4]}")
        lines.append(f"month: {date[:7]}")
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

    # Topics in frontmatter mirror those in the inline `**Topics:**`
    # line. Stored as bare strings (no `[[…]]`) so Obsidian dataview
    # plugins can query them as plain values; the wikilinks live in
    # the body where they affect the graph.
    topic_names = _canonicalize_topics_list(inputs.topics)
    if topic_names:
        lines.append(f"topics: {_yaml_list(topic_names)}")

    tags = ["meeting"]
    if source_app:
        tags.append(f"source/{_safe_wikilink_text(source_app).lower()}")
    if language:
        tags.append(f"lang/{language}")
    lines.append(f"tags: {_yaml_list(tags)}")
    lines.append("---\n")
    return "\n".join(lines)


def _canonicalize_topics_list(raw: list[str]) -> list[str]:
    """Trim, de-dupe (case-insensitively), and order topics for output.

    Pure helper used by both the frontmatter renderer and the inline
    `**Topics:**` line so they agree on the spelling and the order.
    The first spelling wins ("AWS migration" beats a later "AWS
    Migration"), matching `_load_session_topics()`'s de-dupe behavior.
    """
    out: list[str] = []
    seen: set[str] = set()
    for t in raw or []:
        name = str(t or "").strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def _topic_filename_stem(topic: str) -> str:
    """Return the sanitized filename stem for a topic note.

    Uses the same sanitization as `_safe_filename` so topics with `/`
    or `:` don't blow up on disk, but keeps the original casing so
    "AWS migration" stays "AWS migration" (not "Aws Migration").

    Empty / whitespace-only input returns "" (NOT the "untitled"
    fallback of `_safe_filename`): callers explicitly check for the
    empty string to decide whether to skip writing a topic note.
    Defaulting to "untitled" would silently create
    `Topics/untitled.md` from junk input, which is exactly what we
    don't want.
    """
    trimmed = (topic or "").strip()
    if not trimmed:
        return ""
    return _safe_filename(trimmed)


def _render_topics_inline(
    topics: list[str],
    topics_subdir_enabled: bool,
) -> str:
    """Render the `**Topics:** [[X]] · [[Y]]` line that lives below the title.

    The wikilinks point at ``Topics/<Name>`` so they resolve to the
    standalone topic notes when those exist. When `topics_subdir_enabled`
    is False we still emit the line so the user sees the topics, but
    we use plain Obsidian wikilinks (``[[Name]]``) instead of folder-
    qualified ones — Obsidian will resolve them if any note with that
    name exists elsewhere in the vault, and leave them as unresolved
    refs (visible in graph) otherwise.
    """
    cleaned = _canonicalize_topics_list(topics)
    if not cleaned:
        return ""
    links = []
    for t in cleaned:
        stem = _topic_filename_stem(t)
        if not stem:
            continue
        if topics_subdir_enabled:
            # Folder-qualified wikilink so Obsidian targets exactly our
            # Topics/<X>.md and not a same-named note somewhere else.
            links.append(f"[[Topics/{stem}|{t}]]")
        else:
            links.append(f"[[{stem}|{t}]]")
    if not links:
        return ""
    return "**Topics:** " + " · ".join(links) + "\n"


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
        linked_text = _wikilink_names_in_text(text, lookup)
        bits = [f"- **{d.get('id') or '?'}** — {linked_text}"]
        owner = (d.get("owner") or "").strip() if isinstance(d.get("owner"), str) else ""
        if owner:
            bits.append(f"— owner: {_wikilink_name(owner, lookup)}")
        ts = str(d.get("source_ts") or "").strip()
        if ts:
            bits.append(f"`[{ts}]`")
        parts.append(" ".join(bits))
    parts.append("")
    return "\n".join(parts)


def _render_bookmarks(
    bookmarks: list[dict[str, Any]],
    lookup: dict[str, Participant],
) -> str:
    """Render the bookmarks section with `^bkN` block anchors.

    Each bookmark becomes a bullet with the offset (when available),
    its label, and an Obsidian block anchor so notes elsewhere in the
    vault can deep-link to a specific moment:

        ``[[2026-05-21 Benny catchup#^bk1]]``

    Bookmarks without a `label` or `offset_s` still get an anchor; the
    user can rename them later in Obsidian without breaking links.
    Labels are scanned for participant mentions and auto-wikilinked
    via `_wikilink_names_in_text()` so a bookmark labeled "Benny
    explains pricing" becomes `[[Benny]] explains pricing` in the
    rendered note.
    """
    if not bookmarks:
        return ""
    parts = ["## Bookmarks", ""]
    for i, bm in enumerate(bookmarks, start=1):
        bits = [f"- "]
        offset_s = bm.get("offset_s")
        if isinstance(offset_s, (int, float)) and offset_s > 0:
            bits.append(f"`[{_format_hms(float(offset_s))}]` ")
        ts = str(bm.get("ts") or "").strip()
        if ts and not (isinstance(offset_s, (int, float)) and offset_s > 0):
            bits.append(f"`{ts}` ")
        label = str(bm.get("label") or "").strip()
        if label:
            bits.append(_wikilink_names_in_text(label, lookup))
        else:
            bits.append("_(no label)_")
        bits.append(f" ^bk{i}")
        parts.append("".join(bits))
    parts.append("")
    return "\n".join(parts)


def _render_action_items(
    actions: list[dict[str, Any]],
    lookup: dict[str, Participant],
    auto_check_others_tasks: bool = True,
) -> str:
    r"""Render action items as Obsidian-Tasks-compatible checkboxes.

    Syntax: ``- [ ] <task> [due:: <date>] — [[Assignee]] `[ts]` ``.
    The ``[due:: ...]`` inline field is what the Tasks plugin reads, so
    the user gets a unified TODO view across all their meetings for
    free, without us shipping the plugin ourselves.

    The vault is personal: nobody else can check off tasks in it, so
    tasks assigned to OTHERS would sit `- [ ]` forever and re-flood
    the "not done" views. With `auto_check_others` (default on) they
    are rendered pre-checked — informational, invisible to `not done`
    queries. The user's own tasks (and unassigned ones, which the user
    has to triage) stay `- [ ]`.
    """
    if not actions:
        return ""
    parts = ["## Action items", ""]
    for a in actions:
        task = str(a.get("task") or "").strip()
        if not task:
            continue
        assignee = (a.get("assignee") or "").strip() if isinstance(a.get("assignee"), str) else ""
        mine = not assignee
        if assignee:
            participant = lookup.get(assignee.casefold())
            mine = (
                participant is None and assignee.casefold() == "you"
            ) or (participant is not None and participant.is_self)
        mark = "x" if (auto_check_others_tasks and not mine) else " "
        linked_task = _wikilink_names_in_text(task, lookup)
        bits = [f"- [{mark}] {linked_task}"]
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


def _render_architecture_section(
    architecture: dict[str, Any],
    architecture_md: str,
    lookup: dict[str, Participant],
) -> str:
    """Render the architecture second-pass output into stable Obsidian markdown."""
    if not architecture:
        return architecture_md.strip() + "\n" if architecture_md.strip() else ""

    parts = ["## Architecture", ""]

    topics = _dict_items(architecture.get("architecture_topics"))
    if topics:
        parts.extend(["### Architecture Topics", ""])
        for item in topics:
            title = str(item.get("title") or "").strip()
            summary = str(item.get("summary") or "").strip()
            if not title and not summary:
                continue
            bits = [f"- **{item.get('id') or '?'}**"]
            if title:
                bits.append(f"— {_wikilink_names_in_text(title, lookup)}")
            if summary:
                bits.append(f"— {_wikilink_names_in_text(summary, lookup)}")
            _append_architecture_metadata(bits, item, lookup)
            parts.append(" ".join(bits))
        parts.append("")

    decisions = _dict_items(architecture.get("architecture_decisions"))
    if decisions:
        parts.extend(["### Decisions And Pending Decisions", ""])
        for item in decisions:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            bits = [
                f"- **{item.get('id') or '?'}**",
                f"— {_wikilink_names_in_text(text, lookup)}",
            ]
            status = str(item.get("status") or "").strip()
            if status:
                bits.append(f"— status: {status}")
            rationale = str(item.get("rationale") or "").strip()
            if rationale:
                bits.append(f"— {_wikilink_names_in_text(rationale, lookup)}")
            _append_architecture_metadata(bits, item, lookup)
            parts.append(" ".join(bits))
        parts.append("")

    risks = _dict_items(architecture.get("risks"))
    if risks:
        parts.extend(["### Risks And Trade-offs", ""])
        for item in risks:
            risk = str(item.get("risk") or "").strip()
            if not risk:
                continue
            bits = [
                f"- **{item.get('id') or '?'}**",
                f"— {_wikilink_names_in_text(risk, lookup)}",
            ]
            impact = str(item.get("impact") or "").strip()
            if impact:
                bits.append(f"— impact: {_wikilink_names_in_text(impact, lookup)}")
            mitigation = str(item.get("mitigation") or "").strip()
            if mitigation:
                bits.append(
                    f"— mitigation: {_wikilink_names_in_text(mitigation, lookup)}"
                )
            _append_architecture_metadata(bits, item, lookup)
            parts.append(" ".join(bits))
        parts.append("")

    tasks = _dict_items(architecture.get("architecture_tasks"))
    if tasks:
        parts.extend(["### Architecture Tasks", ""])
        for item in tasks:
            task = str(item.get("task") or "").strip()
            if not task:
                continue
            bits = [f"- [ ] {_wikilink_names_in_text(task, lookup)}"]
            priority = str(item.get("priority") or "").strip()
            if priority:
                bits.append(f"[priority:: {priority}]")
            due = str(item.get("due") or "").strip()
            if due:
                bits.append(f"[due:: {due}]")
            rationale = str(item.get("rationale") or "").strip()
            if rationale:
                bits.append(f"— {_wikilink_names_in_text(rationale, lookup)}")
            _append_architecture_metadata(bits, item, lookup)
            parts.append(" ".join(bits))
        parts.append("")

    questions = _dict_items(architecture.get("open_questions"))
    if questions:
        parts.extend(["### Open Questions", ""])
        for item in questions:
            question = str(item.get("question") or "").strip()
            if not question:
                continue
            bits = [
                f"- **{item.get('id') or '?'}**",
                f"— {_wikilink_names_in_text(question, lookup)}",
            ]
            why = str(item.get("why_it_matters") or "").strip()
            if why:
                bits.append(f"— {_wikilink_names_in_text(why, lookup)}")
            _append_architecture_metadata(bits, item, lookup)
            parts.append(" ".join(bits))
        parts.append("")

    return "\n".join(parts).rstrip() + "\n"


def _dict_items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _append_architecture_metadata(
    bits: list[str],
    item: dict[str, Any],
    lookup: dict[str, Participant],
) -> None:
    evidence = str(item.get("evidence") or "").strip()
    if evidence:
        bits.append(f"— evidence: {evidence}")
    owner = str(item.get("owner") or "").strip()
    if owner:
        bits.append(f"— owner: {_wikilink_name(owner, lookup)}")
    ts = str(item.get("source_ts") or "").strip()
    if ts:
        bits.append(f"`[{ts}]`")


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
    topics_subdir_enabled: bool = True,
    people_catalog: dict[str, Person] | None = None,
    auto_check_others_tasks: bool = True,
) -> str:
    """Compose the full markdown body of one meeting note.

    `people_catalog` lets us auto-wikilink mentions of non-participant
    people (e.g. "Add a comment to Benny" said by you when Benny
    wasn't on the call). When `None`, only meeting participants are
    linkable inside free-form text fields.
    """
    # Transcript turn headers are STRICTLY participants — we never
    # want to rewrite a SPEAKER label to someone who wasn't on the
    # call. So keep the narrow lookup for that, and use the extended
    # one (participants + full catalog) for free-form text fields
    # like action item bodies, decision text, and bookmark labels.
    transcript_lookup = _name_to_participant_index(participants)
    body_lookup = (
        _extended_name_lookup(participants, people_catalog)
        if people_catalog is not None
        else transcript_lookup
    )

    title = (inputs.meta.get("meeting_title") or "").strip() or "(untitled meeting)"

    transcript_raw = _extract_transcript_block(inputs.md_path)
    transcript_linked = (
        _wikilink_transcript(transcript_raw, transcript_lookup)
        if transcript_raw else ""
    )

    pieces: list[str] = [
        _render_frontmatter(inputs, participants),
        f"# {title}\n",
        _render_summary_callout(inputs.summary_text),
        _render_topics_inline(inputs.topics, topics_subdir_enabled),
        _render_participants_section(participants),
        _render_decisions(inputs.decisions, body_lookup),
        _render_action_items(
            inputs.action_items, body_lookup, auto_check_others_tasks
        ),
        _render_architecture_section(
            inputs.architecture,
            inputs.architecture_md,
            body_lookup,
        ),
        _render_bookmarks(inputs.bookmarks, body_lookup),
        _embed_transcript(transcript_linked, transcript_mode),
    ]
    return "\n".join(p for p in pieces if p)


def _render_architecture_note(
    inputs: SessionInputs,
    participants: list[Participant],
    people_catalog: dict[str, Person] | None = None,
) -> str:
    """Compose a STANDALONE architecture note that links to its meeting.

    Returns "" when the session has no architecture content, so the caller
    can skip writing a file. The note never touches / duplicates the meeting
    note: it only references it via a `[[wikilink]]`.
    """
    body_lookup = (
        _extended_name_lookup(participants, people_catalog)
        if people_catalog is not None
        else _name_to_participant_index(participants)
    )

    section = _render_architecture_section(
        inputs.architecture,
        inputs.architecture_md,
        body_lookup,
    )
    if not section.strip():
        return ""

    title = (inputs.meta.get("meeting_title") or "").strip() or "(untitled meeting)"
    meeting_ref = _meeting_filename(inputs)[: -len(".md")]
    meeting_wikilink = f"[[{_safe_wikilink_text(meeting_ref)}]]"

    pieces: list[str] = [
        _render_architecture_frontmatter(inputs, meeting_ref),
        f"# Architecture — {title}\n",
        f"> [!info] Source meeting\n> {meeting_wikilink}\n",
        section,
    ]
    return "\n".join(p for p in pieces if p)


def _render_architecture_frontmatter(inputs: SessionInputs, meeting_ref: str) -> str:
    date = _date_from_session_id(inputs.session_id) or ""
    lines = ["---", "type: architecture"]
    lines.append(f"session_id: {inputs.session_id}")
    if date:
        lines.append(f"date: {date}")
    lines.append(f'meeting: "[[{_safe_wikilink_text(meeting_ref)}]]"')
    lines.append("tags:")
    lines.append("  - architecture")
    lines.append("---\n")
    return "\n".join(lines)


# ---------- People note upsert ----------


# Comment dropped just below the closing managed marker on first
# creation. We do NOT write it on every refresh (it lives outside the
# managed block, exactly where the user can keep their own notes), but
# putting it there once nudges new users to discover the contract.
_PEOPLE_FREEFORM_HINT = (
    "<!-- Add your own notes below — Jarvis only refreshes content "
    "between the `jarvis:managed:*` markers above. -->"
)


def _render_person_initial(participant: Participant) -> str:
    """Build the very first version of `People/<canonical>.md`.

    Includes frontmatter (type, aliases, role from the people catalog),
    the H1, an empty managed-meetings block, and a hint comment so the
    user knows where they can safely write their own context. Subsequent
    exports replace only the managed block via `_replace_managed_section`.
    """
    person = participant.person
    aliases: list[str] = []
    if person is not None:
        aliases = [a for a in person.aliases if a]
    elif participant.aliases:
        aliases = list(participant.aliases)
    role = person.role if person is not None else ""

    fm = ["---", "type: person"]
    if aliases:
        fm.append(f"aliases: {_yaml_list(aliases)}")
    if role:
        fm.append(f"role: {_yaml_str(role)}")
    fm.append("---\n")

    start, end = _managed_markers("meetings")
    body = (
        "\n".join(fm)
        + f"\n# {participant.display_name}\n\n"
        + f"{start}\n_(no meetings yet — re-run `--export-obsidian` for a session "
        f"with {participant.display_name} to populate this list.)_\n{end}\n\n"
        + _PEOPLE_FREEFORM_HINT + "\n"
    )
    return body


def _render_meetings_block_body(meetings: list[MeetingRef]) -> str:
    """Build the bullet list that goes inside a person's meetings block.

    Sorted newest-first (matches how `--list-sessions` displays the
    backlog). Each line is `- [[<wikilink>]] — Xm — <date>`; we keep
    the duration in minutes to stay readable when the same person has
    50+ entries.
    """
    if not meetings:
        return (
            "_(no meetings yet — re-run `--export-obsidian` for a session "
            "to populate this list.)_"
        )
    by_recency = sorted(
        meetings,
        key=lambda m: (m.started_at or m.date or m.session_id),
        reverse=True,
    )
    lines = []
    for m in by_recency:
        minutes = int(round((m.duration_s or 0.0) / 60.0))
        bits = [f"- [[{m.wikilink_target}]]"]
        if minutes > 0:
            bits.append(f"— {minutes} min")
        if m.date:
            bits.append(f"— {m.date}")
        lines.append(" ".join(bits))
    return "\n".join(lines)


def _upsert_person_note(
    participant: Participant,
    meetings: list[MeetingRef],
    people_dir: Path,
) -> tuple[Path, bool]:
    """Create-or-refresh one `People/<canonical>.md`.

    Returns `(path, created)` where `created` is True the first time
    we write the file (the CLI uses it to differentiate "✨ Benny.md
    created" from "↻ Benny.md refreshed"). The managed `meetings`
    block is always rewritten; everything outside it is preserved
    untouched so the user's hand-written context stays put.
    """
    fname = _safe_filename(participant.display_name) + ".md"
    target = people_dir / fname
    created = not target.exists()

    if created:
        text = _render_person_initial(participant)
    else:
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as e:
            raise ObsidianExportError(
                f"Could not read existing person note {target}: {e}"
            ) from e

    body = _render_meetings_block_body(meetings)
    text = _replace_managed_section(text, "meetings", "## Meetings\n\n" + body)

    try:
        target.write_text(text, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write person note {target}: {e}"
        ) from e
    return target, created


# ---------- Daily note upsert ----------


@dataclass
class DailyStats:
    """Aggregate numbers across every meeting that happened on one date.

    Computed by `_collect_daily_stats()` and rendered into the
    `stats` managed block of a Daily note. None of these are
    derived from the LLM at aggregation time — we read what's
    already on disk from `<session>.decisions.json`,
    `<session>.action_items.json`, and `<session>.topics.json`.

    Fields:
        date: ISO YYYY-MM-DD of the bucket.
        meetings_count: how many sessions started on this date.
        total_duration_s: sum of `meta.duration_s` across all meetings.
        decisions_count: total across all `.decisions.json` files.
        action_items_count: total across all `.action_items.json` files.
        user_action_items: list of `(task_text, meeting_wikilink_target)`
            for every action where assignee resolves to "You".
        unique_people: canonical names of every non-self participant
            seen across all meetings, deduped via case-fold.
        time_by_person: canonical_name → total seconds in meetings
            where they participated. NOT talk-time — meeting-duration
            (we don't have per-speaker time slices yet).
        top_topics: list of `(topic, frequency)` sorted by frequency
            DESC then alphabetically, truncated to 3 entries.
    """

    date: str
    meetings_count: int = 0
    total_duration_s: float = 0.0
    decisions_count: int = 0
    action_items_count: int = 0
    user_action_items: list[tuple[str, str]] = field(default_factory=list)
    unique_people: list[str] = field(default_factory=list)
    time_by_person: dict[str, float] = field(default_factory=dict)
    top_topics: list[tuple[str, int]] = field(default_factory=list)


def _collect_daily_stats(
    date: str,
    meetings_on_date: list[MeetingRef],
    sessions_root: Path,
    people_catalog: dict[str, Person] | None = None,
) -> DailyStats:
    """Aggregate decisions, actions, topics, and people across `meetings_on_date`.

    All IO is best-effort: a session with no `.decisions.json` yet
    (unsummarized) contributes zero decisions, not an error. This is
    the same forgiving stance the rest of the exporter takes — Daily
    notes should populate gracefully even when half the day is still
    awaiting `--summarize`.

    `sessions_root` is required to locate the per-session artifact
    files; the cross-session `MeetingRef` doesn't carry enough info
    to find them on its own (we deliberately kept `MeetingRef` light).

    `time_by_person` uses **talk time** (`speakers[*].talk_time_s` from
    the session JSON), not meeting duration. This is the cumulative
    seconds each person actually spent speaking across the day's
    meetings — way more useful than "they attended a meeting of N
    minutes" which is already obvious from the meeting list above.
    Sessions whose `.json` lacks per-speaker timing (legacy / not
    diarized) silently contribute zero to this metric — the section
    just shrinks or disappears, never errors out.

    `people_catalog` is optional. When provided, raw speaker names
    are canonicalized through `resolve_canonical()` so aliases
    collapse to one bucket. Without it we use raw names verbatim.
    """
    stats = DailyStats(
        date=date,
        meetings_count=len(meetings_on_date),
        total_duration_s=sum(m.duration_s or 0.0 for m in meetings_on_date),
    )

    seen_people: dict[str, str] = {}            # casefold → display
    topic_counter: dict[str, int] = {}
    topic_display: dict[str, str] = {}          # casefold → display
    time_display: dict[str, str] = {}           # casefold → canonical display for time_by_person

    for meeting in meetings_on_date:
        # unique_people uses the post-canonicalization participants
        # list from MeetingRef. This is the same set the meeting list
        # above renders, so the counts agree.
        for p in meeting.participants:
            if not p:
                continue
            if p.strip().lower() == "you":
                continue
            key = p.casefold()
            seen_people.setdefault(key, p)

        try:
            sdir = resolve_session_dir(
                sessions_root, meeting.session_id, must_exist=False
            )
        except Exception:  # noqa: BLE001 — never block stats on path glitches
            continue

        # --- Talk time per person ---
        # Crossing two artifacts to get the (name, talk_time) pair:
        #   1. `<id>.json -> speakers[]` has talk_time_s but its
        #      `name` field is the BASELINE at writer-time and is
        #      usually `None` until you run `--label-speakers`.
        #   2. `<id>.speakers.toml` has the LATEST SPEAKER_XX → name
        #      mapping (what `--label-speakers` writes).
        # Joining on `id`/SPEAKER_XX gives us the labels the user
        # actually chose. Sessions diarized but not labeled stay
        # invisible in this section (good — naming "SPEAKER_03" in
        # a daily review is noise).
        speakers_map = _load_speakers_toml(
            sdir / f"{meeting.session_id}.speakers.toml"
        )
        json_path = sdir / f"{meeting.session_id}.json"
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict):
            for entry in data.get("speakers") or []:
                if not isinstance(entry, dict):
                    continue
                role = str(entry.get("role") or "").lower()
                if role == "self":
                    # Skip the recorder — Time-by-person is about
                    # OTHERS, not you (and you talked the most, so
                    # including yourself biases the chart).
                    continue
                speaker_id = str(entry.get("id") or "").strip()
                # Resolve label: speakers.toml first, then the JSON's
                # baseline `name` as fallback. Both can be missing —
                # then we skip (raw SPEAKER_XX is not informative).
                raw_name = (
                    speakers_map.get(speaker_id)
                    or entry.get("name")
                    or ""
                )
                if not isinstance(raw_name, str) or not raw_name.strip():
                    continue
                if raw_name.strip().lower() == "you":
                    continue
                try:
                    secs = float(entry.get("talk_time_s") or 0.0)
                except (TypeError, ValueError):
                    secs = 0.0
                if secs <= 0:
                    continue
                # Canonicalize through the catalog so aliases collapse
                # to one bucket. Falls back to the raw name when the
                # catalog is absent (matches resolve_canonical's
                # second return being None).
                if people_catalog is not None:
                    canonical, _ = resolve_canonical(raw_name, people_catalog)
                    display = canonical or raw_name
                else:
                    display = raw_name
                tkey = display.casefold()
                time_display.setdefault(tkey, display)
                stats.time_by_person[tkey] = (
                    stats.time_by_person.get(tkey, 0.0) + secs
                )

        decisions = _load_json_list(sdir / f"{meeting.session_id}.decisions.json")
        stats.decisions_count += len(decisions)

        actions = _load_json_list(sdir / f"{meeting.session_id}.action_items.json")
        stats.action_items_count += len(actions)
        for a in actions:
            task = str(a.get("task") or "").strip()
            assignee = (
                a.get("assignee") or ""
                if isinstance(a.get("assignee"), str) else ""
            ).strip()
            # An action item belongs in the user's pending bucket when
            # the LLM tagged the recorder as the assignee. We match
            # case-insensitively against the literal "You" / "you".
            if task and assignee.lower() == "you":
                stats.user_action_items.append(
                    (task, meeting.wikilink_target)
                )

        for raw in _load_session_topics(sdir, meeting.session_id):
            t = raw.strip()
            if not t:
                continue
            tkey = t.casefold()
            topic_display.setdefault(tkey, t)
            topic_counter[tkey] = topic_counter.get(tkey, 0) + 1

    # Render-friendly sorted views. People go alphabetical by display;
    # time_by_person stays a dict keyed by casefold for stable lookup
    # at render time. We stash the display map into a private attr so
    # the renderer can show "Benny" rather than "benny".
    stats.unique_people = sorted(seen_people.values(), key=str.casefold)
    stats._time_display = time_display  # type: ignore[attr-defined]

    # Top topics: sort by (-freq, alpha) so ties break deterministically.
    sorted_topics = sorted(
        topic_counter.items(),
        key=lambda kv: (-kv[1], topic_display[kv[0]].casefold()),
    )
    stats.top_topics = [
        (topic_display[k], v) for k, v in sorted_topics[:3]
    ]
    return stats


def _render_daily_stats_block_body(
    stats: DailyStats,
    lookup: dict[str, Participant] | None = None,
) -> str:
    """Format the inside of the `stats` managed block.

    Layout is dense by design: a Daily note already has the meeting
    list above; the stats block sits right under it and should give
    the user a one-glance "how was my day" without scrolling. Empty
    sections (e.g. no action items assigned to you) are omitted.

    `lookup` powers auto-wikilink of names mentioned inside
    user-action-item task texts (so "Add a comment to Benny" becomes
    `Add a comment to [[Benny]]` here too). Skip it for unit tests
    that don't care about linking.
    """
    if stats.meetings_count == 0:
        return "_(no meetings on this date.)_"

    lines: list[str] = ["## Stats", ""]

    total_hms = _format_hms(stats.total_duration_s)
    lines.append(
        f"- **Total meeting time:** {total_hms} "
        f"({stats.meetings_count} meeting{'s' if stats.meetings_count != 1 else ''})"
    )

    if stats.unique_people:
        people_links = ", ".join(
            f"[[{_safe_wikilink_text(p) or p}]]" for p in stats.unique_people
        )
        lines.append(
            f"- **Unique people:** {len(stats.unique_people)} — {people_links}"
        )

    if stats.decisions_count:
        lines.append(f"- **Decisions:** {stats.decisions_count} made")

    if stats.action_items_count:
        bits = f"- **Action items:** {stats.action_items_count} total"
        if stats.user_action_items:
            bits += f" ({len(stats.user_action_items)} assigned to you)"
        lines.append(bits)

    if stats.top_topics:
        topic_links = " · ".join(
            f"[[Topics/{_topic_filename_stem(t)}|{t}]]" + (f" ({n})" if n > 1 else "")
            for t, n in stats.top_topics
        )
        lines.append(f"- **Top topics:** {topic_links}")

    # Talk time per person: emit only when we actually have per-
    # speaker timings (i.e. the section is informative). A degenerate
    # case skipped on purpose: a single meeting where every speaker
    # has identical talk_time_s — vanishingly rare in practice, and
    # not worth a special check.
    if stats.time_by_person:
        by_time = sorted(
            stats.time_by_person.items(),
            key=lambda kv: (-kv[1], kv[0]),
        )
        time_display = getattr(stats, "_time_display", {}) or {}
        lines.append("")
        lines.append("### Talk time per person")
        lines.append("")
        lines.append(
            "_Cumulative talk time across the day's meetings — "
            "actual minutes spoken, not meeting attendance._"
        )
        lines.append("")
        for key, total_s in by_time:
            disp = time_display.get(key, key.title())
            link = f"[[{_safe_wikilink_text(disp) or disp}]]"
            lines.append(f"- {link} — {_format_hms(total_s)}")

    if stats.user_action_items:
        lines.append("")
        lines.append("### Your action items today")
        lines.append("")
        for task, meeting_target in stats.user_action_items:
            # Single-line bullets with a backlink to the source
            # meeting note so the user can mark the checkbox done
            # there (the Daily refreshes on every export and would
            # lose checkbox state). Task text passes through the
            # same name-linker we use in the meeting body so a
            # mention of "Benny" inside the task becomes
            # `[[Benny]]` here too.
            linked_task = (
                _wikilink_names_in_text(task, lookup)
                if lookup is not None else task
            )
            lines.append(f"- {linked_task} — in [[{meeting_target}]]")

    return "\n".join(lines)


def _render_daily_initial(date: str) -> str:
    """Build the very first version of `Daily/<YYYY-MM-DD>.md`.

    Layout: H1 + two managed blocks (`meetings` first, then `stats`)
    followed by the freeform-hint comment. The order is deliberate —
    the meetings list is the primary content you scroll past quickly,
    the stats summary lives just below so a glance at the bottom of
    the auto-section gives "how was my day". The user's own notes
    (mood, journal, tasks) go below the hint, untouched by future
    exports.
    """
    m_start, m_end = _managed_markers("meetings")
    s_start, s_end = _managed_markers("stats")
    return (
        f"---\ndate: {date}\ntags: [daily]\n---\n\n"
        f"# {date}\n\n"
        f"{m_start}\n_(no meetings on this date.)_\n{m_end}\n\n"
        f"{s_start}\n_(no stats yet — run `--export-obsidian` on a "
        f"session for this date.)_\n{s_end}\n\n"
        f"{_PEOPLE_FREEFORM_HINT}\n"
    )


def _render_daily_meetings_block_body(meetings: list[MeetingRef]) -> str:
    """Bullet list for a daily note: `- [[wikilink]] — Xm — Participants`.

    Sorted chronologically (oldest first) so a daily reads like the
    user's actual day. Includes a compact participants tail
    ("[[Bob]], [[Alice]]") which is the cheapest at-a-glance signal
    for "what was this meeting".
    """
    if not meetings:
        return "_(no meetings on this date.)_"
    lines = []
    for m in meetings:
        minutes = int(round((m.duration_s or 0.0) / 60.0))
        bits = [f"- [[{m.wikilink_target}]]"]
        if minutes > 0:
            bits.append(f"— {minutes} min")
        people_links = [
            f"[[{_safe_wikilink_text(p) or p}]]"
            for p in m.participants
            if p and p.lower() != "you"
        ]
        if people_links:
            bits.append(f"— {', '.join(people_links)}")
        lines.append(" ".join(bits))
    return "\n".join(lines)


def _upsert_daily_note(
    date: str,
    meetings_on_date: list[MeetingRef],
    daily_dir: Path,
    stats: DailyStats | None = None,
    stats_lookup: dict[str, Participant] | None = None,
) -> tuple[Path, bool]:
    """Create-or-refresh `Daily/<YYYY-MM-DD>.md` with meetings + stats blocks.

    Same idempotence contract as `_upsert_person_note`: only the
    managed `meetings` and `stats` blocks are rewritten; everything
    outside them is preserved byte-for-byte.

    `stats` is optional so callers that haven't been migrated to the
    new signature still produce a valid daily note — they just leave
    the stats block as-is from whatever was there before (or the
    placeholder seeded by `_render_daily_initial` on creation). When
    provided, the stats block gets a fresh render aggregated across
    the day.
    """
    target = daily_dir / date[:4] / date[:7] / f"{date}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    created = not target.exists()

    if created:
        text = _render_daily_initial(date)
    else:
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as e:
            raise ObsidianExportError(
                f"Could not read existing daily note {target}: {e}"
            ) from e

    body = _render_daily_meetings_block_body(meetings_on_date)
    text = _replace_managed_section(text, "meetings", "## Meetings\n\n" + body)

    if stats is not None:
        stats_body = _render_daily_stats_block_body(stats, lookup=stats_lookup)
        text = _replace_managed_section(text, "stats", stats_body)

    try:
        target.write_text(text, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write daily note {target}: {e}"
        ) from e
    return target, created


# ---------- Topic note upsert ----------


def _render_topic_initial(topic: str) -> str:
    """Build the very first version of `Topics/<Topic>.md`.

    Minimal frontmatter (`type: topic`), H1 with the canonical name,
    an empty managed `synthesis` block (filled by the summarize
    pipeline's topic-synthesis pass), and an empty managed `meetings`
    block. The user can add their own context below the hint (open
    questions, related links, sub-topics they want to track) and it
    survives every future export.
    """
    start, end = _managed_markers("synthesis")
    mstart, mend = _managed_markers("meetings")
    return (
        f"---\ntype: topic\n---\n\n"
        f"# {topic}\n\n"
        f"{start}\n_(no synthesis yet — this fills in as meetings touch "
        f"this topic.)_\n{end}\n\n"
        f"{mstart}\n_(no meetings yet — re-summarize a session that "
        f"touches this topic to populate.)_\n{mend}\n\n"
        f"{_PEOPLE_FREEFORM_HINT}\n"
    )


def _render_topic_meetings_block_body(meetings: list[MeetingRef]) -> str:
    """Bullet list for a topic note: `- [[wikilink]] — Xm — Participants — date`.

    Sorted newest-first like the People list, so the most recent
    discussion of the topic shows up at the top. Participants
    summary (excluding "You") is included so the user can scan who
    was involved in each touchpoint.
    """
    if not meetings:
        return (
            "_(no meetings reference this topic yet — re-summarize a "
            "session and re-run `--export-obsidian` to populate.)_"
        )
    by_recency = sorted(
        meetings,
        key=lambda m: (m.started_at or m.date or m.session_id),
        reverse=True,
    )
    lines = []
    for m in by_recency:
        minutes = int(round((m.duration_s or 0.0) / 60.0))
        bits = [f"- [[{m.wikilink_target}]]"]
        if minutes > 0:
            bits.append(f"— {minutes} min")
        people_links = [
            f"[[{_safe_wikilink_text(p) or p}]]"
            for p in m.participants
            if p and p.lower() != "you"
        ]
        if people_links:
            bits.append(f"— {', '.join(people_links)}")
        if m.date:
            bits.append(f"— {m.date}")
        lines.append(" ".join(bits))
    return "\n".join(lines)


def _load_topic_syntheses(session_dir: Path, session_id: str) -> dict[str, str]:
    """Read `<session>.topic_synthesis.json` written by the summarize
    pipeline's topic-synthesis pass.

    Two shapes, both accepted:
      - current:  `{"topics": {topic: prose}, "assignments": {...}}`
      - legacy:   `{topic: prose}` (flat; early sessions only)

    Missing artifact → empty dict (older sessions, or the synthesis
    pass disabled): topic notes keep whatever synthesis they already
    have, byte-for-byte.
    """
    path = session_dir / f"{session_id}.topic_synthesis.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    if "topics" in data and isinstance(data["topics"], dict):
        data = data["topics"]
    return {str(k): str(v) for k, v in data.items() if str(v).strip()}


def _load_topic_assignments(
    session_dir: Path, session_id: str
) -> dict[str, str]:
    """Read the `assignments` map from `<session>.topic_synthesis.json`.

    Maps topic → project name as classified by the LLM. Missing or
    malformed artifact → empty dict (no assignment is written, the
    topic's `project:` frontmatter stays untouched).
    """
    path = session_dir / f"{session_id}.topic_synthesis.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    assignments = data.get("assignments")
    if not isinstance(assignments, dict):
        return {}
    return {str(k): str(v) for k, v in assignments.items() if str(v).strip()}


def _upsert_topic_note(
    topic: str,
    meetings_on_topic: list[MeetingRef],
    topics_dir: Path,
    *,
    synthesis: str = "",
    project: str = "",
) -> tuple[Path, bool]:
    """Create-or-refresh `Topics/<Topic>.md` with every meeting tagged with it.

    Same idempotence contract as `_upsert_person_note` and
    `_upsert_daily_note`: only the managed `meetings` (and, when a
    synthesis is provided, `synthesis`) blocks are rewritten;
    everything outside is preserved byte-for-byte. The `project:`
    frontmatter line is also machine-maintained, but ONLY when a
    project assignment is provided (from the LLM classification) and
    the note doesn't already declare a project — first write wins, so
    re-classification churn never moves a topic between projects.

    `topic` is the canonical display name (mixed-case allowed —
    "AWS migration"). The filename uses `_topic_filename_stem()` so
    illegal path chars are stripped without altering the visible
    title.

    When `topics_dir` is the empty Path() (config has
    `topics_subdir = ""`) the caller is responsible for not invoking
    this — we still guard with a clear error so misuse is loud.
    """
    if str(topics_dir) in {"", "."}:
        raise ObsidianExportError(
            "Topic notes are disabled (`[export.obsidian].topics_subdir = \"\"`), "
            "but _upsert_topic_note was invoked. This is a bug in the caller; "
            "the export_session_to_obsidian flow should skip topic upserts "
            "when topics_dir is empty."
        )
    stem = _topic_filename_stem(topic)
    if not stem:
        raise ObsidianExportError(
            f"Topic name is empty or unrepresentable on disk: {topic!r}."
        )
    target = topics_dir / f"{stem}.md"
    created = not target.exists()

    if created:
        text = _render_topic_initial(topic)
    else:
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as e:
            raise ObsidianExportError(
                f"Could not read existing topic note {target}: {e}"
            ) from e

    body = _render_topic_meetings_block_body(meetings_on_topic)
    text = _replace_managed_section(text, "meetings", "## Meetings\n\n" + body)
    if synthesis.strip():
        text = _replace_managed_section(
            text, "synthesis", "## Synthesis\n\n" + synthesis.strip()
        )
    if project.strip():
        text = _set_topic_frontmatter_project(text, project.strip())

    try:
        target.write_text(text, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write topic note {target}: {e}"
        ) from e
    return target, created


def _set_topic_frontmatter_project(text: str, project: str) -> str:
    """Set `project: <name>` in the topic note's frontmatter.

    First write wins: if the frontmatter already declares a project
    (from a previous export or a hand edit), it is left untouched —
    this keeps LLM re-classification churn from bouncing topics
    between project hubs. Malformed/absent frontmatter → no-op.
    """
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not m:
        return text
    fm = m.group(1)
    if re.search(r"(?m)^project:", fm):
        return text
    lines = fm.splitlines()
    insert_at = 0
    for i, line in enumerate(lines):
        if line.startswith("type:"):
            insert_at = i + 1
            break
    lines.insert(insert_at, f"project: {project}")
    return f"---\n" + "\n".join(lines) + "\n---\n" + text[m.end():]


def _read_topic_frontmatter_project(note: Path) -> str:
    """`project:` value from a topic note's frontmatter, or "".

    Only the first ~1200 chars are scanned — frontmatter is at the top.
    """
    try:
        text = note.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r"(?m)^project:\s*(.+)$", text[:1200])
    return m.group(1).strip() if m else ""


def _project_membership(
    project_map: dict[str, str], topics_dir: Path
) -> dict[str, str]:
    """Combined topic → project map: static `project_map` (manual config)
    OVERRIDES the `project:` frontmatter each topic carries from the
    LLM's at-birth classification."""
    combined: dict[str, str] = {}
    if str(topics_dir) not in {"", "."} and topics_dir.is_dir():
        for p in topics_dir.glob("*.md"):
            project = _read_topic_frontmatter_project(p)
            if project:
                combined[p.stem] = project
    combined.update(project_map)
    return combined


def _upsert_project_note(
    project: str,
    mapped_topics: list[str],
    all_meetings: list[MeetingRef],
    projects_dir: Path,
) -> tuple[Path, bool]:
    """Create-or-refresh `Projects/<Project>.md`, a hub for one project.

    Two managed blocks: `topics` (every topic assigned to this project
    via `project_map`, with meeting counts) and `meetings` (union of
    those topics' meetings, deduped by session id, newest first).
    Everything between/outside the markers — including the hand-written
    `## Overview` — is preserved byte-for-byte.

    No LLM cost: the hub is assembled purely from the topic machinery.
    """
    if str(projects_dir) in {"", "."}:
        raise ObsidianExportError(
            "Project notes are disabled (`[export.obsidian].projects_subdir "
            '= ""`), but _upsert_project_note was invoked. Bug in caller.'
        )
    stem = _topic_filename_stem(project)
    if not stem:
        raise ObsidianExportError(
            f"Project name is empty or unrepresentable on disk: {project!r}."
        )
    target = projects_dir / f"{stem}.md"
    created = not target.exists()

    if created:
        text = (
            f"---\ntype: project\ntags: [project]\n---\n\n"
            f"# {project}\n\n"
            f"_(Añade aquí una descripción del proyecto — sobrevive a "
            f"los re-exports.)_\n"
        )
    else:
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as e:
            raise ObsidianExportError(
                f"Could not read existing project note {target}: {e}"
            ) from e

    # Topics block: one line per mapped topic with its meeting count.
    topic_lines = []
    for t in sorted(mapped_topics, key=str.casefold):
        n = len(_meetings_for_topic(all_meetings, t))
        unit = "meeting" if n == 1 else "meetings"
        topic_lines.append(f"- [[{t}]] — {n} {unit}")
    text = _replace_managed_section(
        text, "topics", "## Topics\n\n" + "\n".join(topic_lines)
    )

    # Meetings block: union of the mapped topics' meetings, deduped by
    # session id (a meeting can carry several topics of one project).
    seen: set[str] = set()
    union: list[MeetingRef] = []
    for t in mapped_topics:
        for m in _meetings_for_topic(all_meetings, t):
            if m.session_id not in seen:
                seen.add(m.session_id)
                union.append(m)
    text = _replace_managed_section(
        text, "meetings", "## Meetings\n\n"
        + _render_topic_meetings_block_body(union)
    )

    try:
        target.write_text(text, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write project note {target}: {e}"
        ) from e
    return target, created


def _update_decisions_ledger(
    sessions_root: Path,
    paths: "ExportPaths",
    meeting_index: list["MeetingRef"],
    membership: dict[str, str] | None = None,
) -> Path:
    """Maintain `Jarvis/Decisions.md` — a grouped, grep-able decision ledger.

    One line per decision extracted from every session's
    `<id>.decisions.json`, grouped by PROJECT (via the topic→project
    membership) and month, newest first, each line carrying its date,
    the meeting it came from and the topic it belongs to:

        ## Customer Portal
        ### 2026-09
        - 2026-09-23 — decision text — [[meeting]] — [[Topic]]

    The topic syntheses are prose (good for reading, bad for exact
    search); this ledger is the precise keyword surface: grep a term
    and land on the meeting that decided it. Sessions whose topics
    map to no project land in `## General`. Rebuilt from the full
    backlog on every export — idempotent, one managed `decisions`
    block; hand-written prose around it is preserved.
    """
    ref_by_session = {m.session_id: m for m in meeting_index}
    membership = membership or {}
    # {project: {month: [line, ...]}} + latest exact date per project
    tree: dict[str, dict[str, list[str]]] = {}
    latest: dict[str, str] = {}
    if sessions_root.is_dir():
        for session_dir in sorted(sessions_root.iterdir(), reverse=True):
            if not session_dir.is_dir():
                continue
            sid = session_dir.name
            ref = ref_by_session.get(sid)
            if ref is None:
                continue
            decisions_path = session_dir / f"{sid}.decisions.json"
            try:
                data = json.loads(
                    decisions_path.read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                continue
            if not isinstance(data, list):
                continue
            topics: list[str] = []
            try:
                raw_topics = json.loads(
                    (session_dir / f"{sid}.topics.json").read_text(
                        encoding="utf-8"
                    )
                )
                if isinstance(raw_topics, list):
                    topics = [str(t) for t in raw_topics if str(t).strip()]
            except (OSError, ValueError):
                pass
            # Project = the project of the session's FIRST mapped topic.
            project = next(
                (membership[t] for t in topics if t in membership),
                "General",
            )
            topic_link = next(
                (t for t in topics if t in membership), ""
            )
            if not data:
                continue
            month = (ref.date or "")[:7] or "unknown"
            latest[project] = max(latest.get(project, ""), ref.date or "")
            for d in data:
                if not isinstance(d, dict):
                    continue
                text = str(d.get("text") or "").strip()
                if not text:
                    continue
                text = " ".join(text.split())  # one line, always
                line = f"- {ref.date} — {text} — [[{ref.wikilink_target}]]"
                if topic_link:
                    line += f" — [[{topic_link}]]"
                tree.setdefault(project, {}).setdefault(month, []).append(line)

    lines: list[str] = []
    # Projects ordered by their most recent decision; General always last.
    projects = sorted((p for p in tree if p != "General"), key=lambda p: latest.get(p, ""), reverse=True)
    if "General" in tree:
        projects.append("General")
    for project in projects:
        lines.append(f"## {project}")
        lines.append("")
        for month in sorted(tree[project], reverse=True):
            lines.append(f"### {month}")
            lines.append("")
            lines.extend(tree[project][month])
            lines.append("")

    target = paths.jarvis_root / "Decisions.md"
    if target.exists():
        try:
            text = target.read_text(encoding="utf-8")
        except OSError as e:
            raise ObsidianExportError(
                f"Could not read existing decisions ledger {target}: {e}"
            ) from e
    else:
        text = (
            "---\ntags: [index]\ntype: index\n---\n\n"
            "# Decisions — ledger\n\n"
            "> Una línea por decisión, agrupadas por proyecto y mes. "
            "Grep aquí primero: `grep -ri \"término\" Decisions.md`. "
            "El contexto completo vive en la síntesis del topic "
            "(ver el [[Dashboard]]).\n"
        )

    text = _replace_managed_section(
        text, "decisions", "\n".join(lines)
    )
    try:
        target.write_text(text, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write decisions ledger {target}: {e}"
        ) from e
    return target


def _update_index(paths: "ExportPaths") -> Path:
    """Maintain the managed `toc` block of `Jarvis/Index.md`.

    The Index note is the vault's map of content: a compact, always-fresh
    table of Topics (with meeting counts and last-meeting date), People,
    and Meeting subfolder sizes. Only the managed `toc` block is
    rewritten — hand-written prose around it is preserved, same
    idempotence contract as every other upsert. Regenerated on each
    export; a Topics+Meetings walk is sub-second for a few hundred notes.
    """
    lines: list[str] = []

    topics_dir = paths.topics_dir
    if str(topics_dir) not in {"", "."} and topics_dir.exists():
        rows = []
        for p in sorted(topics_dir.glob("*.md")):
            try:
                t = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            start, end = _managed_markers("meetings")
            s = t.find(start)
            block = t[s : t.find(end, s)] if s != -1 else ""
            dates = re.findall(r"\b(20\d{2}-\d{2}-\d{2})\b", block)
            n = len(re.findall(r"(?m)^- \[\[", block))
            unit = "meeting" if n == 1 else "meetings"
            rows.append(
                f"- [[{p.stem}]] — {n} {unit} — last: {max(dates) if dates else '-'}"
            )
        lines.append("## Topics")
        lines.append("")
        lines.extend(rows)

    projects_dir = paths.projects_dir
    if str(projects_dir) not in {"", "."} and projects_dir.exists():
        lines.append("")
        lines.append("## Projects")
        lines.append("")
        lines.extend(
            f"- [[{p.stem}]]" for p in sorted(projects_dir.glob("*.md"))
        )

    people_dir = paths.people_dir
    if people_dir.exists():
        lines.append("")
        lines.append("## People")
        lines.append("")
        lines.extend(
            f"- [[{p.stem}]]" for p in sorted(people_dir.glob("*.md"))
        )

    meetings_dir = paths.meetings_dir
    if meetings_dir.exists():
        lines.append("")
        lines.append("## Meetings")
        lines.append("")
        for d in sorted(meetings_dir.iterdir()):
            if d.is_dir():
                lines.append(
                    f"- [[{d.name}]] — {len(list(d.glob('*.md')))} notes"
                )
        root_n = len(list(meetings_dir.glob("*.md")))
        if root_n:
            lines.append(f"- (root, unfiled) — {root_n} notes")

    for sub in ("Architecture", "Briefings", "Daily"):
        d = paths.jarvis_root / sub
        if not d.exists():
            continue
        lines.append("")
        lines.append(f"## {sub}")
        lines.append("")
        if list(d.glob("*/")):
            # `<year>/<month>/` subfolders (Briefings, Daily); list each
            # month's note count plus the most recent note by basename.
            unit_name = "brief" if sub == "Briefings" else "note"
            for y in sorted(d.glob("*/")):
                months = sorted(y.glob("*/"))
                for mo in months:
                    n = len(list(mo.glob("*.md")))
                    unit = unit_name if n == 1 else f"{unit_name}s"
                    lines.append(f"- {y.name}/{mo.name}/ — {n} {unit}")
            latest = max(
                d.rglob("*.md"), key=lambda p: p.stem, default=None
            )
            if latest:
                lines.append(f"- latest: [[{latest.stem}]]")
        else:
            lines.append(f"- {len(list(d.glob('*.md')))} notes")
    if (paths.jarvis_root / "Decisions.md").exists():
        lines.append("")
        lines.append("## Other")
        lines.append("")
        lines.append("- [[Decisions]] — libro de decisiones (grep-able)")
        lines.append("- [[Tasks]] — action items (Dataview)")
        lines.append("- [[Dashboard]] — vista diaria")

    index_path = paths.jarvis_root / "Index.md"
    if index_path.exists():
        try:
            text = index_path.read_text(encoding="utf-8")
        except OSError as e:
            raise ObsidianExportError(
                f"Could not read existing index note {index_path}: {e}"
            ) from e
    else:
        text = (
            "---\ntags: [index]\ntype: index\n---\n\n"
            "# Jarvis — Map of Content\n\n"
            "> Navega por índice: esta nota primero, luego grep, luego lee "
            "solo lo relevante.\n"
        )

    text = _replace_managed_section(text, "toc", "\n".join(lines))
    try:
        index_path.write_text(text, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write index note {index_path}: {e}"
        ) from e
    return index_path


# ---------- Top-level export ----------


@dataclass
class ExportResult:
    """Summary of what was written. Returned for the CLI to print.

    `people_created` / `people_refreshed` and `daily_*` mirror the
    upsert semantics of the underlying writers: the first time we
    touch a person/date the file is *created*; on subsequent runs only
    the managed block inside it is *refreshed*. The CLI uses this
    split so a re-export feels distinct from a fresh one ("✨" vs "↻").
    """

    session_id: str
    meeting_path: Path
    people_created: list[Path] = field(default_factory=list)
    people_refreshed: list[Path] = field(default_factory=list)
    daily_created: list[Path] = field(default_factory=list)
    daily_refreshed: list[Path] = field(default_factory=list)
    topics_created: list[Path] = field(default_factory=list)
    topics_refreshed: list[Path] = field(default_factory=list)
    projects_created: list[Path] = field(default_factory=list)
    projects_refreshed: list[Path] = field(default_factory=list)
    vault_root: Path = Path()
    index_path: Path | None = None
    decisions_path: Path | None = None


def export_session_to_obsidian(
    cfg: Config,
    session_id: str,
    *,
    sessions_root: Path | None = None,
    vault_override: str | None = None,
    people_path: Path | None = None,
    meeting_index: list[MeetingRef] | None = None,
    paths_override: ExportPaths | None = None,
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
        meeting_index: optional precomputed list of `MeetingRef` covering
            EVERY session under `sessions_root`. The batch driver
            (`export_sessions_to_obsidian`) builds this once and shares
            it across every per-session call so a 200-session run does
            not re-walk the filesystem 200 times. ``None`` → loaded here.
        paths_override: optional precomputed `ExportPaths`. Same
            optimization as `meeting_index`: the batch driver resolves
            paths once and reuses them.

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
    paths = paths_override or resolve_paths(cfg, vault_override=vault_override)

    topics_enabled = bool(cfg.export.obsidian.topics_subdir.strip())
    try:
        paths.meetings_dir.mkdir(parents=True, exist_ok=True)
        paths.people_dir.mkdir(parents=True, exist_ok=True)
        paths.daily_dir.mkdir(parents=True, exist_ok=True)
        if topics_enabled:
            paths.topics_dir.mkdir(parents=True, exist_ok=True)
        projects_enabled = bool(getattr(cfg.export.obsidian, "projects_subdir", "").strip()) and bool(
            getattr(cfg.export.obsidian, "project_map", {})
        )
        if projects_enabled:
            paths.projects_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ObsidianExportError(
            f"Could not create vault directories under {paths.jarvis_root}: {e}"
        ) from e

    resolved_people_path = people_path or default_people_path()
    people_catalog = load_people(resolved_people_path)
    inputs = _load_session_inputs(session_dir, session_id)
    participants = _resolve_participants(
        inputs.speakers_map, people_catalog, me_name=cfg.speakers.me,
    )

    meeting_body = _render_meeting_note(
        inputs,
        participants,
        transcript_mode=cfg.export.obsidian.transcript_mode,
        topics_subdir_enabled=topics_enabled,
        people_catalog=people_catalog,
        auto_check_others_tasks=getattr(
            cfg.export.obsidian, "auto_check_others_tasks", True
        ),
    )
    meeting_path = _find_existing_meeting(
        paths.meetings_dir, inputs.session_id
    ) or (paths.meetings_dir / _meeting_filename(inputs))
    try:
        existing_note = (
            meeting_path.read_text(encoding="utf-8")
            if meeting_path.exists()
            else ""
        )
    except OSError as e:
        raise ObsidianExportError(
            f"Could not read existing meeting note {meeting_path}: {e}"
        ) from e
    meeting_body = _preserve_checked_states(meeting_body, existing_note)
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

    # Cross-session scan — used twice (per-person and per-day). One
    # filesystem walk is enough; for a backlog of a few hundred
    # sessions this is sub-second. In batch mode the caller passes a
    # precomputed index so we don't re-walk per session.
    all_meetings = (
        meeting_index
        if meeting_index is not None
        else _load_meeting_index(sessions_root, resolved_people_path)
    )

    # People notes: one upsert per non-self participant of the session
    # we just exported. Each note shows ALL of that person's meetings
    # (not just this one) so the backlinks list stays current even
    # when older sessions weren't exported through the new code path.
    for p in participants:
        if p.is_self or not p.display_name:
            continue
        person_meetings = _meetings_for_person(all_meetings, p.display_name)
        target, created = _upsert_person_note(p, person_meetings, paths.people_dir)
        if created:
            result.people_created.append(target)
        else:
            result.people_refreshed.append(target)

    # Daily note for the date of this session. Lists every meeting we
    # know about for that day — including ones not exported yet, so a
    # user can see at a glance which still need `--export-obsidian`.
    # Also aggregates per-day stats (total time, top topics, action
    # items assigned to you) by walking each meeting's artifacts.
    session_date = _date_from_session_id(session_id)
    if session_date:
        meetings_today = _meetings_for_date(all_meetings, session_date)
        daily_stats = _collect_daily_stats(
            session_date,
            meetings_today,
            sessions_root,
            people_catalog=people_catalog,
        )
        # The stats block lives in the Daily note, separate from the
        # meeting note's body, so it needs its own name lookup. Reuse
        # the full catalog (participants of THIS session + everyone
        # in people.toml) so action item text like "Add a comment to
        # Benny" gets [[Benny]] even when Benny wasn't in THIS
        # session but was in another of today's meetings.
        stats_lookup = _extended_name_lookup(participants, people_catalog)
        target, created = _upsert_daily_note(
            session_date,
            meetings_today,
            paths.daily_dir,
            stats=daily_stats,
            stats_lookup=stats_lookup,
        )
        if created:
            result.daily_created.append(target)
        else:
            result.daily_refreshed.append(target)

    # Topic notes: one upsert per topic of THIS session. Each note
    # lists every meeting tagged with that topic across the whole
    # backlog, so the graph view shows the full thread of work for
    # a theme (e.g. every "AWS migration" meeting since day one).
    # Only runs when topics_subdir is non-empty in config; otherwise
    # the topics still appear in the meeting note (frontmatter + the
    # `**Topics:**` inline line) but no standalone files are created.
    if topics_enabled and inputs.topics:
        topic_syntheses = _load_topic_syntheses(session_dir, session_id)
        topic_assignments = _load_topic_assignments(session_dir, session_id)
        for raw_topic in _canonicalize_topics_list(inputs.topics):
            topic_meetings = _meetings_for_topic(all_meetings, raw_topic)
            target, created = _upsert_topic_note(
                raw_topic,
                topic_meetings,
                paths.topics_dir,
                synthesis=topic_syntheses.get(raw_topic, ""),
                project=topic_assignments.get(raw_topic, ""),
            )
            if created:
                result.topics_created.append(target)
            else:
                result.topics_refreshed.append(target)

    # Project hub notes: membership = static `project_map` (manual
    # config, highest precedence) UNION the `project:` frontmatter each
    # topic note carries from the LLM's at-birth classification. One
    # upsert per project touched by THIS session, or per project that
    # would otherwise be missing from a cold vault. Same managed-block
    # contract as Topics/People: only managed regions are rewritten.
    if projects_enabled and topics_enabled and inputs.topics:
        membership = _project_membership(
            cfg.export.obsidian.project_map, paths.topics_dir
        )
        session_projects = []
        for raw_topic in _canonicalize_topics_list(inputs.topics):
            project = membership.get(raw_topic)
            if project and project not in session_projects:
                session_projects.append(project)
        for project in session_projects:
            mapped = sorted(t for t, p in membership.items() if p == project)
            target, created = _upsert_project_note(
                project, mapped, all_meetings, paths.projects_dir
            )
            if created:
                result.projects_created.append(target)
            else:
                result.projects_refreshed.append(target)

    # Decision ledger: flat, grep-able one-line-per-decision from every
    # session's `.decisions.json`, grouped by project + month (see docstring).
    membership = (
        _project_membership(cfg.export.obsidian.project_map, paths.topics_dir)
        if topics_enabled
        else {}
    )
    result.decisions_path = _update_decisions_ledger(
        sessions_root, paths, all_meetings, membership=membership
    )

    # Vault Index: refresh after all generated notes exist so its links are
    # correct on the first export as well as on subsequent exports.
    result.index_path = _update_index(paths)

    return result


@dataclass
class ArchitectureExportResult:
    """Outcome of a standalone architecture-note export for one session."""

    session_id: str
    path: Path | None = None     # written note (None when skipped)
    skipped: bool = False        # True when no architecture content exists
    vault_root: Path = Path()


def export_architecture_to_obsidian(
    cfg: Config,
    session_id: str,
    *,
    sessions_root: Path | None = None,
    vault_override: str | None = None,
    people_path: Path | None = None,
    paths_override: ExportPaths | None = None,
) -> ArchitectureExportResult:
    """Export ONLY a standalone architecture note for one session.

    This is intentionally additive and non-destructive: it writes a single
    `Architecture/<date title> (Architecture).md` that links back to the
    meeting note via a wikilink. It NEVER creates or rewrites the meeting,
    people, daily, or topic notes, so it is safe to run against a vault you
    have already organized by hand (no duplication / reorganization).

    Returns a result with ``skipped=True`` (and writes nothing) when the
    session has no architecture artifacts / no architecture content.

    Raises:
        ObsidianExportError: exporter disabled, vault path missing, the
            architecture subdir is disabled, or a filesystem write fails.
        FileNotFoundError: when the session does not exist on disk.
    """
    if not cfg.export.obsidian.enabled:
        raise ObsidianExportError(
            "Obsidian export is disabled "
            "(`[export.obsidian].enabled = false`). Set it to true to use "
            "`--export-architecture`."
        )

    sessions_root = sessions_root or cfg.paths.sessions_dir
    session_dir = resolve_session_dir(sessions_root, session_id, must_exist=True)
    paths = paths_override or resolve_paths(cfg, vault_override=vault_override)

    if not str(paths.architecture_dir):
        raise ObsidianExportError(
            "Standalone architecture notes are disabled "
            "(`[export.obsidian].architecture_subdir = \"\"`). Set a folder "
            "name to use `--export-architecture`."
        )

    resolved_people_path = people_path or default_people_path()
    people_catalog = load_people(resolved_people_path)
    inputs = _load_session_inputs(session_dir, session_id)
    participants = _resolve_participants(
        inputs.speakers_map, people_catalog, me_name=cfg.speakers.me,
    )

    note_body = _render_architecture_note(inputs, participants, people_catalog)
    if not note_body.strip():
        return ArchitectureExportResult(
            session_id=session_id,
            path=None,
            skipped=True,
            vault_root=paths.vault_root,
        )

    try:
        paths.architecture_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ObsidianExportError(
            f"Could not create architecture directory "
            f"{paths.architecture_dir}: {e}"
        ) from e

    note_path = paths.architecture_dir / _architecture_filename(inputs)
    try:
        note_path.write_text(note_body, encoding="utf-8")
    except OSError as e:
        raise ObsidianExportError(
            f"Could not write architecture note to {note_path}: {e}"
        ) from e

    return ArchitectureExportResult(
        session_id=session_id,
        path=note_path,
        skipped=False,
        vault_root=paths.vault_root,
    )


# ---------- Batch export ----------


@dataclass
class BatchExportResult:
    """Aggregate summary for an `export_sessions_to_obsidian()` run.

    Counts at-a-glance plus the raw `ExportResult` per session for
    callers that want to render details. `failures` keeps the
    `(session_id, error_message)` pairs of sessions that errored out
    during the batch so the CLI can list them at the end without
    aborting the whole run.
    """

    vault_root: Path = Path()
    sessions_total: int = 0
    sessions_exported: int = 0
    sessions_failed: int = 0
    meetings_written: int = 0
    people_created_total: int = 0
    people_refreshed_total: int = 0
    daily_created_total: int = 0
    daily_refreshed_total: int = 0
    topics_created_total: int = 0
    topics_refreshed_total: int = 0
    failures: list[tuple[str, str]] = field(default_factory=list)
    results: list[ExportResult] = field(default_factory=list)


def export_sessions_to_obsidian(
    cfg: Config,
    session_ids: list[str],
    *,
    sessions_root: Path | None = None,
    vault_override: str | None = None,
    people_path: Path | None = None,
    on_session: Any = None,
) -> BatchExportResult:
    """Export multiple sessions in one shot, sharing expensive setup.

    Compared to a Python loop calling ``export_session_to_obsidian()`` N
    times, the batch driver:

    - resolves paths once (no `Path.resolve()` per session),
    - loads `people.toml` and `list_sessions()` once,
    - walks the filesystem once to build the cross-session
      `MeetingRef` index,
    - tolerates per-session failures: a bad session is recorded in
      ``result.failures`` and the loop continues.

    `on_session` is an optional callback ``(idx, total, session_id,
    result_or_None, error_or_None)`` invoked after each session. The
    CLI uses it to stream a progress line; tests typically leave it
    `None`. Pass-through to `_load_meeting_index()` makes the whole
    op O(N) in disk reads regardless of how many sessions you export.

    Raises:
        ObsidianExportError: only for setup-level failures (exporter
            disabled, vault path missing, vault directory not creatable).
            Per-session failures are caught and aggregated.
    """
    if not cfg.export.obsidian.enabled:
        raise ObsidianExportError(
            "Obsidian export is disabled "
            "(`[export.obsidian].enabled = false`). Set it to true to "
            "use the batch export, or remove the override to use the "
            "default."
        )

    sessions_root = sessions_root or cfg.paths.sessions_dir
    paths = resolve_paths(cfg, vault_override=vault_override)

    try:
        paths.meetings_dir.mkdir(parents=True, exist_ok=True)
        paths.people_dir.mkdir(parents=True, exist_ok=True)
        paths.daily_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise ObsidianExportError(
            f"Could not create vault directories under {paths.jarvis_root}: {e}"
        ) from e

    resolved_people_path = people_path or default_people_path()
    # ONE cross-session scan covering the whole backlog (not just the
    # session_ids being exported): the per-session writers also need
    # to know about sessions outside the batch so People/Daily notes
    # stay accurate.
    meeting_index = _load_meeting_index(sessions_root, resolved_people_path)

    batch = BatchExportResult(
        vault_root=paths.vault_root,
        sessions_total=len(session_ids),
    )
    total = len(session_ids)
    for idx, session_id in enumerate(session_ids, start=1):
        try:
            r = export_session_to_obsidian(
                cfg,
                session_id,
                sessions_root=sessions_root,
                vault_override=vault_override,
                people_path=resolved_people_path,
                meeting_index=meeting_index,
                paths_override=paths,
            )
        except (ObsidianExportError, FileNotFoundError) as e:
            batch.sessions_failed += 1
            batch.failures.append((session_id, str(e)))
            if callable(on_session):
                try:
                    on_session(idx, total, session_id, None, e)
                except Exception:  # noqa: BLE001 — callback errors are user-bugs, not ours
                    pass
            continue
        batch.sessions_exported += 1
        batch.meetings_written += 1
        batch.people_created_total += len(r.people_created)
        batch.people_refreshed_total += len(r.people_refreshed)
        batch.daily_created_total += len(r.daily_created)
        batch.daily_refreshed_total += len(r.daily_refreshed)
        batch.topics_created_total += len(r.topics_created)
        batch.topics_refreshed_total += len(r.topics_refreshed)
        batch.results.append(r)
        if callable(on_session):
            try:
                on_session(idx, total, session_id, r, None)
            except Exception:  # noqa: BLE001
                pass
    return batch


__all__ = [
    "ArchitectureExportResult",
    "BatchExportResult",
    "ExportPaths",
    "ExportResult",
    "MeetingRef",
    "ObsidianExportError",
    "export_architecture_to_obsidian",
    "export_session_to_obsidian",
    "export_sessions_to_obsidian",
    "resolve_paths",
]
