"""Tests for the quality harness in `tools/eval_transcription.py`.

The name-spelling metric is the piece with real logic in it, and it is easy
to get confidently wrong: a plain edit-distance matcher reports that Jarvis
misspells "Chas Abbott" as "this" 3292 times. These tests pin the filters
that make it useful, and — just as important — that a missing exact-match
counter fails loudly instead of reporting 0 correct spellings.

Synthetic corpus only: no sessions are read from disk here.
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

import eval_transcription as ev  # noqa: E402

# ---------------------------------------------------------------------------
# edit distance
# ---------------------------------------------------------------------------


class TestEditDistance:
    def test_identical_is_zero(self):
        assert ev.edit_distance("gonzalo", "gonzalo") == 0

    def test_single_substitution(self):
        assert ev.edit_distance("gonzalo", "gonzaln") == 1

    def test_two_edits_within_cap(self):
        assert ev.edit_distance("ottmar", "osmar") == 2

    def test_beyond_cap_reports_over(self):
        assert ev.edit_distance("chas", "thisis") > ev._MAX_EDIT_DIST

    def test_common_word_can_sit_inside_the_cap(self):
        """Why edit distance alone cannot be the filter.

        "this" is 2 edits from "chas" — inside the cap. What excludes it is
        the onset filter plus per-session concentration, both covered below.
        """
        assert ev.edit_distance("chas", "this") <= ev._MAX_EDIT_DIST

    def test_length_gap_short_circuits(self):
        assert ev.edit_distance("a", "abcdefgh") > ev._MAX_EDIT_DIST


class TestNameForm:
    def test_possessive_is_stripped(self):
        """`jake's` must not read as a misspelling of `jake`."""
        assert ev.name_form("jake's") == "jake"
        assert ev.name_form("gonzalo's") == "gonzalo"

    def test_bare_apostrophe_stripped(self):
        assert ev.name_form("calen'") == "calen"

    def test_ordinary_word_unchanged(self):
        assert ev.name_form("taking") == "taking"


# ---------------------------------------------------------------------------
# variant + concentration filters
# ---------------------------------------------------------------------------


class TestIsVariant:
    def test_same_onset_and_close(self):
        assert ev._is_variant("tillin", ["tilling"]) is True

    def test_different_onset_rejected(self):
        # "mapping" is 1 edit from "tilling" but keeps a different onset.
        assert ev._is_variant("mapping", ["tilling"]) is False

    def test_length_gap_rejected(self):
        assert ev._is_variant("top", ["tilling"]) is False

    def test_unrelated_token_rejected(self):
        assert ev._is_variant("tapestry", ["tilling"]) is False


class TestConcentrated:
    def test_person_specific_token_accepted(self):
        # 6 mentions across 20 of their sessions, 0 elsewhere.
        assert ev._concentrated(6, 20, 0, 80) is True

    def test_uniform_token_rejected(self):
        """Present in every session equally: an ordinary word, not a name."""
        assert ev._concentrated(6, 20, 24, 80) is False

    def test_rates_not_raw_counts(self):
        """A person in most meetings must not make common words look like names.

        40 mentions in 88 sessions of 148 vs 40 in the other 60 is a rate of
        0.45 against 0.67 — spread, not concentrated.
        """
        assert ev._concentrated(40, 88, 40, 60) is False

    def test_zero_side_is_never_concentrated(self):
        assert ev._concentrated(10, 20, 0, 0) is False


# ---------------------------------------------------------------------------
# WER
# ---------------------------------------------------------------------------


class TestWordErrorRate:
    def test_identical_is_zero(self):
        assert ev.word_error_rate(["a", "b"], ["a", "b"]) == 0.0

    def test_one_substitution(self):
        assert ev.word_error_rate(["a", "b"], ["a", "c"]) == pytest.approx(0.5)

    def test_insertion_counts(self):
        assert ev.word_error_rate(["a"], ["a", "b"]) == pytest.approx(1.0)

    def test_empty_reference_is_undefined(self):
        assert ev.word_error_rate([], ["a"]) is None


# ---------------------------------------------------------------------------
# end-to-end metric on a synthetic corpus
# ---------------------------------------------------------------------------


def _sess(sid: str, names: dict[str, str], text: str) -> ev.Session:
    seg = ev.Session(
        session_id=sid,
        path=Path("/nonexistent"),
        duration_s=600.0,
        segments=[{"text": text, "speaker": "others", "speaker_id": "SPEAKER_00"}],
        confirmed=names,
    )
    return seg


class TestAnalyzeNames:
    def test_exact_matches_are_counted(self):
        """Regression: the exact counter was dropped, reporting 0 correct."""
        corpus = [
            _sess("s1", {"SPEAKER_00": "Gonzalo"}, "gonzalo is here and gonzalo spoke"),
            _sess("s2", {"SPEAKER_00": "Gonzalo"}, "gonzalo again"),
        ]
        report = ev.analyze_names(corpus, {})[0]
        assert report.canonical == "Gonzalo"
        assert report.exact == 3
        assert report.error_rate == 0.0

    def test_possessive_is_not_an_error(self):
        corpus = [
            _sess("s1", {"SPEAKER_00": "Jake"}, "jake's idea was jake's plan"),
            _sess("s2", {"SPEAKER_00": "Jake"}, "jake and jake"),
        ]
        report = ev.analyze_names(corpus, {})[0]
        assert report.exact == 4
        assert sum(report.variants.values()) == 0

    def test_concentrated_misspelling_is_caught(self):
        """`gonzal` only ever appears where Gonzalo spoke."""
        corpus = [
            _sess(f"s{i}", {"SPEAKER_00": "Gonzalo"}, f"gonzalo gonzal {i}")
            for i in range(6)
        ]
        corpus += [_sess(f"t{i}", {}, "this is a taking of column code") for i in range(6)]
        report = ev.analyze_names(corpus, {})[0]
        assert report.variants["gonzal"] == 6
        assert report.error_rate == pytest.approx(6 / 12)

    def test_common_words_are_not_reported_as_names(self):
        """The failure mode that made the first version unusable."""
        corpus = [
            _sess(f"s{i}", {"SPEAKER_00": "Calen Tilling"}, "tilling the tilling")
            for i in range(8)
        ]
        corpus += [_sess(f"t{i}", {}, "this taking column item more rate") for i in range(8)]
        report = ev.analyze_names(corpus, {})[0]
        assert sum(report.variants.values()) == 0

    def test_known_names_protect_each_other(self):
        """`Chas` must never be reported as a misspelling of `Chas Abbott`."""
        corpus = [
            _sess(f"s{i}", {"SPEAKER_00": "Chas Abbott"}, "chas and abbott")
            for i in range(5)
        ]
        reports = {r.canonical: r for r in ev.analyze_names(corpus, {})}
        assert reports["Chas Abbott"].exact == 10
        assert sum(reports["Chas Abbott"].variants.values()) == 0


class TestSessionShape:
    def test_mic_segments_are_not_counted_as_unattributed(self):
        """`you` has speaker_id None by design; counting it reports ~100%."""
        sess = ev.Session(
            session_id="s",
            path=Path("/nonexistent"),
            duration_s=120.0,
            segments=[
                {"text": "a", "speaker": "you", "speaker_id": None},
                {"text": "b", "speaker": "you", "speaker_id": None},
                {"text": "c", "speaker": "others", "speaker_id": "SPEAKER_00"},
                {"text": "d", "speaker": "others", "speaker_id": None},
            ],
        )
        shape = ev.session_shape(sess)
        assert shape["unattributed_segments"] == 1
        assert shape["unattributed_segment_pct"] == pytest.approx(50.0)

    def test_diarizer_unknown_counts_as_unattributed(self):
        sess = ev.Session(
            session_id="s",
            path=Path("/nonexistent"),
            duration_s=60.0,
            segments=[
                {
                    "text": "a",
                    "speaker": "others",
                    "speaker_id": "SPEAKER_UNKNOWN",
                    "start": 0.0,
                    "end": 30.0,
                }
            ],
        )
        assert ev.session_shape(sess)["unattributed_talk_pct"] == pytest.approx(100.0)

    def test_legacy_all_zero_confidence_is_unmeasured(self):
        sess = ev.Session(
            session_id="s",
            path=Path("/nonexistent"),
            duration_s=1.0,
            segments=[{"text": "a", "avg_logprob": 0.0}],
        )
        assert sess.has_real_confidence is False

    def test_real_confidence_detected(self):
        sess = ev.Session(
            session_id="s",
            path=Path("/nonexistent"),
            duration_s=1.0,
            segments=[{"text": "a", "avg_logprob": -0.4}],
        )
        assert sess.has_real_confidence is True


def test_counter_totals_are_sane():
    """Guard against a filter silently dropping every token."""
    c = Counter(ev.name_form(t) for t in ev.tokens("Jake's and jake's name"))
    assert c == Counter({"jake": 2, "and": 1, "name": 1})
