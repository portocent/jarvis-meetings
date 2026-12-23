"""Fix speech-recognition mistakes word by word, never touching timing or speakers.

anarlog's `transcript-patch` contract: the LLM sees the words as a JSON
document and answers with an RFC 6902 JSON Patch that may only `replace`
`/words/<i>/text`. It cannot add, drop or reorder words, so every word keeps
its timestamps and speaker. A patch with any other operation is refused
whole. Jarvis adds a glossary (people, workstreams, topics) so names come
out right, which anarlog does not have.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from ..llm import LLMClient
from .retries import complete_with_transient_backoff

SYSTEM = """You correct speech-recognition (ASR) transcript words in {language} and respond with an RFC 6902 JSON Patch.

OUTPUT CONTRACT
- Output exactly one JSON object with this shape: {{"patch":[...]}}.
- If no correction is needed, return {{"patch":[]}}.
- No markdown code fences, no explanation.

PATCH RULES
- The input document shape is {{"words":[{{"id":0,"text":"..."}}]}}.
- Only use "replace" operations, only on "/words/<index>/text".
- Never add, remove, reorder or move words. Never return an empty text.

EDITING GUIDANCE
- Fix only clear recognition mistakes: a wrong word that sounds like the right one, a misspelled name or term.
- Do not fix grammar, do not remove filler words or repetitions, do not paraphrase: people really speak like that.
- Leave punctuation and casing alone unless a name is wrong.
- If uncertain, leave the word unchanged.
{glossary}"""

_PATH_RE = re.compile(r"/words/(\d+)/text")


class PatchError(ValueError):
    pass


def validate_patch(payload: object, n_words: int) -> dict[int, str]:
    """`{index: new_text}` from an LLM answer, or PatchError if any op breaks the contract."""
    if not isinstance(payload, dict) or not isinstance(payload.get("patch"), list):
        raise PatchError('expected {"patch": [...]}')
    out: dict[int, str] = {}
    for op in payload["patch"]:
        if not isinstance(op, dict) or op.get("op") != "replace":
            raise PatchError(f"not a replace: {op!r}")
        m = _PATH_RE.fullmatch(str(op.get("path", "")))
        if not m or int(m.group(1)) >= n_words:
            raise PatchError(f"bad path: {op.get('path')!r}")
        value = op.get("value")
        if not isinstance(value, str) or not value.strip() or len(value) > 60:
            raise PatchError(f"bad value: {value!r}")
        out[int(m.group(1))] = value.strip()
    return out


def _parse(text: str) -> object:
    text = text.strip()
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b < a:
        raise PatchError("no JSON object in the answer")
    try:
        return json.loads(text[a:b + 1])
    except ValueError as e:
        raise PatchError(f"invalid JSON: {e}") from None


def glossary_block(terms: list[str]) -> str:
    terms = sorted({t.strip() for t in terms if t and t.strip()})
    if not terms:
        return ""
    return ("\nGLOSSARY (names and terms used in these meetings; when a word sounds like one "
            "of these, use this spelling):\n" + ", ".join(terms[:400]) + "\n")


def correct_words(
    client: LLMClient,
    words: list[str],
    *,
    language: str,
    glossary: list[str] | None = None,
    chunk: int = 250,
    workers: int = 8,
    printer: Callable[[str], None] = print,
) -> tuple[list[str], int]:
    """Corrected copy of `words` and how many changed. A chunk whose answer
    breaks the contract stays as it was (logged), so this never loses words."""
    system = SYSTEM.format(language=language, glossary=glossary_block(glossary or []))
    def fix(start: int) -> dict[int, str]:
        part = words[start:start + chunk]
        doc = {"words": [{"id": i, "text": w} for i, w in enumerate(part)]}
        prompt = "Apply corrections to this transcript JSON document:\n\n" + json.dumps(
            doc, ensure_ascii=False)
        try:
            resp = complete_with_transient_backoff(
                client, prompt=prompt, system_prompt=system,
                max_output_tokens=16000,  # thinking models spend part of it
                printer=printer)
            return validate_patch(_parse(resp.text), len(part))
        except PatchError as e:
            printer(f"   ⚠️  words {start}-{start + len(part)}: patch refused ({e})")
            return {}

    out = list(words)
    changed = 0
    starts = range(0, len(words), chunk)
    # Chunks are independent: parallel calls turn minutes into seconds.
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start, fixes in zip(starts, pool.map(fix, starts), strict=True):
            for i, text in fixes.items():
                if out[start + i] != text:
                    out[start + i] = text
                    changed += 1
    return out, changed
