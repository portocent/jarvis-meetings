"""Word timings with Qwen3-ForcedAligner-0.6B instead of wav2vec2 (improvement plan, 2.2).

`align()` returns what `whisperx.align` returns ({"segments": [...], "word_segments": [...]}),
so diarization and `assign_word_speakers` in run_whisperx.py do not change. One model covers
the 11 languages of Qwen3-ASR; wav2vec2 needs a model per language.

The aligner drops punctuation and times each whitespace token that keeps a letter, digit or
apostrophe. Its times are mapped back onto the original tokens, so the words keep their
punctuation; a token with nothing to time (a lone "-") joins the word before it.
"""

from __future__ import annotations

import re
import sys

from asr_qwen3 import LANGS

SR = 16000
MODEL = "Qwen/Qwen3-ForcedAligner-0.6B"
_SENTENCE_END = re.compile(r"[.?!…][\"')\]]*$")


def _timed_words(text: str, items: list, offset: float, proc, step: float = 0.08) -> list[dict]:
    """Original tokens of `text` with the times of the aligner's `items` (one or more per token).

    A word the aligner gives no length (start == end, ~6 % of words) overlaps no diarization
    turn and would get no speaker, so it gets one timestamp step (`step`, 80 ms).
    """
    words: list[dict] = []
    i = 0
    for tok in text.split():
        cleaned = proc.clean_token(tok)
        n = len(proc.split_segment_with_chinese(cleaned)) if cleaned else 0
        if n == 0:
            if words:
                words[-1]["word"] += " " + tok
            continue
        part = items[i:i + n]
        if len(part) < n:
            raise ValueError(f"aligner returned {len(items)} items for {text!r}")
        start, end = offset + part[0].start_time, offset + part[-1].end_time
        words.append({"word": tok, "start": round(start, 3), "end": round(max(end, start + step), 3),
                      "score": 1.0})
        i += n
    if i != len(items):
        raise ValueError(f"aligner returned {len(items)} items, the text has {i}")
    return words


def _sentences(seg: dict, words: list[dict]) -> list[dict]:
    """Split a segment at words that end a sentence, like whisperx.align does."""
    out, cur = [], []
    for w in words:
        cur.append(w)
        if _SENTENCE_END.search(w["word"]):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    extra = {"avg_logprob": seg["avg_logprob"]} if "avg_logprob" in seg else {}
    return [{"start": ws[0]["start"], "end": ws[-1]["end"],
             "text": " ".join(w["word"] for w in ws), "words": ws, **extra} for ws in out]


def align(segments: list[dict], audio, lang: str, device: str, batch: int = 16) -> dict:
    import torch
    from qwen_asr import Qwen3ForcedAligner

    if lang in ("ja", "ko") or lang not in LANGS:
        raise ValueError(f"qwen3 aligner: language {lang!r} is not supported here")
    aligner = Qwen3ForcedAligner.from_pretrained(
        MODEL, dtype=torch.bfloat16 if device == "cuda" else torch.float32,
        device_map="cuda:0" if device == "cuda" else "cpu")
    proc = aligner.aligner_processor
    step = aligner.timestamp_segment_time / 1000
    todo = [s for s in segments if proc.tokenize_space_lang(s.get("text") or "")
            and (s["end"] - s["start"]) * SR >= 160]  # 10 ms: nothing to align below that
    items: dict[int, list] = {}
    i = 0
    # Batches of segments; on CUDA OOM halve the batch, down to one segment at a time.
    while i < len(todo):
        group = todo[i:i + batch]
        try:
            res = aligner.align(
                audio=[(audio[int(s["start"] * SR):int(s["end"] * SR)], SR) for s in group],
                text=[s["text"] for s in group], language=LANGS[lang])
            items.update({id(s): r.items for s, r in zip(group, res, strict=True)})
            i += len(group)
        except torch.OutOfMemoryError:
            if batch == 1:
                raise
            torch.cuda.empty_cache()
            batch //= 2
            print(f"qwen3 aligner: CUDA out of memory, batch -> {batch}", file=sys.stderr)
    del aligner
    out: list[dict] = []
    for s in segments:
        if id(s) not in items:
            out.append({"start": s["start"], "end": s["end"], "text": (s.get("text") or "").strip(),
                        "words": []})
            continue
        out += _sentences(s, _timed_words(s["text"], items[id(s)], s["start"], proc, step))
    return {"segments": out, "word_segments": [w for s in out for w in s["words"]]}
