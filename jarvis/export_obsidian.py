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

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config
from .obsidian.architecture import (
    _append_architecture_metadata,
    _dict_items,
    _render_architecture_frontmatter,
    _render_architecture_note,
    _render_architecture_section,
)
from .obsidian.daily import (
    _render_daily_initial,
    _render_daily_meetings_block_body,
    _render_daily_stats_block_body,
    _upsert_daily_note,
)
from .obsidian.index import (
    DailyStats,
    MeetingRef,
    _build_meeting_ref,
    _collect_daily_stats,
    _date_from_session_id,
    _format_hms,
    _load_json_list,
    _load_json_object,
    _load_meeting_index,
    _load_session_topics,
    _load_speakers_toml,
    _meeting_title_for_ref,
    _meetings_for_date,
    _meetings_for_person,
    _meetings_for_topic,
    _update_index,
    _yaml_list,
    _yaml_str,
)
from .obsidian.inputs import (
    SessionInputs,
    _architecture_filename,
    _load_session_inputs,
    _meeting_filename,
)
from .obsidian.ledger import (
    _update_decisions_ledger,
)
from .obsidian.managed import (
    _TASK_LINE_RE,
    VaultLockTimeout,
    _managed_markers,
    _preserve_checked_states,
    _replace_managed_section,
    vault_lock,
)
from .obsidian.meeting import (
    _TOPIC_STATE_LABELS,
    _find_existing_meeting,
    _free_meeting_path,
    _render_action_items,
    _render_bookmarks,
    _render_context_line,
    _render_decisions,
    _render_frontmatter,
    _render_meeting_note,
    _render_participants_section,
    _render_summary_callout,
    _render_topic_state,
    _render_topics_inline,
)
from .obsidian.paths import (
    ExportPaths,
    ObsidianExportError,
    _safe_filename,
    _safe_wikilink_text,
    resolve_paths,
)
from .obsidian.person import (
    _PEOPLE_FREEFORM_HINT,
    _person_link,
    _render_meetings_block_body,
    _render_person_initial,
    _upsert_person_note,
)
from .obsidian.project import (
    _project_membership,
    _upsert_project_note,
    _upsert_workstream_note,
)
from .obsidian.topic import (
    _canonicalize_topics_list,
    _load_topic_assignments,
    _load_topic_syntheses,
    _read_topic_frontmatter_project,
    _render_topic_initial,
    _render_topic_meetings_block_body,
    _set_topic_frontmatter_project,
    _topic_filename_stem,
    _upsert_topic_note,
)
from .obsidian.wikilinks import (
    Participant,
    _embed_transcript,
    _extended_name_lookup,
    _extract_transcript_block,
    _name_to_participant_index,
    _resolve_participants,
    _wikilink,
    _wikilink_name,
    _wikilink_names_in_text,
    _wikilink_transcript,
)
from .people import default_people_path, load_people
from .pipelines.topic_synthesis import drop_unknown_links
from .storage import resolve_session_dir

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


