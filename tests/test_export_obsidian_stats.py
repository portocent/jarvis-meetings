"""Daily-stats aggregation (`_collect_daily_stats` + `_render_daily_stats_block_body`).

This is the function that turned out to need a fix mid-feature
("time by person esta mal") — so the suite below covers the talk-time
join end-to-end:

  - `<id>.json -> speakers[]` provides `talk_time_s`
  - `<id>.speakers.toml`     provides the latest SPEAKER_XX -> name mapping
  - `people.toml`            canonicalizes aliases ("Bob" -> "Benny")

Together those three sources must produce a clean per-person time
bucket. The tests build the artifacts on disk via the `session_factory`
fixture and assert the resulting DailyStats fields.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

import pytest

from jarvis.config import Config
from jarvis.export_obsidian import (
    DailyStats,
    MeetingRef,
    _collect_daily_stats,
    _render_daily_stats_block_body,
)
from jarvis.people import Person


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mref(
    session_id: str,
    *,
    date: str,
    participants: list[str],
    duration_s: float = 600.0,
    started_at: str = "",
) -> MeetingRef:
    """Convenience constructor — tests don't need full title/topic fields."""
    return MeetingRef(
        session_id=session_id,
        date=date,
        started_at=started_at or f"{date}T10:00:00",
        duration_s=duration_s,
        title="t",
        wikilink_target=f"{date} t",
        participants=participants,
    )


# ---------------------------------------------------------------------------
# Empty / degenerate
# ---------------------------------------------------------------------------


class TestDegenerate:
    def test_zero_meetings(self, base_config: Config) -> None:
        stats = _collect_daily_stats(
            "2026-05-21", [], base_config.paths.sessions_dir
        )
        assert stats.meetings_count == 0
        assert stats.total_duration_s == 0.0
        assert stats.unique_people == []
        assert stats.top_topics == []
        assert stats.time_by_person == {}

    def test_render_empty_returns_placeholder(self) -> None:
        body = _render_daily_stats_block_body(DailyStats(date="2026-05-21"))
        assert "no meetings" in body.lower()


# ---------------------------------------------------------------------------
# Counts & people
# ---------------------------------------------------------------------------


class TestCountsAndPeople:
    def test_aggregates_decisions_actions_across_meetings(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
    ) -> None:
        session_factory(
            "session_20260521_100000",
            decisions=[{"text": "d1"}, {"text": "d2"}],
            action_items=[{"task": "a", "assignee": "Benny"}],
        )
        session_factory(
            "session_20260521_140000",
            decisions=[{"text": "d3"}],
            action_items=[
                {"task": "u1", "assignee": "You"},
                {"task": "u2", "assignee": "you"},
                {"task": "x", "assignee": "Benny"},
            ],
        )

        stats = _collect_daily_stats(
            "2026-05-21",
            [
                _mref(
                    "session_20260521_100000",
                    date="2026-05-21",
                    participants=["Benny", "Calen Tilling"],
                ),
                _mref(
                    "session_20260521_140000",
                    date="2026-05-21",
                    participants=["Benny"],
                ),
            ],
            base_config.paths.sessions_dir,
        )

        assert stats.meetings_count == 2
        assert stats.decisions_count == 3
        assert stats.action_items_count == 4
        # Both casings of "You" land in the user bucket.
        assert len(stats.user_action_items) == 2
        assert {t for t, _ in stats.user_action_items} == {"u1", "u2"}
        # `unique_people` deduped + excludes "You".
        assert "You" not in stats.unique_people
        assert set(stats.unique_people) == {"Benny", "Calen Tilling"}

    def test_unique_people_excludes_self(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
    ) -> None:
        session_factory("session_20260521_100000")
        stats = _collect_daily_stats(
            "2026-05-21",
            [
                _mref(
                    "session_20260521_100000",
                    date="2026-05-21",
                    participants=["You", "Benny"],
                )
            ],
            base_config.paths.sessions_dir,
        )
        assert stats.unique_people == ["Benny"]


# ---------------------------------------------------------------------------
# Top topics
# ---------------------------------------------------------------------------


