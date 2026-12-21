"""The bench's scoring: alignment, silence cuts and WDER. Synthetic, no audio."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from eval_bench import _chunks, align, assign_words, score_words  # noqa: E402


def _w(tok: str, spk: str, start: float) -> tuple:
    return (tok, spk, start, start + 0.3)


class TestAlign:
    def test_identical_has_no_errors_and_pairs_everything(self):
        assert align(["a", "b", "c"], ["a", "b", "c"]) == (0, [(0, 0), (1, 1), (2, 2)])

    def test_substitution_deletion_insertion(self):
        dist, pairs = align(["a", "b", "c", "d"], ["a", "x", "c", "d", "e"])
        assert dist == 2  # b→x, +e
        assert pairs == [(0, 0), (1, 1), (2, 2), (3, 3)]
        assert align(["a", "b"], []) == (2, [])
        assert align([], ["a"]) == (1, [])


class TestChunks:
    def test_cut_only_where_nobody_speaks(self):
        ref = [_w("a", "A", 0.0), _w("b", "A", 0.2), _w("c", "B", 5.0)]
        hyp = [_w("a", "S0", 0.1), _w("c", "S1", 5.1)]
        chunks = _chunks(ref, hyp)
        assert [([w[0] for w in r], [w[0] for w in h]) for r, h in chunks] == [
            (["a", "b"], ["a"]),
            (["c"], ["c"]),
        ]


class TestScoreWords:
    def test_wder_counts_aligned_words_with_the_wrong_speaker(self):
        ref = [_w("hello", "A", 0.0), _w("there", "A", 0.4), _w("yes", "B", 2.0)]
        hyp = [_w("hello", "S0", 0.0), _w("there", "S1", 0.4), _w("yes", "S1", 2.0)]
        s = score_words(ref, hyp, {"S0": "A", "S1": "B"})
        assert s == {"ref_words": 3, "errors": 0, "aligned": 3, "wrong_speaker": 1}

    def test_unmapped_hypothesis_speaker_is_wrong(self):
        s = score_words([_w("hi", "A", 0.0)], [_w("hi", "S9", 0.0)], {})
        assert s["wrong_speaker"] == 1


class TestAssignWords:
    def test_most_overlap_wins_else_nearest_turn(self):
        turns = [(0.0, 1.0, "A"), (0.8, 2.0, "B"), (5.0, 6.0, "C")]
        words = [("x", None, 0.1, 0.5), ("y", None, 0.9, 1.6), ("z", None, 3.0, 3.2),
                 ("w", None, 4.5, 4.7)]
        assert [w[1] for w in assign_words(words, turns)] == ["A", "B", "B", "C"]

    def test_no_turns_leaves_no_speaker(self):
        assert assign_words([("x", "S0", 0.0, 1.0)], []) == [("x", None, 0.0, 1.0)]
