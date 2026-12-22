import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
qfa = pytest.importorskip("qwen_asr.inference.qwen3_forced_aligner")
import align_qwen3  # noqa: E402


def _items(*spans):
    return [SimpleNamespace(start_time=s, end_time=e) for s, e in spans]


def test_times_go_back_to_the_original_tokens_with_their_punctuation():
    proc = qfa.Qwen3ForceAlignProcessor()
    text = "Hello, Bob - it's done. Ready?"
    # The aligner times 5 tokens: Hello Bob it's done Ready ("-" has nothing to time).
    assert proc.tokenize_space_lang(text) == ["Hello", "Bob", "it's", "done", "Ready"]
    items = _items((0.0, 0.4), (0.5, 0.8), (1.0, 1.2), (1.2, 1.5), (2.0, 2.3))
    words = align_qwen3._timed_words(text, items, 10.0, proc)
    assert [w["word"] for w in words] == ["Hello,", "Bob -", "it's", "done.", "Ready?"]
    assert (words[0]["start"], words[-1]["end"]) == (10.0, 12.3)

    segs = align_qwen3._sentences({"start": 10.0, "end": 12.5, "text": text}, words)
    assert [s["text"] for s in segs] == ["Hello, Bob - it's done.", "Ready?"]
    assert [(s["start"], s["end"]) for s in segs] == [(10.0, 11.5), (12.0, 12.3)]


def test_a_count_mismatch_is_an_error_not_a_silent_shift():
    proc = qfa.Qwen3ForceAlignProcessor()
    with pytest.raises(ValueError):
        align_qwen3._timed_words("one two three", _items((0, 1), (1, 2)), 0.0, proc)
    with pytest.raises(ValueError):
        align_qwen3._timed_words("one two", _items((0, 1), (1, 2), (2, 3)), 0.0, proc)


def test_a_word_with_no_length_gets_one_step_so_it_can_get_a_speaker():
    proc = qfa.Qwen3ForceAlignProcessor()
    words = align_qwen3._timed_words("yeah right", _items((1.0, 1.0), (1.2, 1.5)), 0.0, proc)
    assert [(w["start"], w["end"]) for w in words] == [(1.0, 1.08), (1.2, 1.5)]