class TestTopTopics:
    def test_sorts_by_frequency_then_alpha(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
    ) -> None:
        session_factory(
            "session_20260521_a", topics=["AWS", "Roadmap", "Hiring"]
        )
        session_factory(
            "session_20260521_b", topics=["AWS", "Roadmap"]
        )
        session_factory(
            "session_20260521_c", topics=["AWS"]
        )
        session_factory(
            "session_20260521_d", topics=["Zebra", "Apple"]
        )
        stats = _collect_daily_stats(
            "2026-05-21",
            [
                _mref(s, date="2026-05-21", participants=["Benny"])
                for s in (
                    "session_20260521_a",
                    "session_20260521_b",
                    "session_20260521_c",
                    "session_20260521_d",
                )
            ],
            base_config.paths.sessions_dir,
        )
        # AWS=3, Roadmap=2, then 1-counts tie-broken alphabetically.
        # We expect top-3: AWS, Roadmap, Apple (Apple < Hiring < Zebra).
        names = [t for t, _ in stats.top_topics]
        assert names == ["AWS", "Roadmap", "Apple"]
        assert dict(stats.top_topics)["AWS"] == 3

    def test_case_fold_collapses_duplicates(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
    ) -> None:
        session_factory("session_20260521_a", topics=["AWS"])
        session_factory("session_20260521_b", topics=["aws"])
        stats = _collect_daily_stats(
            "2026-05-21",
            [
                _mref(s, date="2026-05-21", participants=["Benny"])
                for s in ("session_20260521_a", "session_20260521_b")
            ],
            base_config.paths.sessions_dir,
        )
        assert len(stats.top_topics) == 1
        # First-seen display wins.
        assert stats.top_topics[0][0] == "AWS"
        assert stats.top_topics[0][1] == 2


# ---------------------------------------------------------------------------
# Talk-time-per-person (regression: "time by person esta mal")
# ---------------------------------------------------------------------------


class TestTalkTimeJoin:
    """Cover the join `speakers[*].talk_time_s` x `speakers.toml` x catalog
    that produces the per-person Time bucket. This was originally
    incorrect (showing meeting duration per attendee), so each test
    asserts a specific property of the fix."""

    def test_uses_talk_time_not_meeting_duration(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
    ) -> None:
        """The bug: every attendee got the FULL meeting duration. The
        fix: use `talk_time_s` from `speakers[]`. Construct a 10-min
        meeting with Benny talking 2 min and Calen 1 min → values
        must reflect that, not 10 min each."""
        session_factory(
            "session_20260521_100000",
            duration_s=600.0,
            speakers_toml={"SPEAKER_00": "Benny", "SPEAKER_01": "Calen Tilling"},
            speakers_json=[
                {"id": "SPEAKER_00", "talk_time_s": 120.0},
                {"id": "SPEAKER_01", "talk_time_s": 60.0},
            ],
        )
        stats = _collect_daily_stats(
            "2026-05-21",
            [
                _mref(
                    "session_20260521_100000",
                    date="2026-05-21",
                    participants=["Benny", "Calen Tilling"],
                    duration_s=600.0,
                )
            ],
            base_config.paths.sessions_dir,
        )
        # casefold-keyed dict
        assert stats.time_by_person["benny"] == 120.0
        assert stats.time_by_person["calen tilling"] == 60.0
        # And NOT 600 (the meeting duration) for either.
        assert 600.0 not in stats.time_by_person.values()

    def test_aliases_canonicalize_via_people_catalog(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
        sample_people_catalog: dict[str, Person],
    ) -> None:
        """`speakers.toml` says "Bob" but `people.toml` says Bob == Benny
        — talk time must accrue to the canonical bucket, not split."""
        session_factory(
            "session_20260521_100000",
            speakers_toml={"SPEAKER_00": "Bob"},
            speakers_json=[{"id": "SPEAKER_00", "talk_time_s": 100.0}],
        )
        session_factory(
            "session_20260521_140000",
            speakers_toml={"SPEAKER_00": "Benny"},
            speakers_json=[{"id": "SPEAKER_00", "talk_time_s": 50.0}],
        )
        stats = _collect_daily_stats(
            "2026-05-21",
            [
                _mref(
                    "session_20260521_100000",
                    date="2026-05-21",
                    participants=["Benny"],
                ),
                _mref(
                    "session_20260521_140000",
                    date="2026-05-21",
                    participants=["Benny"],
                ),
            ],
            base_config.paths.sessions_dir,
            people_catalog=sample_people_catalog,
        )
        # Both meetings' Benny times merged → 150s on a single bucket.
        assert stats.time_by_person == {"benny": 150.0}

    def test_skips_self_role(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
    ) -> None:
        """The recorder is not in Time-by-person (they always talk
        the most; including them buries everyone else)."""
        session_factory(
            "session_20260521_100000",
            speakers_toml={
                "SPEAKER_00": "You",
                "SPEAKER_01": "Benny",
            },
            speakers_json=[
                {"id": "SPEAKER_00", "role": "self", "talk_time_s": 500.0},
                {"id": "SPEAKER_01", "talk_time_s": 50.0},
            ],
        )
        stats = _collect_daily_stats(
            "2026-05-21",
            [
                _mref(
                    "session_20260521_100000",
                    date="2026-05-21",
                    participants=["You", "Benny"],
                )
            ],
            base_config.paths.sessions_dir,
        )
        assert "you" not in stats.time_by_person
        assert stats.time_by_person == {"benny": 50.0}

    def test_skips_speakers_without_toml_label(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
    ) -> None:
        """SPEAKER_XX with no name in `speakers.toml` AND no baseline
        `name` in JSON → don't render. ("SPEAKER_03" on a daily review
        is noise; better to omit than to show.)"""
        session_factory(
            "session_20260521_100000",
            speakers_toml={"SPEAKER_00": "Benny"},
            speakers_json=[
                {"id": "SPEAKER_00", "talk_time_s": 100.0},
                # No toml entry, no `name` → must be skipped.
                {"id": "SPEAKER_03", "talk_time_s": 80.0},
            ],
        )
        stats = _collect_daily_stats(
            "2026-05-21",
            [
                _mref(
                    "session_20260521_100000",
                    date="2026-05-21",
                    participants=["Benny"],
                )
            ],
            base_config.paths.sessions_dir,
        )
        assert stats.time_by_person == {"benny": 100.0}

    def test_skips_zero_or_missing_talk_time(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
    ) -> None:
        """A speaker entry with `talk_time_s = 0` (or missing) must
        not get an entry in `time_by_person`. Diarization sometimes
        emits placeholder rows; they shouldn't pollute the chart."""
        session_factory(
            "session_20260521_100000",
            speakers_toml={
                "SPEAKER_00": "Benny",
                "SPEAKER_01": "Calen Tilling",
            },
            speakers_json=[
                {"id": "SPEAKER_00", "talk_time_s": 50.0},
                {"id": "SPEAKER_01", "talk_time_s": 0.0},
            ],
        )
        stats = _collect_daily_stats(
            "2026-05-21",
            [
                _mref(
                    "session_20260521_100000",
                    date="2026-05-21",
                    participants=["Benny", "Calen Tilling"],
                )
            ],
            base_config.paths.sessions_dir,
        )
        assert stats.time_by_person == {"benny": 50.0}

    def test_no_diarization_means_no_section(
        self,
        base_config: Config,
        session_factory: Callable[..., Path],
    ) -> None:
        """A session WITHOUT `speakers[]` entries (legacy or
        non-diarized) should silently contribute nothing."""
        session_factory(
            "session_20260521_100000",
            speakers_json=[],  # empty list
        )
        stats = _collect_daily_stats(
            "2026-05-21",
            [
                _mref(
                    "session_20260521_100000",
                    date="2026-05-21",
                    participants=["Benny"],
                )
            ],
            base_config.paths.sessions_dir,
        )
        assert stats.time_by_person == {}


