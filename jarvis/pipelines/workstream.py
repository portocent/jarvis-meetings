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


# A hub's own summary instructions: a "## Summary instructions" (or
# "## Instrucciones de resumen") section in its hand-written header.
_INSTRUCTIONS_RE = re.compile(
    r"^##+[ \t]*(?:summary instructions|instrucciones de resumen)[ \t]*\n(.*?)(?=^#|\Z)",
    re.I | re.M | re.S,
)


def hub_summary_instructions(hub_text: str) -> str:
    head = hub_text.split("<!-- jarvis:managed:start:meetings -->")[0]
    m = _INSTRUCTIONS_RE.search(head)
    return m.group(1).strip()[:4000] if m else ""


def workstream_instructions(cfg: Config, session_dir: Path, session_id: str) -> tuple[str, str]:
    """(workstream, its summary instructions) when known BEFORE the summary.

    Known = set on the session, or inherited from an earlier meeting with the
    same title. A brand-new meeting gets its workstream only after the summary,
    so its first summary has no instructions.
    shortcut: no re-summary after auto-assigning a hub; add one if first summaries of new series matter.
    Never raises: ("", "") on any problem.
    """
    if not (cfg.export.obsidian.enabled and cfg.export.obsidian.vault_path):
        return "", ""
    try:
        from ..export_obsidian import resolve_paths
        from ..obsidian.index import _load_meeting_index

        paths = resolve_paths(cfg)
        meta = json.loads((session_dir / f"{session_id}.json").read_text(encoding="utf-8"))
        name = str((meta.get("metadata") or {}).get("workstream") or "").strip()
        if not name:
            refs = _load_meeting_index(cfg.paths.sessions_dir, cfg.paths.resolve_people_file(),
                                       paths.meetings_dir, also={session_id})
            ref = next((r for r in refs if r.session_id == session_id), None)
            name = ref.workstream if ref else ""
        hub = paths.workstreams_dir / f"{name}.md"
        if not name or not hub.is_file():
            return name, ""
        return name, hub_summary_instructions(hub.read_text(encoding="utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        return "", ""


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


VOTES = 3  # answers that must agree before a meeting is filed automatically


def organize_unassigned(
    cfg: Config,
    client: LLMClient | None = None,
    printer: Callable[[str], None] = print,
) -> dict[str, object]:
    """Ask the LLM for a hub for each unassigned meeting; write the picks.

    Returns `{"assigned": {session_id: hub}, "left": [session_id, ...],
    "outcomes": {session_id: "assigned:<hub>" | "none" | "unsure:<hubs>" |
    "no_summary" | "new:<hub>"}, "suggestions": [new hub proposals]}`.
    Meetings without a summary, or where the model does not give the same
    hub VOTES times, are left for a manual decision; if 3+ of them share
    people and purpose, a new hub is suggested (never created here).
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
        return {"assigned": assigned, "left": [r.session_id for r in overview["unassigned"]],
                "outcomes": {}, "suggestions": []}
    client = client or make_client(cfg)
    outcomes: dict[str, str] = {}
    for ref in overview["unassigned"]:
        sdir = resolve_session_dir(cfg.paths.sessions_dir, ref.session_id)
        summary = sdir / f"{ref.session_id}.summary.md"
        if not summary.exists():
            printer(f"· {ref.session_id} {ref.title}: no summary, left for you")
            left.append(ref.session_id)
            outcomes[ref.session_id] = "no_summary"
            continue
        # The provider is not deterministic (not even at temperature 0), so a
        # borderline meeting can flip between a hub and NONE. Only file it
        # when VOTES answers agree; stop at the first disagreement.
        votes: list[str] = []
        for _ in range(VOTES):
            votes.append(pick_workstream(
                client, catalog, title=ref.title, participants=ref.participants,
                summary_md=summary.read_text(encoding="utf-8"), printer=printer))
            if not votes[0] or votes[-1] != votes[0]:
                break
        if len(votes) == VOTES and votes[0] and len(set(votes)) == 1:
            set_workstream(sdir / f"{ref.session_id}.json", votes[0])
            assigned[ref.session_id] = votes[0]
            outcomes[ref.session_id] = "assigned:" + votes[0]
            printer(f"✓ {ref.session_id} {ref.title} → {votes[0]}")
        elif not any(votes):
            left.append(ref.session_id)
            outcomes[ref.session_id] = "none"
            printer(f"· {ref.session_id} {ref.title}: none fits, left for you")
        else:
            left.append(ref.session_id)
            maybe = sorted({v for v in votes if v})
            outcomes[ref.session_id] = "unsure:" + " / ".join(maybe)
            printer(f"· {ref.session_id} {ref.title}: unsure ({', '.join(v or 'NONE' for v in votes)}), left for you")
    suggestions = _suggest_for_left(cfg, client, catalog, overview["unassigned"], outcomes, printer)
    return {"assigned": assigned, "left": left, "outcomes": outcomes, "suggestions": suggestions}


def _suggest_for_left(cfg, client, catalog, refs, outcomes, printer) -> list[dict]:
    """Offer new hubs for the meetings no existing hub fits (best effort)."""
    from ..export_obsidian import resolve_paths
    from ..storage import resolve_session_dir

    pool = []
    for r in refs:
        o = outcomes.get(r.session_id, "")
        if not (o == "none" or o.startswith("unsure:")):
            continue
        sdir = resolve_session_dir(cfg.paths.sessions_dir, r.session_id)
        pool.append({"session_id": r.session_id, "date": r.date, "title": r.title,
                     "participants": r.participants,
                     "summary": (sdir / f"{r.session_id}.summary.md").read_text(encoding="utf-8")})
    if len(pool) < MIN_MEETINGS_NEW_HUB:
        return []
    projects_dir = resolve_paths(cfg).projects_dir
    projects = sorted(p.stem for p in projects_dir.glob("*.md")) if projects_dir.is_dir() else []
    try:
        found = suggest_new_workstreams(client, existing=list(catalog), projects=projects,
                                        meetings=pool, printer=printer)
    except Exception as e:  # noqa: BLE001  (a suggestion must never fail the job)
        printer(f"   ⚠️  Could not suggest new workstreams: {e}")
        return []
    for w in found:
        printer(f"💡 New workstream suggested: {w['name']} ({len(w['meetings'])} meetings)")
        for sid in w["meetings"]:
            outcomes[sid] = "new:" + w["name"]
    return found


# ---------------------------------------------------------------- new hubs

SUGGEST_SYSTEM = """You organize meeting notes into workstreams.

A workstream is a recurring series of meetings with the same purpose and the
same core people. None of the meetings below fits an existing workstream.
Group them and propose NEW workstreams, following these rules:
- Propose one only for 3 or more meetings that share core people AND purpose.
- Never reuse or rename an existing workstream name.
- Name: short, Title Case, no ":" or "/".
- project: copy one name from PROJECTS, or "" if none fits.
- Leave one-off meetings out (tests, demos, single conversations).

Reply with JSON only, no prose:
{"workstreams": [{"name": "...", "project": "...", "purpose": "one sentence",
  "core_people": ["..."], "cadence": "weekly|ad hoc|...", "meetings": ["session_id", ...]}]}"""

MIN_MEETINGS_NEW_HUB = 3  # same rule as /organize-vault


def suggest_new_workstreams(
    client: LLMClient,
    *,
    existing: list[str],
    projects: list[str],
    meetings: list[dict],
    printer: Callable[[str], None] = print,
) -> list[dict]:
    """Propose new hubs for meetings no existing hub fits. Never writes.

    `meetings`: [{"session_id", "date", "title", "participants", "summary"}].
    Invalid or unsafe proposals (existing name, unknown meetings, fewer than
    MIN_MEETINGS_NEW_HUB, bad characters) are dropped.
    """
    if len(meetings) < MIN_MEETINGS_NEW_HUB:
        return []
    lines = [f"EXISTING WORKSTREAMS: {', '.join(existing) or '(none)'}",
             f"PROJECTS: {', '.join(projects) or '(none)'}", "", "MEETINGS:"]
    for m in meetings:
        lines.append(f"- session_id: {m['session_id']}\n  date: {m['date']}\n  title: {m['title']}\n"
                     f"  participants: {', '.join(m['participants']) or 'unknown'}\n"
                     f"  summary: {m['summary'][:1200]}")
    resp = complete_with_transient_backoff(
        client, prompt="\n".join(lines), system_prompt=SUGGEST_SYSTEM,
        max_output_tokens=4000, printer=printer,
    )
    text = resp.text.strip()
    text = re.sub(r"\A```(?:json)?\s*|\s*```\Z", "", text)
    try:
        raw = json.loads(text).get("workstreams") or []
    except (json.JSONDecodeError, AttributeError):
        printer("   ⚠️  The new-workstream suggestion was not valid JSON; skipped.")
        return []
    known = {m["session_id"] for m in meetings}
    taken = {n.casefold() for n in existing}
    out, used = [], set()
    for w in raw if isinstance(raw, list) else []:
        if not isinstance(w, dict):
            continue
        name = str(w.get("name", "")).strip()
        ids = [s for s in dict.fromkeys(w.get("meetings") or []) if s in known and s not in used]
        if (not name or re.search(r"[:/\\\\]", name) or name.casefold() in taken
                or len(ids) < MIN_MEETINGS_NEW_HUB):
            continue
        project = str(w.get("project", "")).strip()
        out.append({
            "name": name[:80],
            "project": project if project in projects else "",
            "purpose": str(w.get("purpose", "")).strip()[:300],
            "core_people": [str(p).strip() for p in (w.get("core_people") or []) if str(p).strip()][:8],
            "cadence": str(w.get("cadence", "")).strip()[:40],
            "meetings": ids,
        })
        used.update(ids)
        taken.add(name.casefold())
    return out


def create_workstream_hub(workstreams_dir: Path, *, name: str, project: str, purpose: str,
                          core_people: list[str], cadence: str) -> Path:
    """Write a new hub with the same hand-written header as the existing ones.

    Refuses to overwrite: an existing hub is the user's. The managed
    meetings list below the header is filled by the next export.
    """
    if not name or re.search(r"[:/\\\\]", name):
        raise ValueError(f"invalid workstream name: {name!r}")
    target = workstreams_dir / f"{name}.md"
    if target.exists():
        raise FileExistsError(f"workstream already exists: {name}")
    proj = f'project: "[[{project}]]"\n' if project else ""
    people = ", ".join(f"[[{p}]]" for p in core_people) or "—"
    body = (f"---\ntype: workstream\n{proj}tags: [workstream]\n---\n\n# {name}\n\n"
            f"- **Project:** {f'[[{project}]]' if project else '—'}\n"
            f"- **Purpose:** {purpose or '—'}\n"
            f"- **Core people:** {people}\n"
            f"- **Cadence:** {cadence or '—'}\n")
    workstreams_dir.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".md.tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(target)
    return target
