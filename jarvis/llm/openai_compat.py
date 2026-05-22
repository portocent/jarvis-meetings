"""Provider-agnostic LLMClient backed by the OpenAI Chat Completions HTTP protocol.

The OpenAI Chat Completions API has become the de-facto lingua franca of
LLM endpoints: the same HTTP shape is implemented by OpenAI itself,
OpenRouter, vLLM, LM Studio, Ollama, llama.cpp's server, Together,
Fireworks, Anyscale and dozens of others. So a single client with a
configurable `base_url` + `api_key` + `model` covers all of them.

Concrete recipes:

| Provider     | base_url                                 | api_key_env          | model example                       |
|--------------|------------------------------------------|----------------------|-------------------------------------|
| OpenRouter   | https://openrouter.ai/api/v1             | OPENROUTER_API_KEY   | anthropic/claude-sonnet-4.5         |
| OpenAI       | https://api.openai.com/v1                | OPENAI_API_KEY       | gpt-4o                              |
| Ollama       | http://localhost:11434/v1                | (any non-empty)      | llama3.1:8b                         |
| vLLM         | http://localhost:8000/v1                 | (any non-empty)      | meta-llama/Llama-3.1-8B-Instruct    |
| LM Studio    | http://localhost:1234/v1                 | (any non-empty)      | (whatever you loaded)               |

Local servers (Ollama / vLLM / LM Studio) accept any non-empty `api_key`
because the OpenAI SDK requires a value, but they do not validate it.
We use `"local"` by convention.
"""

from __future__ import annotations

import os
import time

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    NotFoundError,
    OpenAI,
    RateLimitError,
)

from .client import (
    LLMAuthError,
    LLMClient,
    LLMConfigError,
    LLMError,
    LLMRateLimitError,
    LLMTransientError,
    LLMTransportError,
    Response,
)

# HTTP statuses we treat as transient provider-side overload, independent
# of the caller's billing or quota. The OpenAI SDK reports these via the
# generic `APIStatusError` (whereas 401/403/404/429 each get their own
# subclass), so we have to classify them by status_code here.
#
# Sources for what counts as "retryable" per provider:
#   - OpenAI: https://platform.openai.com/docs/guides/error-codes — 502, 503
#   - Anthropic: 503 (Overloaded), 529 (system overloaded)
#   - Google AI / Gemini: 503 (UNAVAILABLE — "high demand"), 504
_TRANSIENT_HTTP_STATUSES = frozenset({502, 503, 504, 529})


class OpenAICompatibleClient(LLMClient):
    """LLMClient that speaks the OpenAI Chat Completions protocol.

    Synchronous and stateless. Each `complete()` call opens (or re-uses,
    via the SDK's connection pool) an HTTP connection, sends the request
    and parses the response into a `Response`.

    The client raises Jarvis-typed exceptions (`LLMAuthError`,
    `LLMRateLimitError`, etc.) regardless of which provider returned the
    underlying error, so callers can write provider-agnostic retry logic.
    """

    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        api_key_env: str,
        extra_headers: dict[str, str] | None = None,
        audit_log_path: str | None = None,
        timeout_s: float = 120.0,
    ) -> None:
        self.model = model
        self.base_url = base_url
        self.api_key_env = api_key_env
        self.extra_headers = dict(extra_headers or {})
        self.audit_log_path = audit_log_path
        self.timeout_s = timeout_s

        api_key = os.environ.get(api_key_env)
        if not api_key:
            # Local servers (Ollama / vLLM / LM Studio) typically don't
            # validate the key; we accept a stub for them and only fail
            # for remote URLs.
            if self._is_local_url(base_url):
                api_key = "local"
            else:
                raise LLMAuthError(
                    f"No API key found in ${api_key_env}. "
                    f"For provider at {base_url} you need to:\n"
                    f"  export {api_key_env}=<your_api_key>\n"
                    f"(get one from the provider's dashboard)."
                )

        try:
            self._client = OpenAI(
                api_key=api_key,
                base_url=base_url,
                default_headers=self.extra_headers or None,
                timeout=httpx.Timeout(timeout_s, connect=10.0),
                max_retries=0,  # we do our own classification
            )
        except Exception as e:
            raise LLMConfigError(
                f"Could not initialize OpenAI client for {base_url}: {e}"
            ) from e

    @staticmethod
    def _is_local_url(url: str) -> bool:
        return any(
            tok in url for tok in ("localhost", "127.0.0.1", "0.0.0.0", "::1")
        )

    def complete(
        self,
        prompt: str,
        *,
        system: str | None = None,
        max_tokens: int = 8192,
    ) -> Response:
        messages: list[dict] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        t0 = time.monotonic()
        try:
            completion = self._client.chat.completions.create(
                model=self.model,
                messages=messages,
                max_tokens=max_tokens,
            )
        except AuthenticationError as e:
            raise LLMAuthError(f"Authentication failed: {e}") from e
        except RateLimitError as e:
            raise LLMRateLimitError(f"Rate-limited by provider: {e}") from e
        except (APIConnectionError, APITimeoutError) as e:
            raise LLMTransportError(f"Transport error contacting {self.base_url}: {e}") from e
        except NotFoundError as e:
            raise LLMConfigError(
                f"Model {self.model!r} not found on {self.base_url}. "
                f"Check the model name and that this provider serves it. "
                f"Underlying: {e}"
            ) from e
        except BadRequestError as e:
            raise LLMConfigError(f"Bad request (model/params rejected): {e}") from e
        except APIStatusError as e:
            # 5xx that the provider's docs explicitly mark as retryable
            # (e.g. Gemini 503 "high demand") are not the caller's fault
            # and not a config issue — surface them as `LLMTransientError`
            # so retry-aware callers (summarize._call_with_retries) can
            # back off and try again.
            if e.status_code in _TRANSIENT_HTTP_STATUSES:
                raise LLMTransientError(
                    f"Provider returned HTTP {e.status_code} "
                    f"(transient — model overloaded or temporarily "
                    f"unavailable): {e}"
                ) from e
            raise LLMError(f"Provider returned HTTP {e.status_code}: {e}") from e

        latency_ms = (time.monotonic() - t0) * 1000.0

        if not completion.choices:
            raise LLMError("Provider returned no choices in the response.")
        choice = completion.choices[0]
        text = choice.message.content or ""
        finish_reason = choice.finish_reason

        usage = completion.usage
        input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "completion_tokens", 0) or 0)

        cache_read = 0
        prompt_details = getattr(usage, "prompt_tokens_details", None)
        if prompt_details is not None:
            cache_read = int(getattr(prompt_details, "cached_tokens", 0) or 0)

        # OpenRouter (non-standard) exposes cost directly under usage.cost.
        # OpenAI itself does not return cost, so this stays None there.
        cost = None
        if usage is not None:
            cost_attr = getattr(usage, "cost", None)
            if cost_attr is not None:
                try:
                    cost = float(cost_attr)
                except (TypeError, ValueError):
                    cost = None

        response = Response(
            text=text,
            model=completion.model or self.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read,
            cache_creation_tokens=0,
            cost_usd=cost,
            latency_ms=latency_ms,
            session_id=getattr(completion, "id", None),
            stop_reason=finish_reason,
            raw={
                "system_fingerprint": getattr(completion, "system_fingerprint", None),
                "created": getattr(completion, "created", None),
            },
        )

        if self.audit_log_path:
            try:
                from .audit import append_call

                append_call(self.audit_log_path, response, prompt_len=len(prompt))
            except Exception:
                pass

        return response
