"""The decisions ledger."""

from __future__ import annotations

import json
from pathlib import Path

from .index import (
    MeetingRef,
)
from .managed import (
    _replace_managed_section,
)
from .paths import (
    ExportPaths,
    ObsidianExportError,
)


def _update_decisions_ledger(
    sessions_root: Path,
    paths: ExportPaths,
    meeting_index: list[MeetingRef],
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
