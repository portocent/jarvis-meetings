"""Tests for the enrollment-sweep harness math (`tools/eval_voiceid_enrollment.py`).

Every number that tool reports is a claim about what production would do, which
only holds if `running_centroid` really reproduces `VoiceStore.enroll`. These
tests need no `pyannote.audio`, no WAV and no HF token — they are pure numpy on
synthetic vectors, so they run in milliseconds.

The model-bearing path is intentionally untested: it is lazily loaded and
guarded, and the crop embedding it depends on needs real audio.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.eval_voiceid_enrollment import (  # noqa: E402
    centroids_excluding_session,
    eligible_held_samples,
    panel_b,
    running_centroid,
    Sample,
    take_budget,
    weighted_session_vector,
)

DIM = 16


def _unit(rng: np.random.Generator) -> np.ndarray:
    v = rng.normal(size=DIM)
    return v / np.linalg.norm(v)


class TestRunningCentroidMatchesEnroll:
    def test_matches_live_enroll_step_by_step(self):
        """Mirror VoiceStore.enroll() exactly: normalize(c*n + v) EVERY step.

        This is the load-bearing test. `enroll` re-normalizes on each call
        (`jarvis/voiceid.py:313`), which is NOT the same as normalizing a flat
        sum at the end — an earlier version of this harness did the latter and
        the test caught it. If this drifts, every sweep number is fiction.
        """
        rng = np.random.default_rng(11)
        vecs = [_unit(rng) for _ in range(6)]
        c = None
        n = 0
        for v in vecs:
            c = v.copy() if c is None else c * float(n) + v
            n += 1
            c = c / np.linalg.norm(c)
        got = running_centroid(vecs)
        assert got is not None and np.allclose(got, c, atol=1e-12)

    def test_is_unit_length(self):
        rng = np.random.default_rng(13)
        got = running_centroid([_unit(rng) for _ in range(7)])
        assert got is not None
        assert float(np.linalg.norm(got)) == pytest.approx(1.0, abs=1e-12)

    def test_single_vector_is_itself(self):
        rng = np.random.default_rng(3)
        v = _unit(rng)
        got = running_centroid([v])
        assert got is not None and np.allclose(got, v, atol=1e-12)

    def test_empty_is_none(self):
        assert running_centroid([]) is None

    def test_order_matters_and_harness_is_order_stable(self):
        """Per-step renorm makes enroll order-dependent; a rerun must not be.

        Documented property, not a bug: reversing the input CAN move the
        centroid. What must hold is that the same order gives the same answer,
        so reported numbers are reproducible.
        """
        rng = np.random.default_rng(5)
        vecs = [_unit(rng) for _ in range(5)]
        a = running_centroid(vecs)
        b = running_centroid(list(vecs))
        assert a is not None and b is not None
        assert np.allclose(a, b, atol=1e-15)


class TestSweepDirection:
    """cos-to-truth must RISE with k — guards against an inverted sweep."""

    def test_more_samples_move_centroid_toward_truth(self):
        rng = np.random.default_rng(23)
        truth = _unit(rng)
        # Noisy observations around the truth; more of them average out noise.
        obs = [normalize(truth + 0.25 * rng.normal(size=DIM)) for _ in range(24)]

        def cos_k(k: int) -> float:
            c = running_centroid(obs[:k])
            assert c is not None
            return float(truth @ c)

        assert cos_k(24) > cos_k(6) > cos_k(1)
        # A 24-sample centroid should be recognizably close to the truth.
        assert cos_k(24) > 0.9

    def test_score_is_ordered_correctly_against_competitors(self):
        """A centroid for the right person must beat an unrelated one."""
        rng = np.random.default_rng(31)
        truth = _unit(rng)
        impostor = _unit(rng)
        q = normalize(truth + 0.15 * rng.normal(size=DIM))
        assert float(q @ truth) > float(q @ impostor)


class TestSessionAndBudgetVectors:
    def test_session_vector_is_duration_weighted(self):
        rng = np.random.default_rng(41)
        a, b = _unit(rng), _unit(rng)
        # A crop with 3x the weight must pull the result 3x closer.
        v1 = weighted_session_vector([(a, 1.0)])
        v2 = weighted_session_vector([(a, 1.0), (b, 3.0)])
        assert v1 is not None and v2 is not None
        d_bare = float(v1 @ b)
        d_weighted = float(v2 @ b)
        assert d_weighted > d_bare

    def test_take_budget_respects_the_cap(self):
        rng = np.random.default_rng(53)
        crops = [(_unit(rng), 10.0) for _ in range(6)]
        got, used = take_budget(crops, 20.0)
        assert got is not None
        assert used == 20.0
        first_two = weighted_session_vector(crops[:2])
        assert first_two is not None and np.allclose(got, first_two, atol=1e-12)

    def test_take_budget_reports_actual_duration(self):
        rng = np.random.default_rng(59)
        v = _unit(rng)
        got, used = take_budget([(v, 2.0)], 30.0)
        assert got is not None and np.allclose(got, v, atol=1e-12)
        assert used == 2.0

    def test_take_budget_rejects_empty_and_zero(self):
        assert take_budget([], 30.0) == (None, 0.0)
        assert take_budget([(np.ones(DIM), 5.0)], 0.0) == (None, 0.0)

    def test_take_budget_does_not_use_crop_that_exceeds_remaining_limit(self):
        first = np.array([1.0, 0.0])
        second = np.array([0.0, 1.0])
        got, used = take_budget([(first, 5.0), (second, 4.0)], 6.0)
        assert got is not None and np.allclose(got, first)
        assert used == 5.0

    def test_take_budget_can_skip_large_crop_and_use_later_small_ones(self):
        first = np.array([1.0, 0.0])
        second = np.array([0.0, 1.0])
        third = np.array([1.0, 1.0])
        got, used = take_budget(
            [(first, 7.0), (second, 4.0), (third, 2.0)], 6.0
        )
        expected = weighted_session_vector([(second, 4.0), (third, 2.0)])
        assert got is not None and expected is not None
        assert np.allclose(got, expected)
        assert used == 6.0

    def test_empty_session_vector_is_none(self):
        assert weighted_session_vector([]) is None


def normalize(v: np.ndarray) -> np.ndarray:
    return v / np.linalg.norm(v)


class TestSubsets:
    def test_enumerates_all_when_small(self):
        from tools.eval_voiceid_enrollment import subsets

        class S:
            def __init__(self, i):
                self.sid = f"s{i}"

        pool = [S(i) for i in range(5)]
        got = subsets(pool, 2, seed=0)
        assert len(got) == 10  # C(5,2)
        assert all(len(c) == 2 for c in got)

    def test_caps_large_combinations_deterministically(self):
        from tools.eval_voiceid_enrollment import MAX_DRAWS, subsets

        class S:
            def __init__(self, i):
                self.sid = f"s{i}"

        pool = [S(i) for i in range(40)]
        a = subsets(pool, 5, seed=3)
        b = subsets(pool, 5, seed=3)
        assert len(a) == len(b) == MAX_DRAWS
        assert a == b  # seeded, so a rerun reproduces the numbers

    def test_huge_combination_space_does_not_explode(self):
        """Regression: C(91,45) is ~10**26, so the full list must never be built.

        The old implementation called `list(itertools.combinations(...))` before
        sampling and hung on any identity with many sessions.
        """
        from tools.eval_voiceid_enrollment import subsets

        class S:
            def __init__(self, i):
                self.sid = f"s{i:03d}"

        pool = [S(i) for i in range(91)]
        got = subsets(pool, 45, seed=1)
        assert len(got) == 20  # MAX_DRAWS
        assert len({tuple(s.sid for s in c) for c in got}) == 20  # no dupes
        assert all(len(c) == 45 for c in got)

    def test_dedup_under_rejection_sampling(self):
        from tools.eval_voiceid_enrollment import subsets

        class S:
            def __init__(self, i):
                self.sid = f"s{i:03d}"

        got = subsets([S(i) for i in range(30)], 20, seed=7)
        keys = [tuple(s.sid for s in c) for c in got]
        assert len(keys) == len(set(keys))
        assert all(key == tuple(sorted(key)) for key in keys)

    def test_pool_order_does_not_affect_output(self):
        """Subsets sorts by session id, so input order cannot change a result.

        Required because `enroll`'s per-step renorm is order-dependent: without
        the sort, shuffling the pool would silently move every reported score.
        """
        from tools.eval_voiceid_enrollment import subsets

        class S:
            def __init__(self, i):
                self.sid = f"s{i:03d}"

        pool = [S(i) for i in range(12)]
        a = subsets(pool, 3, seed=1)
        b = subsets(list(reversed(pool)), 3, seed=1)
        assert [tuple(s.sid for s in c) for c in a] == \
               [tuple(s.sid for s in c) for c in b]


class TestSessionHoldout:
    def test_competitor_centroids_exclude_the_held_out_session(self):
        class S:
            def __init__(self, sid: str, vec: np.ndarray):
                self.sid = sid
                self.vec = vec

        by_person = {
            "alice": [
                S("held", np.array([0.0, 1.0])),
                S("alice-old", np.array([1.0, 0.0])),
            ],
            "bob": [
                S("held", np.array([1.0, 0.0])),
                S("bob-old", np.array([0.0, 1.0])),
            ],
        }

        centroids = centroids_excluding_session(by_person, "held")

        assert np.allclose(centroids["alice"], [1.0, 0.0])
        assert np.allclose(centroids["bob"], [0.0, 1.0])

    def test_paired_cohort_has_enough_references_for_every_k(self):
        class S:
            def __init__(self, sid: str):
                self.sid = sid
                self.vec = np.array([1.0, 0.0])

        by_person = {
            "thin": [S("t1"), S("t2"), S("t3")],
            "deep": [S(f"d{i}") for i in range(5)],
        }

        cohort = eligible_held_samples(by_person, min_references=3)

        assert len(cohort) == 5
        assert {slug for slug, _sample in cohort} == {"deep"}
        assert all(
            len([item for item in by_person[slug] if item.sid != held.sid]) >= 3
            for slug, held in cohort
        )

    def test_panel_b_thresholds_the_predicted_candidate(self, capsys):
        x = np.array([1.0, 0.0])
        y = np.array([0.0, 1.0])
        by_person = {
            "alice": [Sample(f"s{i}", "alice", "Alice", [(x, 1.0)])
                      for i in range(4)],
            "bob": [
                Sample("s0", "bob", "Bob", [(x, 1.0)]),
                *[Sample(f"s{i}", "bob", "Bob", [(y, 1.0)])
                  for i in range(1, 4)],
            ],
        }

        panel_b(by_person, kmax=2, seed=0, auto_at=0.80, suggest_at=0.70)

        output = capsys.readouterr().out
        assert "paired cohort: 8 held-out samples" in output
        assert "auto P" in output
        assert "87.5%" in output

    def test_k_larger_than_pool_is_empty(self):
        from tools.eval_voiceid_enrollment import subsets

        class S:
            def __init__(self, i):
                self.sid = f"s{i}"

        assert subsets([S(0), S(1)], 5, seed=0) == []


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
