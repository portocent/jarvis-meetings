"""Pure-function helpers in `jarvis.export_obsidian` — sanitization,
formatting, and small data shapers that should never touch the
filesystem.

These tests run in microseconds and form the bottom of the test
pyramid: any regression here propagates everywhere, so they catch
problems early without anyone having to set up a vault.
"""
from __future__ import annotations

import pytest

from jarvis.export_obsidian import (
    Participant,
    _canonicalize_topics_list,
    _date_from_session_id,
    _extended_name_lookup,
    _format_hms,
    _meeting_title_for_ref,
    _name_to_participant_index,
    _safe_filename,
    _safe_wikilink_text,
    _topic_filename_stem,
    _yaml_list,
    _yaml_str,
)


# ---------------------------------------------------------------------------
# _safe_filename / _safe_wikilink_text
# ---------------------------------------------------------------------------


class TestSafeFilename:
    """`_safe_filename` must produce a path-safe string across OSes.

    It's used everywhere we turn a human name (meeting title, topic,
    person canonical) into a `.md` filename, so failures here lead
    to OSError at write time.
    """

    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("Plain Title", "Plain Title"),
            # Illegal filename chars on Windows / macOS get replaced.
            ("Q3: roadmap", "Q3- roadmap"),
            ("path/with/slash", "path-with-slash"),
            ("bad\\back", "bad-back"),
            ("with*asterisk", "with-asterisk"),
            ('"quoted"', "-quoted-"),
            # Multi-space collapse + edge trim.
            ("  double   space  ", "double space"),
            # Trailing dots/spaces (Windows trips on these).
            ("name...   ", "name"),
            # Empty input falls back to the configured default.
            ("", "untitled"),
            ("   ", "untitled"),
        ],
    )
    def test_sanitizes_correctly(self, raw: str, expected: str) -> None:
        assert _safe_filename(raw) == expected

    def test_respects_custom_fallback(self) -> None:
        assert _safe_filename("", fallback="anon") == "anon"

    def test_preserves_unicode_letters(self) -> None:
        """Non-ASCII letters (acentos, ñ, etc.) must survive — they're
        legal on every modern filesystem and people's names use them."""
        assert _safe_filename("Jacobó Núñez") == "Jacobó Núñez"


class TestSafeWikilinkText:
    """`_safe_wikilink_text` strips chars that would break `[[…]]` syntax."""

    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("Benny", "Benny"),
            ("Alice [Smith]", "Alice Smith"),  # brackets break wikilinks
            ("With|pipe", "Withpipe"),         # pipe = alias separator
            ("With#hash", "Withhash"),         # hash = section anchor
            ("  trim  ", "trim"),
            ("", ""),
        ],
    )
    def test_strips_illegal_link_chars(self, raw: str, expected: str) -> None:
        assert _safe_wikilink_text(raw) == expected


# ---------------------------------------------------------------------------
# _format_hms / _date_from_session_id
# ---------------------------------------------------------------------------


class TestFormatHMS:
    @pytest.mark.parametrize(
        "secs, expected",
        [
            (0, "00:00:00"),
            (None, "00:00:00"),
            (-5.0, "00:00:00"),    # negative → zero, not crash
            (45.4, "00:00:45"),    # rounds DOWN at <0.5
            (45.5, "00:00:46"),    # rounds UP at >=0.5 (banker's = round half to even,
                                   # but for >0.5 always up)
            (60.0, "00:01:00"),
            (3661.0, "01:01:01"),
            (36000.0, "10:00:00"),
        ],
    )
    def test_formats_durations(self, secs, expected: str) -> None:
        assert _format_hms(secs) == expected


class TestDateFromSessionId:
    @pytest.mark.parametrize(
        "sid, expected",
        [
            ("session_20260521_140028", "2026-05-21"),
            ("session_19990101_000000", "1999-01-01"),
            # Garbage in, empty out — caller treats "" as "no date".
            ("garbage", ""),
            ("session_abc_def", ""),
            ("", ""),
        ],
    )
    def test_extracts_iso_date(self, sid: str, expected: str) -> None:
        assert _date_from_session_id(sid) == expected


class TestMeetingTitleForRef:
    """Stable display title for cross-session references.

    Empty/whitespace titles should NOT collapse multiple meetings of
    the same day into the same wikilink — each gets a unique
    "(untitled - <short_id>)" suffix.
    """

    def test_uses_raw_when_present(self) -> None:
        assert (
            _meeting_title_for_ref("session_20260521_140028", "Benny catchup")
            == "Benny catchup"
        )

    def test_strips_whitespace_around_title(self) -> None:
        assert (
            _meeting_title_for_ref("session_20260521_140028", "  ok  ")
            == "ok"
        )

    def test_falls_back_to_untitled_short_id(self) -> None:
        out = _meeting_title_for_ref("session_20260521_140028", "")
        assert out == "(untitled - 20260521_140028)"

    def test_unique_per_session_when_untitled(self) -> None:
        a = _meeting_title_for_ref("session_20260521_140028", "")
        b = _meeting_title_for_ref("session_20260521_153012", "")
        assert a != b


