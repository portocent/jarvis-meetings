"""Abstract LLM client interface + Response dataclass + exception hierarchy.

This module knows nothing about any specific provider. Concrete backends
live next to this file and are looked up at runtime through the registry
in `jarvis/llm/__init__.py`.

The MVP ships a single concrete backend, `OpenAICompatibleClient`, which
speaks the OpenAI Chat Completions HTTP protocol — and through that one
shape it covers OpenAI direct, OpenRouter (gateway to Claude/GPT/Gemini/
Llama/etc.), Ollama, vLLM, LM Studio and any other compatible server.

Adding a non-OpenAI-compatible backend (Bedrock's native API, Anthropic
Messages API directly, etc.) is a matter of subclassing `LLMClient` and
registering a factory in `_REGISTRY` — no caller needs to change.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


@dataclass
class Response:
    """Result of a single synchronous LLM call.

    `cost_usd` may be `None` when the underlying provider does not return
    a per-call cost (e.g. local models, or some subscription paths). The
    `latency_ms` field measures the full wall time including transport
    setup, not only the API time.
    """

    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    cost_usd: float | None = None
    latency_ms: float = 0.0
    session_id: str | None = None
    stop_reason: str | None = None
    raw: dict | None = field(default=None, repr=False)


class LLMError(Exception):
    """Base class for any LLM-related failure."""


class LLMAuthError(LLMError):
    """Missing/expired/invalid credentials, or both OAuth and API key set."""


class LLMConfigError(LLMError):
    """Misconfiguration (unknown provider/mode, invalid combination)."""


class LLMTransportError(LLMError):
    """Network/transport-layer error (CLI not found, connection refused, timeout)."""


class LLMRateLimitError(LLMError):
    """Provider returned rate-limit / quota exceeded.

    Semantics: caller exceeded their per-minute or per-day quota — wait
    and retry. Distinct from `LLMTransientError` which is a server-side
    overload independent of the caller's quota.
    """


class LLMTransientError(LLMError):
    """Provider is healthy but temporarily can't serve this request.

    Covers HTTP 5xx that are explicitly documented as retryable: 502
    (bad gateway), 503 (service unavailable / model overloaded), 504
    (gateway timeout). The caller's billing and quotas are fine; the
    provider is just having a capacity spike.

    Callers should retry with exponential backoff. The default backoff
    in `summarize._call_with_retries` is the canonical place to handle
    this; new pipelines should reuse the same policy.
    """


class LLMClient(ABC):
    """Minimal interface used by all Jarvis pipelines that need an LLM.

    The contract is intentionally tiny: synchronous `complete()` that takes
    a single user prompt + an optional system prompt, and returns a
    `Response`. Streaming, multi-turn, and tool use are deliberately out
    of scope for the MVP; if a future caller needs them, the abstraction
    can be extended without breaking existing callers.
    """

    @abstractmethod
    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int = 8192,
    ) -> Response:
        """Send `prompt` to the model and return its full text response.

        Args:
            prompt: the user message text. The full transcript should be
                interpolated into this string by the caller.
            system: optional system prompt (instructions, persona). The
                concrete client decides how to forward it to the provider.
            max_tokens: hard cap on the response length. Concrete clients
                may not enforce it perfectly (Agent SDK, for instance,
                applies it through CLI settings).

        Returns:
            `Response` with the text + token accounting + raw provider
            metadata for the audit log.

        Raises:
            LLMAuthError: missing/invalid credentials.
            LLMConfigError: bad config (e.g. unsupported provider).
            LLMTransportError: network/transport failure.
            LLMRateLimitError: provider returned 429 / quota exceeded.
            LLMError: any other unexpected failure.
        """
