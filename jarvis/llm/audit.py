"""Append-only JSONL audit log of LLM calls.

Each line is a self-contained event with timestamp, model, token counts,
cost, latency and prompt/response size. The default path is
`~/Jarvis_Logs/llm_calls.jsonl` (configurable via `[llm.claude].audit_log`).

This is a minimal MVP audit. The full structured audit framework
(per-session directories, sanitization, retention policy) lives under
§5.23 of the roadmap. Keeping the format trivial here makes it forward
compatible: the future framework can keep ingesting this JSONL.

A failure to write the audit line is silently swallowed — it must never
block the actual LLM call.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .client import Response


def append_call(path: str | Path, response: Response, *, prompt_len: int) -> None:
    """Append a single JSONL line describing the LLM call.

    Args:
        path: file path (accepts `~`); parent directories are created if missing.
        response: the `Response` returned by the client.
        prompt_len: number of characters in the original user prompt
            (we only store the LENGTH, not the prompt content, to keep
            the audit log free of sensitive material).
    """
    p = Path(path).expanduser()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    entry = {
        "ts": time.time(),
        "model": response.model,
        "input_tokens": response.input_tokens,
        "output_tokens": response.output_tokens,
        "cache_read_tokens": response.cache_read_tokens,
        "cache_creation_tokens": response.cache_creation_tokens,
        "cost_usd": response.cost_usd,
        "latency_ms": round(response.latency_ms, 1),
        "session_id": response.session_id,
        "stop_reason": response.stop_reason,
        "prompt_chars": prompt_len,
        "response_chars": len(response.text),
    }
    try:
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, separators=(",", ":")) + "\n")
    except OSError:
        pass
