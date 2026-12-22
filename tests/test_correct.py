"""LLM word corrector: only `replace` on /words/<i>/text gets through."""
import json

import pytest

from jarvis.llm.mock import MockLLMClient
from jarvis.pipelines.correct import PatchError, correct_words, validate_patch


def test_validate_patch_refuses_anything_but_word_replaces():
    ok = {"patch": [{"op": "replace", "path": "/words/1/text", "value": "Calen"}]}
    assert validate_patch(ok, 3) == {1: "Calen"}
    for bad in (
        {"patch": [{"op": "remove", "path": "/words/1"}]},
        {"patch": [{"op": "replace", "path": "/words/1/id", "value": "x"}]},
        {"patch": [{"op": "replace", "path": "/words/3/text", "value": "x"}]},  # out of range
        {"patch": [{"op": "replace", "path": "/words/0/text", "value": " "}]},  # would delete
        {"words": []},
    ):
        with pytest.raises(PatchError):
            validate_patch(bad, 3)


def test_correct_words_applies_good_chunks_and_keeps_refused_ones():
    words = ["call", "callen", "now", "then", "dep", "loy"]
    good = json.dumps({"patch": [{"op": "replace", "path": "/words/1/text", "value": "Calen"}]})
    bad = '```json\n{"patch": [{"op": "add", "path": "/words/0", "value": "x"}]}\n```'
    client = MockLLMClient([good, bad])
    out, n = correct_words(client, words, language="English", glossary=["Calen Tilling"],
                           chunk=3, workers=1, printer=lambda _: None)
    assert out == ["call", "Calen", "now", "then", "dep", "loy"] and n == 1
    assert "Calen Tilling" in client.calls[0]["system"]
