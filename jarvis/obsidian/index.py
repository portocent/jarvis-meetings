"""Cross-session meeting indexing, backlinks queries, and daily stats aggregation."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..people import Person, resolve_canonical
from ..storage import resolve_session_dir
from .managed import _managed_markers, _replace_managed_section
from .paths import ExportPaths, ObsidianExportError, _safe_filename


@dataclass
class MeetingRef:
    """A pointer to one meeting note we either wrote or could write."""

    session_id: str
    date: str                          # YYYY-MM-DD
    started_at: str                    # ISO 8601 from metadata, possibly empty
    duration_s: float
    title: str                         # display title, with "(untitled - …)" fallback
    wikilink_target: str               # filename-without-extension
    participants: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    workstream: str = ""


@dataclass
class DailyStats:
    """Aggregated metrics across all meetings on a single date."""

    date: str
    meetings_count: int = 0
    total_duration_s: float = 0.0
    decisions_count: int = 0
    action_items_count: int = 0
    user_action_items: list[tuple[str, str]] = field(default_factory=list)
    unique_people: list[str] = field(default_factory=list)
    time_by_person: dict[str, float] = field(default_factory=dict)
    top_topics: list[tuple[str, int]] = field(default_factory=list)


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


def read_active_initiatives(paths: Any) -> list[str]:
    """Names of `Initiatives/*.md` notes whose frontmatter has
    `type: initiative` and `status: active` (Working Helper creates them)."""
    d = paths.initiatives_dir
    if str(d) in {"", "."} or not d.is_dir():
        return []
    names: list[str] = []
    for note in sorted(d.glob("*.md")):
        try:
            text = note.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not text.startswith("---"):
            continue
        front = text[3:].split("\n---", 1)[0]
        if re.search(r"(?m)^type:\s*initiative\s*$", front) and re.search(
            r"(?m)^status:\s*active\s*$", front
        ):
            names.append(note.stem)
    return names


def _format_hms(total_seconds: float) -> str:
    """Format seconds as `HH:MM:SS` (e.g. `00:20:34`)."""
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


def _meeting_title_for_ref(session_id: str, raw_title: str) -> str:
    """Mirror of the title rendered into the meeting filename."""
    rt = (raw_title or "").strip()
    if rt:
        return rt
    short_id = session_id.replace("session_", "")
    return f"(untitled - {short_id})"


def _load_session_topics(session_dir: Path, session_id: str) -> list[str]:
    """Return the topics list persisted by `summarize_session()` for a session."""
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
    """Build a MeetingRef from a `storage.SessionListEntry`."""
    title = _meeting_title_for_ref(entry.session_id, entry.meeting_title)
    date = entry.date or _date_from_session_id(entry.session_id) or "0000-00-00"
    target = f"{date} {_safe_filename(title)}"
    topics: list[str] = []
    workstream = ""
    if sessions_root is not None:
        try:
            sdir = resolve_session_dir(
                sessions_root, entry.session_id, must_exist=False
            )
            topics = _load_session_topics(sdir, entry.session_id)
            meta = _load_json_object(sdir / f"{entry.session_id}.json")
            meta = meta.get("metadata") or {}
            workstream = str(meta.get("workstream") or "").strip()
        except Exception:  # noqa: BLE001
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
        workstream=workstream,
    )


def _inherit_workstreams(refs: list[MeetingRef]) -> None:
    """A recurring meeting joins the workstream of its latest earlier
    session with the same title, so series need no per-meeting tagging."""
    by_title: dict[str, str] = {}
    for r in sorted(refs, key=lambda r: r.session_id):
        key = r.title.strip().casefold()
        if r.workstream:
            by_title[key] = r.workstream
        elif not key.startswith("(untitled"):
            r.workstream = by_title.get(key, "")


def _note_stems_by_session(meetings_dir: Path) -> dict[str, str]:
    """`session_id` → actual meeting-note stem, read from frontmatter.

    Notes renamed or moved in Obsidian keep their `session_id`, so links
    built from the stored title would dangle; this map wins over it.
    """
    out: dict[str, str] = {}
    if str(meetings_dir) in {"", "."} or not meetings_dir.is_dir():
        return out
    for p in meetings_dir.rglob("*.md"):
        try:
            head = p.read_text(encoding="utf-8", errors="replace")[:1200]
        except OSError:
            continue
        m = re.search(r'(?m)^session_id:\s*"?([^"\n]+)"?\s*$', head)
        if m:
            out[m.group(1).strip()] = p.stem
    return out


def _load_meeting_index(
    sessions_root: Path,
    people_path: Path,
    meetings_dir: Path | None = None,
    also: set[str] | None = None,
) -> list[MeetingRef]:
    """Scan every session under `sessions_root` and return MeetingRefs.

    With `meetings_dir`, sessions without a meeting note (deleted in
    Obsidian, never exported) are left out, since a link to them would
    dangle; `also` keeps the ones a batch export is about to write.
    """
    from ..storage import list_sessions

    entries = list_sessions(sessions_root, people_path=people_path)
    refs = [_build_meeting_ref(e, sessions_root=sessions_root) for e in entries]
    _inherit_workstreams(refs)
    if meetings_dir is None:
        return refs
    stems = _note_stems_by_session(meetings_dir)
    keep = also or set()
    refs = [r for r in refs if r.session_id in stems or r.session_id in keep]
    for r in refs:
        r.wikilink_target = stems.get(r.session_id, r.wikilink_target)
    return refs


def _meetings_for_person(
    meetings: list[MeetingRef],
    canonical: str,
) -> list[MeetingRef]:
    """Return every meeting whose participants include `canonical`."""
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
    """Return every meeting tagged with `topic` (case-insensitive)."""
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
    """Return every meeting that happened on `date` (YYYY-MM-DD), in time order.

    `list_sessions()` returns DESC; flip to ASC so the daily note reads
    top-to-bottom chronologically. Falls back to `session_id` when a
    meeting has no `started_at`, so untitled/legacy sessions still sort
    deterministically *among* the real timestamps instead of jumping to
    the top of the day.
    """
    if not date:
        return []
    bucket = [m for m in meetings if m.date == date]
    bucket.sort(key=lambda m: (m.started_at or m.session_id))
    return bucket


def _collect_daily_stats(
    date: str,
    meetings_on_date: list[MeetingRef],
    sessions_root: Path,
    people_catalog: dict[str, Person] | None = None,
    task_format: str = "legacy",
    me_name: str = "",
) -> DailyStats:
    """Aggregate decisions, actions, topics, and people across `meetings_on_date`.

    With ``task_format="structured"`` your tasks follow the exporter's
    `kind` rule: assigned to you (``You`` or `me_name`) or unassigned.
    """
    stats = DailyStats(
        date=date,
        meetings_count=len(meetings_on_date),
        total_duration_s=sum(m.duration_s or 0.0 for m in meetings_on_date),
    )

    seen_people: dict[str, str] = {}
    topic_counter: dict[str, int] = {}
    topic_display: dict[str, str] = {}
    time_display: dict[str, str] = {}

    for meeting in meetings_on_date:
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
        except Exception:  # noqa: BLE001
            continue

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
                    continue
                speaker_id = str(entry.get("id") or "").strip()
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
            mine = assignee.lower() == "you" or (
                task_format == "structured"
                and (not assignee or assignee.casefold() == me_name.casefold())
            )
            if task and mine:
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

    stats.unique_people = sorted(seen_people.values(), key=str.casefold)
    stats._time_display = time_display  # type: ignore[attr-defined]

    sorted_topics = sorted(
        topic_counter.items(),
        key=lambda kv: (-kv[1], topic_display[kv[0]].casefold()),
    )
    stats.top_topics = [
        (topic_display[key], count) for key, count in sorted_topics[:3]
    ]

    return stats

def _update_index(paths: ExportPaths) -> Path:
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
                    f"- {d.name}/ — {len(list(d.glob('*.md')))} notes"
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