# ---------------------------------------------------------------------------
# Rendering: section visibility + wikilinking
# ---------------------------------------------------------------------------


class TestRendering:
    def test_omits_empty_sections(self) -> None:
        """Sections with zero data are skipped — no `## Decisions: 0`."""
        stats = DailyStats(
            date="2026-05-21",
            meetings_count=1,
            total_duration_s=600.0,
            unique_people=[],
            decisions_count=0,
            action_items_count=0,
            time_by_person={},
            top_topics=[],
            user_action_items=[],
        )
        body = _render_daily_stats_block_body(stats)
        # Sentinel total_duration line is always present (meeting count).
        assert "Total meeting time" in body
        # Everything else omitted.
        assert "Decisions" not in body
        assert "Action items" not in body
        assert "Unique people" not in body
        assert "Top topics" not in body
        assert "Talk time per person" not in body
        assert "Your action items today" not in body

    def test_renders_all_sections_when_data_present(self) -> None:
        stats = DailyStats(
            date="2026-05-21",
            meetings_count=2,
            total_duration_s=1200.0,
            decisions_count=3,
            action_items_count=5,
            user_action_items=[("Review doc", "2026-05-21 m")],
            unique_people=["Benny", "Calen Tilling"],
            time_by_person={"benny": 120.0, "calen tilling": 60.0},
            top_topics=[("AWS", 2), ("Roadmap", 1)],
        )
        # Inject display map the same way `_collect_daily_stats` does.
        stats._time_display = {  # type: ignore[attr-defined]
            "benny": "Benny",
            "calen tilling": "Calen Tilling",
        }
        body = _render_daily_stats_block_body(stats)
        assert "Total meeting time" in body
        assert "2 meetings" in body
        assert "Decisions" in body and "3" in body
        assert "5 total" in body and "(1 assigned to you)" in body
        assert "[[Benny]]" in body
        assert "[[Calen Tilling]]" in body
        assert "Top topics" in body
        assert "Talk time per person" in body
        assert "[[2026-05-21 m]]" in body

    def test_singular_meeting_grammar(self) -> None:
        stats = DailyStats(date="d", meetings_count=1, total_duration_s=60.0)
        body = _render_daily_stats_block_body(stats)
        assert "1 meeting)" in body  # not "1 meetings"
