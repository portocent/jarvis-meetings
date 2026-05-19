"""In-memory mock LLMClient for experimentation without burning credits.

Does NOT call any network or subprocess. The constructor takes a list of
scripted responses (plain strings or pre-built `Response` objects); each
`complete()` call consumes the next one in order.

Useful for:
  - Sketching the §5.18 summarize prompts without spending API/subscription
    credits on every iteration.
  - Manual integration tests where deterministic output is required.
"""

from __future__ import annotations

from collections import deque

from .client import LLMClient, LLMError, Response


class MockLLMClient(LLMClient):
    """Deterministic LLMClient that returns pre-scripted responses."""

    def __init__(
        self,
        responses: list[str | Response],
        *,
        model: str = "mock-1",
    ) -> None:
        self.model = model
        self._queue: deque[Response] = deque(
            r if isinstance(r, Response) else Response(text=r, model=model)
            for r in responses
        )
        self.calls: list[dict] = []

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int = 8192,
    ) -> Response:
        self.calls.append(
            {"prompt": prompt, "system": system, "max_tokens": max_tokens}
        )
        if not self._queue:
            raise LLMError(
                "MockLLMClient: ran out of scripted responses "
                f"after {len(self.calls)} call(s)."
            )
        return self._queue.popleft()