# ---------------------------------------------------------------------------
# YAML helpers
# ---------------------------------------------------------------------------


class TestYamlStr:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            ("plain", '"plain"'),
            ('has "quote"', '"has \\"quote\\""'),
            ("back\\slash", '"back\\\\slash"'),
            ("", '""'),
        ],
    )
    def test_escapes_internal_chars(self, raw: str, expected: str) -> None:
        assert _yaml_str(raw) == expected


class TestYamlList:
    def test_empty_list_is_yaml_empty_sequence(self) -> None:
        assert _yaml_list([]) == "[]"

    def test_single_element(self) -> None:
        assert _yaml_list(["foo"]) == '["foo"]'

    def test_quotes_every_element(self) -> None:
        assert (
            _yaml_list(["a", "b", "c"])
            == '["a", "b", "c"]'
        )


# ---------------------------------------------------------------------------
# Topic helpers
# ---------------------------------------------------------------------------


class TestCanonicalizeTopicsList:
    """De-dupes case-insensitively while preserving the first spelling.

    This is the policy that prevents "AWS migration" and
    "AWS Migration" from forking into two topic nodes when the LLM
    is inconsistent within a single response.
    """

    def test_empty_returns_empty(self) -> None:
        assert _canonicalize_topics_list([]) == []

    def test_drops_blank_entries(self) -> None:
        assert _canonicalize_topics_list(["", "  ", "Real"]) == ["Real"]

    def test_dedupe_case_fold(self) -> None:
        out = _canonicalize_topics_list(["AWS migration", "aws migration"])
        # First spelling wins.
        assert out == ["AWS migration"]

    def test_preserves_insertion_order(self) -> None:
        out = _canonicalize_topics_list(["Beta", "Alpha", "beta"])
        assert out == ["Beta", "Alpha"]

    def test_trims_whitespace_before_dedupe(self) -> None:
        out = _canonicalize_topics_list(["  Topic  ", "topic"])
        assert out == ["Topic"]


class TestTopicFilenameStem:
    def test_strips_illegal_chars_keeps_case(self) -> None:
        # `_safe_filename` does the sanitization; this thin wrapper
        # exists so the rest of the exporter never accidentally
        # uses the wrong default-fallback for topics.
        assert _topic_filename_stem("AWS / Migration") == "AWS - Migration"

    def test_empty_returns_empty(self) -> None:
        # Differs from `_safe_filename`'s "untitled" fallback —
        # `_topic_filename_stem` MUST return "" for blank input so
        # the upserter can skip writing a `Topics/untitled.md`.
        assert _topic_filename_stem("") == ""
        assert _topic_filename_stem("   ") == ""


# ---------------------------------------------------------------------------
# Name lookups
# ---------------------------------------------------------------------------


class TestNameLookups:
    """`_extended_name_lookup` is the join point between session
    participants and the global catalog. Bugs here mean mentions of
    people who weren't in this meeting don't get linked."""

    def test_participants_only_when_catalog_empty(
        self, sample_participants: list[Participant]
    ) -> None:
        lookup = _extended_name_lookup(sample_participants, {})
        assert "benny" in lookup
        assert "calen tilling" in lookup
        # Aliases collected by the participants list are also in
        # the lookup — that's the contract of the base index.
        assert "calen" in lookup

    def test_catalog_only_adds_non_participants(
        self, sample_participants: list[Participant], sample_people_catalog
    ) -> None:
        lookup = _extended_name_lookup(sample_participants, sample_people_catalog)
        # Mary is in the catalog but NOT in participants.
        assert "mary ann smith" in lookup
        # Benny's aliases from the catalog (Ricardo) also land in
        # the lookup because the participant's `person` was set.
        # NOTE: `_name_to_participant_index` already adds person.aliases,
        # so this just confirms the extended variant doesn't drop them.
        assert "ricardo" in lookup

    def test_participants_win_over_catalog_collision(
        self, sample_people_catalog
    ) -> None:
        """If a catalog alias collides with a participant name, the
        participant wins — they're the source of truth for THIS meeting."""
        custom_p = Participant(
            display_name="Benny (different)", is_self=False, aliases=[]
        )
        lookup = _extended_name_lookup([custom_p], sample_people_catalog)
        # "benny (different)" is from the participant, "benny" comes
        # from the catalog fallback. Both lookups should resolve to
        # something; we just check the participant didn't lose its slot.
        assert lookup["benny (different)"].display_name == "Benny (different)"

    def test_base_index_matches_extended_for_participants(
        self, sample_participants: list[Participant]
    ) -> None:
        base = _name_to_participant_index(sample_participants)
        ext = _extended_name_lookup(sample_participants, {})
        # Empty catalog → the two should be equal.
        assert base == ext