def _export_session_unlocked(
    cfg: Config,
    session_id: str,
    *,
    sessions_root: Path | None = None,
    vault_override: str | None = None,
    people_path: Path | None = None,
    meeting_index: list[MeetingRef] | None = None,
    paths_override: ExportPaths | None = None,
    meeting_only: bool = False,
) -> ExportResult:
    """Export one session into the configured Obsidian vault (no lock; see wrapper).

    ``meeting_only`` writes just the meeting note: the fallback when the
    shared vault lock stays busy.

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

    # Cross-session scan — used for the workstream and by the per-person,
    # per-day and hub writers below. In batch mode the caller passes a
    # precomputed index so we don't re-walk per session. `also` keeps this
    # session even before its note exists.
    all_meetings = (
        meeting_index
        if meeting_index is not None
        else _load_meeting_index(
            sessions_root, resolved_people_path, paths.meetings_dir,
            also={session_id},
        )
    )
    workstream = next(
        (m.workstream for m in all_meetings if m.session_id == session_id), ""
    )
    if workstream:
        inputs.meta["workstream"] = workstream

    session_projects: list[str] = []
    if projects_enabled and topics_enabled:
        membership = _project_membership(
            cfg.export.obsidian.project_map, paths.topics_dir
        )
        assigned = _load_topic_assignments(session_dir, session_id)
        for t in _canonicalize_topics_list(inputs.topics):
            project = membership.get(t) or assigned.get(t)
            if project and project not in session_projects:
                session_projects.append(project)

    meeting_body = _render_meeting_note(
        inputs,
        participants,
        projects=session_projects,
        transcript_mode=cfg.export.obsidian.transcript_mode,
        topics_subdir_enabled=topics_enabled,
        people_catalog=people_catalog,
        auto_check_others_tasks=getattr(
            cfg.export.obsidian, "auto_check_others_tasks", True
        ),
        task_format=_task_format(cfg),
    )
    meeting_path = _find_existing_meeting(
        paths.meetings_dir, inputs.session_id
    ) or _free_meeting_path(paths.meetings_dir, _meeting_filename(inputs))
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
    if meeting_only:
        return result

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
            task_format=_task_format(cfg),
            me_name=cfg.speakers.me or "",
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
        # Older stored syntheses may cite invented meetings; never re-export those.
        known_notes = {p.stem for p in paths.jarvis_root.rglob("*.md")}
        topic_syntheses = {
            k: drop_unknown_links(v, known_notes) for k, v in topic_syntheses.items()
        }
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

    if workstream and str(paths.workstreams_dir) not in {"", "."}:
        _upsert_workstream_note(
            workstream,
            [m for m in all_meetings if m.workstream == workstream],
            paths.workstreams_dir,
        )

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


def _export_architecture_unlocked(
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

    existing_meeting = _find_existing_meeting(paths.meetings_dir, session_id)
    note_body = _render_architecture_note(
        inputs, participants, people_catalog,
        meeting_ref=existing_meeting.stem if existing_meeting else "",
        task_format=_task_format(cfg),
    )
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
        existing_note = (
            note_path.read_text(encoding="utf-8") if note_path.exists() else ""
        )
        note_body = _preserve_checked_states(note_body, existing_note)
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


def _task_format(cfg: Config) -> str:
    value = getattr(cfg.export.obsidian, "task_format", "structured")
    return value if value in ("structured", "legacy") else "structured"


def export_session_to_obsidian(cfg: Config, session_id: str, **kwargs: Any) -> ExportResult:
    """Export one session under the vault lock shared with Working Helper.

    Waits for the lock, retries once, and if it is still busy writes only
    the meeting note: the daily note, hubs, people, ledger and index (which
    other writers also touch) wait for the next export.
    """
    for _attempt in range(2):
        try:
            with vault_lock():
                return _export_session_unlocked(cfg, session_id, **kwargs)
        except VaultLockTimeout:
            continue
    print(
        f"⚠️  Vault lock busy: exported only the meeting note for {session_id}; "
        "re-run --export-obsidian to refresh daily/topic/people notes.",
        file=sys.stderr,
    )
    return _export_session_unlocked(cfg, session_id, meeting_only=True, **kwargs)


def export_architecture_to_obsidian(
    cfg: Config, session_id: str, **kwargs: Any
) -> ArchitectureExportResult:
    """Export a standalone architecture note under the shared vault lock."""
    with vault_lock():
        return _export_architecture_unlocked(cfg, session_id, **kwargs)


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
    meeting_index = _load_meeting_index(
        sessions_root, resolved_people_path, paths.meetings_dir, also=set(session_ids)
    )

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
    "DailyStats",
    "ExportPaths",
    "ExportResult",
    "MeetingRef",
    "ObsidianExportError",
    "Participant",
    "export_architecture_to_obsidian",
    "export_session_to_obsidian",
    "export_sessions_to_obsidian",
    "resolve_paths",
    # Re-exported from `jarvis.obsidian.*` — the historical import path
    # used by the test suite and by anyone who scripted against Jarvis.
    # Listing them in `__all__` is what stops `ruff check --fix` from
    # deleting them as "unused imports" and breaking 130 tests.
    "_TASK_LINE_RE",
    "_build_meeting_ref",
    "_collect_daily_stats",
    "_date_from_session_id",
    "_embed_transcript",
    "_extended_name_lookup",
    "_extract_transcript_block",
    "_format_hms",
    "_load_json_list",
    "_load_json_object",
    "_load_meeting_index",
    "_load_session_topics",
    "_load_speakers_toml",
    "_managed_markers",
    "_meeting_title_for_ref",
    "_meetings_for_date",
    "_meetings_for_person",
    "_meetings_for_topic",
    "_name_to_participant_index",
    "_preserve_checked_states",
    "_replace_managed_section",
    "_resolve_participants",
    "_safe_filename",
    "_safe_wikilink_text",
    "_wikilink",
    "_wikilink_name",
    "_wikilink_names_in_text",
    "_wikilink_transcript",
    "_yaml_list",
    "_yaml_str",
    # Moved to jarvis/obsidian/<kind>.py (Phase 4 split); same import path.
    "SessionInputs",
    "_PEOPLE_FREEFORM_HINT",
    "_TOPIC_STATE_LABELS",
    "_append_architecture_metadata",
    "_architecture_filename",
    "_canonicalize_topics_list",
    "_dict_items",
    "_find_existing_meeting",
    "_free_meeting_path",
    "_load_session_inputs",
    "_load_topic_assignments",
    "_load_topic_syntheses",
    "_meeting_filename",
    "_person_link",
    "_project_membership",
    "_read_topic_frontmatter_project",
    "_render_action_items",
    "_render_architecture_frontmatter",
    "_render_architecture_note",
    "_render_architecture_section",
    "_render_bookmarks",
    "_render_context_line",
    "_render_daily_initial",
    "_render_daily_meetings_block_body",
    "_render_daily_stats_block_body",
    "_render_decisions",
    "_render_frontmatter",
    "_render_meeting_note",
    "_render_meetings_block_body",
    "_render_participants_section",
    "_render_person_initial",
    "_render_summary_callout",
    "_render_topic_initial",
    "_render_topic_meetings_block_body",
    "_render_topic_state",
    "_render_topics_inline",
    "_set_topic_frontmatter_project",
    "_topic_filename_stem",
    "_update_decisions_ledger",
    "_update_index",
    "_upsert_daily_note",
    "_upsert_person_note",
    "_upsert_project_note",
    "_upsert_topic_note",
    "_upsert_workstream_note",
]
