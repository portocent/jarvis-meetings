"""Cross-session index helpers: `_meetings_for_{person,topic,date}` and
`_load_session_topics`.

These functions are what make the People / Daily / Topic notes in
Obsidian feel like a real knowledge graph instead of a folder dump.
They're pure functions over a list of `MeetingRef`, so the tests just
build a synthetic list and assert the filters do the right thing.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from jarvis.export_obsidian import (
    MeetingRef,
    _load_session_topics,
    _meetings_for_date,
    _meetings_for_person,
    _meetings_for_topic,
)

# ---------------------------------------------------------------------------
# Fixture: a small in-memory meeting list
# ---------------------------------------------------------------------------


@pytest.fixture
def meetings() -> list[MeetingRef]:
    """Six meetings spread across three dates and three participants.

    Distribution lets every filter test hit at least one positive
    and one negative case:

      2026-05-21 | 14:00 | Benny, Calen    | topics: AWS, Roadmap
      2026-05-21 | 16:00 | Benny           | topics: Roadmap
      2026-05-21 | 09:00 | Mary            | topics: AWS migration
      2026-05-20 | 10:00 | Benny, Mary     | topics: (none)
      2026-05-20 | 11:30 | Calen           | topics: aws  (case variant)
      2026-05-19 | 09:00 | You             | topics: Roadmap
    """
    return [
        MeetingRef(
            session_id="session_20260521_140000",
            date="2026-05-21",
            started_at="2026-05-21T14:00:00",
            duration_s=1800.0,
            title="Benny catchup",
            wikilink_target="2026-05-21 Benny catchup",
            participants=["Benny", "Calen Tilling"],
            topics=["AWS", "Roadmap"],
        ),
        MeetingRef(
            session_id="session_20260521_160000",
            date="2026-05-21",
            started_at="2026-05-21T16:00:00",
            duration_s=600.0,
            title="Roadmap review",
            wikilink_target="2026-05-21 Roadmap review",
            participants=["Benny"],
            topics=["Roadmap"],
        ),
        MeetingRef(
            session_id="session_20260521_090000",
            date="2026-05-21",
            started_at="2026-05-21T09:00:00",
            duration_s=1200.0,
            title="AWS sync",
            wikilink_target="2026-05-21 AWS sync",
            participants=["Mary Ann Smith"],
            topics=["AWS migration"],
        ),
        MeetingRef(
            session_id="session_20260520_100000",
            date="2026-05-20",
            started_at="2026-05-20T10:00:00",
            duration_s=900.0,
            title="Quarterly",
            wikilink_target="2026-05-20 Quarterly",
            participants=["Benny", "Mary Ann Smith"],
            topics=[],
        ),
        MeetingRef(
            session_id="session_20260520_113000",
            date="2026-05-20",
            started_at="2026-05-20T11:30:00",
            duration_s=300.0,
            title="Quick chat",
            wikilink_target="2026-05-20 Quick chat",
            participants=["Calen Tilling"],
            topics=["aws"],
        ),
        MeetingRef(
            session_id="session_20260519_090000",
            date="2026-05-19",
            started_at="2026-05-19T09:00:00",
            duration_s=120.0,
            title="Solo note",
            wikilink_target="2026-05-19 Solo note",
            participants=["You"],
            topics=["Roadmap"],
        ),
    ]


# ---------------------------------------------------------------------------
# _meetings_for_person
# ---------------------------------------------------------------------------


class TestMeetingsForPerson:
    def test_basic_match(self, meetings: list[MeetingRef]) -> None:
        out = _meetings_for_person(meetings, "Benny")
        ids = {m.session_id for m in out}
        assert ids == {
            "session_20260521_140000",
            "session_20260521_160000",
            "session_20260520_100000",
        }

    def test_case_insensitive(self, meetings: list[MeetingRef]) -> None:
        # Lowercase input — implementation lowers internally.
        out = _meetings_for_person(meetings, "benny")
        assert len(out) == 3

    def test_canonical_only(self, meetings: list[MeetingRef]) -> None:
        """`_meetings_for_person` matches on canonical names only —
        aliases are NOT resolved here (that's the catalog's job)."""
        # "Bob" is an alias in some catalogs but the MeetingRef stores
        # the already-canonicalized "Benny", so a query for "Bob"
        # finds nothing.
        out = _meetings_for_person(meetings, "Bob")
        assert out == []

    def test_excludes_you(self, meetings: list[MeetingRef]) -> None:
        """The recorder ("You") is never a node — the function MUST
        return empty rather than the "solo" meeting."""
        assert _meetings_for_person(meetings, "You") == []

    def test_empty_query_returns_empty(self, meetings: list[MeetingRef]) -> None:
        assert _meetings_for_person(meetings, "") == []
        assert _meetings_for_person(meetings, "   ") == []

    def test_dedup_within_meeting(self, meetings: list[MeetingRef]) -> None:
        """A participant listed twice in a single meeting must produce
        only ONE result entry — not a duplicate."""
        ref = MeetingRef(
            session_id="session_x",
            date="2026-01-01",
            started_at="",
            duration_s=0,
            title="t",
            wikilink_target="x",
            participants=["Benny", "Benny"],
        )
        out = _meetings_for_person([ref], "Benny")
        assert len(out) == 1


# ---------------------------------------------------------------------------
# _meetings_for_topic
# ---------------------------------------------------------------------------


class TestMeetingsForTopic:
    def test_case_fold_match(self, meetings: list[MeetingRef]) -> None:
        """`aws` and `AWS` must collide — same topic."""
        out = _meetings_for_topic(meetings, "AWS")
        ids = {m.session_id for m in out}
        # First meeting tagged "AWS" + last 2-date "aws".
        assert "session_20260521_140000" in ids
        assert "session_20260520_113000" in ids

    def test_no_fuzzy_match(self, meetings: list[MeetingRef]) -> None:
        """`AWS migration` should NOT collide with `AWS` (no substring
        matching). The user said: topic equality is exact (case-fold)."""
        out = _meetings_for_topic(meetings, "AWS migration")
        ids = {m.session_id for m in out}
        assert ids == {"session_20260521_090000"}

    def test_empty_query_returns_empty(self, meetings: list[MeetingRef]) -> None:
        assert _meetings_for_topic(meetings, "") == []
        assert _meetings_for_topic(meetings, "   ") == []

    def test_unknown_topic_returns_empty(self, meetings: list[MeetingRef]) -> None:
        assert _meetings_for_topic(meetings, "Nonexistent") == []


# ---------------------------------------------------------------------------
# _meetings_for_date
# ---------------------------------------------------------------------------


class TestMeetingsForDate:
    def test_filter_by_date(self, meetings: list[MeetingRef]) -> None:
        out = _meetings_for_date(meetings, "2026-05-21")
        assert len(out) == 3

    def test_sorted_ascending_chronologically(
        self, meetings: list[MeetingRef]
    ) -> None:
        """Daily notes read top-to-bottom, so the earliest meeting of
        the day must come first — the opposite of `list_sessions()`."""
        out = _meetings_for_date(meetings, "2026-05-21")
        starts = [m.started_at for m in out]
        # 09:00 → 14:00 → 16:00 ascending.
        assert starts == sorted(starts)
        assert starts[0].endswith("T09:00:00")
        assert starts[-1].endswith("T16:00:00")

    def test_empty_date_returns_empty(self, meetings: list[MeetingRef]) -> None:
        assert _meetings_for_date(meetings, "") == []

    def test_unknown_date_returns_empty(self, meetings: list[MeetingRef]) -> None:
        assert _meetings_for_date(meetings, "2099-01-01") == []

    def test_missing_started_at_is_not_hoisted_to_top_of_day(
        self, meetings: list[MeetingRef]
    ) -> None:
        """Regression: a meeting with no `started_at` must NOT lead the day.

        Recovered / migrated sessions can lack `started_at`. Sorting on
        `(started_at or "", session_id)` sorts the empty string before
        every ISO timestamp ("") so those meetings get hoisted to the
        head of the daily note, misreporting the day's chronology.

        The historical key is `(started_at or session_id)`, which keeps
        the empty-timestamp entries grouped with the other non-ISO keys
        and ordered deterministically among themselves.
        """
        undated_a = MeetingRef(
            session_id="session_20260521_110000",
            date="2026-05-21",
            started_at="",
            duration_s=60.0,
            title="(untitled - 20260521_110000)",
            wikilink_target="2026-05-21 (untitled - 20260521_110000)",
        )
        undated_b = MeetingRef(
            session_id="session_20260521_120000",
            date="2026-05-21",
            started_at="",
            duration_s=60.0,
            title="(untitled - 20260521_120000)",
            wikilink_target="2026-05-21 (untitled - 20260521_120000)",
        )
        out = _meetings_for_date([*meetings, undated_a, undated_b], "2026-05-21")
        ids = [m.session_id for m in out]
        assert len(ids) == 5

        # The three timestamped meetings keep chronological order.
        assert ids[:3] == [
            "session_20260521_090000",
            "session_20260521_140000",
            "session_20260521_160000",
        ]
        # Undated ones are NOT first, and are deterministic among themselves.
        assert ids[3:] == ["session_20260521_110000", "session_20260521_120000"]

    def test_all_undated_meetings_still_sorted_deterministically(self) -> None:
        refs = [
            MeetingRef(
                session_id=sid,
                date="2026-05-21",
                started_at="",
                duration_s=1.0,
                title="t",
                wikilink_target="t",
            )
            for sid in ("session_20260521_160000", "session_20260521_090000")
        ]
        # Input order is deliberately reversed vs. expected output.
        out = _meetings_for_date(refs, "2026-05-21")
        assert [m.session_id for m in out] == [
            "session_20260521_090000",
            "session_20260521_160000",
        ]


# ---------------------------------------------------------------------------
# _load_session_topics
# ---------------------------------------------------------------------------


class TestLoadSessionTopics:
    def _write(self, tmp_path: Path, sid: str, body: str) -> Path:
        sdir = tmp_path / sid
        sdir.mkdir()
        (sdir / f"{sid}.topics.json").write_text(body, encoding="utf-8")
        return sdir

    def test_missing_file_returns_empty(self, tmp_path: Path) -> None:
        sdir = tmp_path / "session_x"
        sdir.mkdir()
        assert _load_session_topics(sdir, "session_x") == []

    def test_valid_list_loaded_in_order(self, tmp_path: Path) -> None:
        sdir = self._write(
            tmp_path, "sx", json.dumps(["AWS", "Roadmap", "Hiring"])
        )
        assert _load_session_topics(sdir, "sx") == ["AWS", "Roadmap", "Hiring"]

    def test_dedupe_case_fold(self, tmp_path: Path) -> None:
        """Two topics that differ only in case collapse — first
        spelling wins. Same policy as `_canonicalize_topics_list`."""
        sdir = self._write(tmp_path, "sx", json.dumps(["AWS", "aws"]))
        out = _load_session_topics(sdir, "sx")
        assert out == ["AWS"]

    def test_drops_blank_and_non_string_entries(self, tmp_path: Path) -> None:
        sdir = self._write(
            tmp_path, "sx", json.dumps(["", "  ", 7, None, "Real"])
        )
        assert _load_session_topics(sdir, "sx") == ["Real"]

    def test_corrupt_json_returns_empty(self, tmp_path: Path) -> None:
        sdir = tmp_path / "sx"
        sdir.mkdir()
        (sdir / "sx.topics.json").write_text("{not json", encoding="utf-8")
        # MUST NOT raise — exporter robustness depends on this.
        assert _load_session_topics(sdir, "sx") == []

    def test_non_list_top_level_returns_empty(self, tmp_path: Path) -> None:
        sdir = self._write(tmp_path, "sx", json.dumps({"topics": ["AWS"]}))
        # Top-level dict is not the shape we expect → []
        assert _load_session_topics(sdir, "sx") == []
