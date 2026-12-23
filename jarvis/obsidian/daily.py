"""Daily notes: the day's meetings and stats."""

from __future__ import annotations

from pathlib import Path

from .index import (
    DailyStats,
    MeetingRef,
    _format_hms,
)
from .managed import (
    _managed_markers,
    _replace_managed_section,
)
from .paths import (
    ObsidianExportError,
    _safe_wikilink_text,
)
from .person import _PEOPLE_FREEFORM_HINT, _person_link
from .topic import _topic_filename_stem
from .wikilinks import (
    Participant,
    _wikilink_names_in_text,
)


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
            _person_link(p) for p in stats.unique_people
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
            lines.append(f"- {_person_link(disp)} — {_format_hms(total_s)}")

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
    # Daily Briefs are written by another tool; link them so they are not orphans.
    briefs = sorted((daily_dir.parent / "Briefings" / date[:4] / date[:7]).glob(f"{date} Daily Brief*.md"))
    if briefs:
        body = "**Briefing:** " + " · ".join(f"[[{b.stem}]]" for b in briefs) + "\n\n" + body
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
