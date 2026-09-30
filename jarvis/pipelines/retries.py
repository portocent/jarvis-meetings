"""Transient retry and backoff policy for LLM completions."""

from __future__ import annotations

import time
from collections.abc import Callable

from ..llm import LLMClient, LLMTransientError, Response

_TRANSIENT_MAX_RETRIES = 6
_TRANSIENT_BASE_DELAY_S = 1.0
_TRANSIENT_MAX_DELAY_S = 30.0


def complete_with_transient_backoff(
    client: LLMClient,
    *,
    prompt: str,
    system_prompt: str,
    max_output_tokens: int,
    printer: Callable[[str], None],
) -> Response:
    """Call `client.complete()` retrying transient 5xx with exponential backoff.

    Backoff schedule: 1s, 2s, 4s, 8s, 16s, 30s (capped).
    Non-transient errors propagate immediately.
    """
    last_exc: LLMTransientError | None = None
    for transient_attempt in range(_TRANSIENT_MAX_RETRIES + 1):
        try:
            return client.complete(
                prompt,
                system=system_prompt,
                max_tokens=max_output_tokens,
            )
        except LLMTransientError as e:
            last_exc = e
            if transient_attempt >= _TRANSIENT_MAX_RETRIES:
                break
            delay = min(
                _TRANSIENT_BASE_DELAY_S * (2 ** transient_attempt),
                _TRANSIENT_MAX_DELAY_S,
            )
            printer(
                f"   ⏳ Provider overloaded (HTTP 5xx). Retrying in "
                f"{delay:.0f}s "
                f"(attempt {transient_attempt + 1}/{_TRANSIENT_MAX_RETRIES})..."
            )
            time.sleep(delay)

    assert last_exc is not None
    raise LLMTransientError(
        f"Provider stayed overloaded after "
        f"{_TRANSIENT_MAX_RETRIES} retries (~"
        f"{int(_TRANSIENT_BASE_DELAY_S * (2 ** _TRANSIENT_MAX_RETRIES - 1))}s "
        f"of backoff). This is a provider-side capacity issue, not a "
        f"billing problem — your API key and quota are fine. Try again "
        f"in a few minutes, or switch to a less-loaded model "
        f"(e.g. `[llm.openai_compat].model` to a flash/mini tier).\n"
        f"Last error: {last_exc}"
    ) from last_exc
