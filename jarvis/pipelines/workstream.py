"""Assign a freshly summarized meeting to an existing workstream.

Recurring titles already inherit their workstream (`_inherit_workstreams`).
This covers the rest: one small LLM call picks a hub from
`Jarvis/Workstreams/` using its hand-written header (purpose, core people),
or answers NONE. It never creates workstreams; that stays a human decision
(`/organize-vault`).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

from ..config import Config
from ..llm import LLMClient
from .retries import complete_with_transient_backoff

SYSTEM = """You file one meeting into the workstream it belongs to.

A workstream is a recurring series of meetings with the same purpose and core people.
You get the list of existing workstreams (name, purpose, core people) and one meeting.

Reply with EXACTLY one workstream name copied from the list, or NONE when no
workstream clearly fits. Prefer NONE over a weak guess. No other text."""


def set_workstream(session_json: Path, workstream: str) -> None:
    """Write `metadata.workstream` atomically, keeping every other field."""
    data = json.loads(session_json.read_text(encoding="utf-8"))
    data.setdefault("metadata", {})["workstream"] = workstream
    tmp = session_json.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(session_json)


def workstream_catalog(workstreams_dir: Path) -> dict[str, str]:
    """Hub name → its hand-written header (frontmatter and meeting list dropped)."""
    out: dict[str, str] = {}
    if not workstreams_dir.is_dir():
        return out
    for p in sorted(workstreams_dir.glob("*.md")):
        text = p.read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
        text = text.split("<!-- jarvis:managed:start:meetings -->")[0]
        out[p.stem] = text.strip()[:800]
    return out


def pick_workstream(
    client: LLMClient,
    catalog: dict[str, str],
    *,
    title: str,
    participants: list[str],
    summary_md: str,
    printer: Callable[[str], None] = print,
) -> str:
    """Ask the LLM for a hub name; returns "" for NONE or an unknown answer."""
    prompt = (
        "WORKSTREAMS:\n\n" + "\n\n".join(catalog.values())
        + f"\n\nMEETING:\nTitle: {title}\nParticipants: {', '.join(participants) or 'unknown'}\n\n"
        + summary_md[:6000]
    )
    resp = complete_with_transient_backoff(
        client, prompt=prompt, system_prompt=SYSTEM, max_output_tokens=2000, printer=printer,
    )
    answer = resp.text.strip().strip("`\"'*. ").splitlines()[0] if resp.text.strip() else ""
    by_key = {name.casefold(): name for name in catalog}
    return by_key.get(answer.casefold(), "")


def assign_workstream_best_effort(
    cfg: Config,
    session_dir: Path,
    session_id: str,
    summary_md: str,
    client: LLMClient,
    printer: Callable[[str], None] = print,
) -> None:
    """Fill `metadata.workstream` when the meeting has none, own or inherited.

    Never raises: the summary is already on disk and matters more.
    """
    if not (cfg.summarize.auto_workstream and cfg.export.obsidian.enabled
            and cfg.export.obsidian.vault_path):
        return
    try:
        from ..export_obsidian import resolve_paths
        from ..obsidian.index import _load_meeting_index

        paths = resolve_paths(cfg)
        catalog = workstream_catalog(paths.workstreams_dir)
        if not catalog:
            return
        refs = _load_meeting_index(cfg.paths.sessions_dir, cfg.paths.resolve_people_file(),
                                   paths.meetings_dir, also={session_id})
        ref = next((r for r in refs if r.session_id == session_id), None)
        if ref is None or ref.workstream:
            return
        name = pick_workstream(client, catalog, title=ref.title, participants=ref.participants,
                               summary_md=summary_md, printer=printer)
        if not name:
            printer("   ↳ Workstream: none fits (run /organize-vault to decide).")
            return
        set_workstream(session_dir / f"{session_id}.json", name)
        printer(f"   ↳ Workstream: {name}")
    except Exception as e:  # noqa: BLE001
        printer(f"   ⚠️  Workstream assignment failed (summary is unaffected): {e}")


# ---------------------------------------------------------------- organize
# The automatic half of /organize-vault, step 1: file every exported meeting
# that has no workstream (own or inherited) into an existing hub. Creating
# hubs and merging topics stay a human decision (the skill).


def organize_overview(cfg: Config) -> dict:
    """`{"hubs": {name: n_meetings}, "unassigned": [MeetingRef, ...]}`.

    Only meetings with a note in the vault count (same rule as the hub
    lists); recurring titles already inherit their workstream.
    """
    import collections

    from ..export_obsidian import resolve_paths
    from ..obsidian.index import _load_meeting_index

    paths = resolve_paths(cfg)
    refs = _load_meeting_index(cfg.paths.sessions_dir, cfg.paths.resolve_people_file(),
                               paths.meetings_dir)
    counts = collections.Counter(r.workstream for r in refs if r.workstream)
    hubs = {name: counts.get(name, 0) for name in workstream_catalog(paths.workstreams_dir)}
    unassigned = sorted((r for r in refs if not r.workstream),
                        key=lambda r: r.session_id, reverse=True)
    return {"hubs": hubs, "unassigned": unassigned}


def organize_unassigned(
    cfg: Config,
    client: LLMClient | None = None,
    printer: Callable[[str], None] = print,
) -> dict[str, object]:
    """Ask the LLM for a hub for each unassigned meeting; write the picks.

    Returns `{"assigned": {session_id: hub}, "left": [session_id, ...]}`.
    Meetings without a summary are left for a manual decision.
    """
    from ..export_obsidian import resolve_paths
    from ..llm import make_client
    from ..storage import resolve_session_dir

    catalog = workstream_catalog(resolve_paths(cfg).workstreams_dir)
    overview = organize_overview(cfg)
    assigned: dict[str, str] = {}
    left: list[str] = []
    if not catalog:
        printer("No workstream hubs in the vault yet: create them with /organize-vault.")
        return {"assigned": assigned, "left": [r.session_id for r in overview["unassigned"]]}
    client = client or make_client(cfg)
    for ref in overview["unassigned"]:
        sdir = resolve_session_dir(cfg.paths.sessions_dir, ref.session_id)
        summary = sdir / f"{ref.session_id}.summary.md"
        if not summary.exists():
            printer(f"· {ref.session_id} {ref.title}: no summary, left for you")
            left.append(ref.session_id)
            continue
        name = pick_workstream(client, catalog, title=ref.title, participants=ref.participants,
                               summary_md=summary.read_text(encoding="utf-8"), printer=printer)
        if name:
            set_workstream(sdir / f"{ref.session_id}.json", name)
            assigned[ref.session_id] = name
            printer(f"✓ {ref.session_id} {ref.title} → {name}")
        else:
            left.append(ref.session_id)
            printer(f"· {ref.session_id} {ref.title}: none fits, left for you")
    return {"assigned": assigned, "left": left}
