"""Structured task lines (`task_format = "structured"`).

One line format for meeting action items and architecture tasks:

    mine:   - [ ] <task> — <why> `[ts]` [owner:: Me] [kind:: mine] [requested_by:: X] … 📅 date 🆔 jv-…
    others: - <Owner>: <task> — <why> `[ts]` [owner:: Owner] [kind:: waiting|following] [owed_to:: X] … 📅 date 🆔 jv-…

Only the user's own tasks are checkboxes; other people's tasks are plain
bullets (context for Working Helper, nothing to tick). Tasks-plugin emoji
fields always go last, after every inline field.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from typing import Any, Literal

from .wikilinks import Participant, _wikilink_names_in_text

Kind = Literal["mine", "waiting", "following"]


def _clean(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def is_self_name(name: str, lookup: dict[str, Participant]) -> bool:
    """`True` for the user: a self participant, the literal "You", or nobody."""
    key = _clean(name).casefold()
    if not key or key == "you":
        return True
    p = lookup.get(key)
    return p is not None and p.is_self


def compute_kind(
    assignee: str, owed_to: str, source_speaker: str, lookup: dict[str, Participant]
) -> Kind:
    if is_self_name(assignee, lookup):
        return "mine"
    owed = _clean(owed_to) or _clean(source_speaker)
    if owed and is_self_name(owed, lookup):
        return "waiting"
    return "following"


def task_id(namespace: str, session_id: str, source_ts: str, index_in_ts: int) -> str:
    """Stable Tasks-plugin ID; no task text in the hash, so rewording keeps it."""
    raw = f"{namespace}\x00{session_id}\x00{source_ts or '-'}\x00{index_in_ts}"
    return "jv-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]


def assign_ids(namespace: str, session_id: str, items: list[dict[str, Any]]) -> list[str]:
    """IDs for `items` in order: position counted among items sharing a ts."""
    seen: Counter[str] = Counter()
    ids = []
    for item in items:
        ts = _clean(item.get("source_ts")) or "-"
        ids.append(task_id(namespace, session_id, ts, seen[ts]))
        seen[ts] += 1
    return ids


def self_display_name(lookup: dict[str, Participant]) -> str:
    for p in lookup.values():
        if p.is_self and p.display_name:
            return p.display_name
    return "You"


def _display(name: str, lookup: dict[str, Participant]) -> str:
    p = lookup.get(_clean(name).casefold())
    return p.display_name if p is not None else _clean(name)


def render_task_line(
    item: dict[str, Any],
    lookup: dict[str, Participant],
    *,
    tid: str,
    assignee_key: str = "assignee",
    why_key: str = "",
) -> str:
    """Render one structured line; `""` when the item has no task text."""
    task = _clean(item.get("task"))
    if not task:
        return ""
    assignee = _clean(item.get(assignee_key))
    owed_to = _clean(item.get("owed_to"))
    speaker = _clean(item.get("source_speaker"))
    kind = compute_kind(assignee, owed_to, speaker, lookup)

    if kind == "mine":
        owner = self_display_name(lookup)
        head = f"- [ ] {_wikilink_names_in_text(task, lookup)}"
    else:
        owner = _display(assignee, lookup)
        head = f"- {owner}: {_wikilink_names_in_text(task, lookup)}"

    bits = [head]
    why = _clean(item.get(why_key)) if why_key else ""
    if why:
        bits.append(f"— {_wikilink_names_in_text(why, lookup)}")
    ts = _clean(item.get("source_ts"))
    if ts:
        bits.append(f"`[{ts}]`")
    priority = _clean(item.get("priority"))
    if priority:
        bits.append(f"[priority:: {priority}]")
    bits.append(f"[owner:: {owner}]")
    bits.append(f"[kind:: {kind}]")
    if kind == "mine":
        if speaker and not is_self_name(speaker, lookup):
            bits.append(f"[requested_by:: {_display(speaker, lookup)}]")
    elif owed_to:
        bits.append(f"[owed_to:: {_display(owed_to, lookup)}]")
    effort = _clean(item.get("effort"))
    if effort:
        bits.append(f"[effort:: {effort}]")
    initiative = _clean(item.get("initiative"))
    if initiative:
        bits.append(f"[initiative:: {initiative}]")
    due_date = _clean(item.get("due_date"))
    if due_date:
        bits.append(f"📅 {due_date}")
    bits.append(f"🆔 {tid}")
    return " ".join(bits)


def render_task_sections(
    items: list[dict[str, Any]],
    lookup: dict[str, Participant],
    *,
    namespace: str,
    session_id: str,
    mine_heading: str,
    others_heading: str,
    assignee_key: str = "assignee",
    why_key: str = "",
) -> str:
    """Own tasks under `mine_heading`, other people's under `others_heading`."""
    ids = assign_ids(namespace, session_id, items)
    mine: list[str] = []
    others: list[str] = []
    for item, tid in zip(items, ids, strict=True):
        line = render_task_line(
            item, lookup, tid=tid, assignee_key=assignee_key, why_key=why_key
        )
        if line:
            (mine if line.startswith("- [ ]") else others).append(line)
    parts: list[str] = []
    for heading, lines in ((mine_heading, mine), (others_heading, others)):
        if lines:
            parts.extend([heading, "", *lines, ""])
    return "\n".join(parts)
