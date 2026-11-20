"""LLM client abstraction (§5.17) — provider-agnostic.

Jarvis pipelines that need an LLM (post-session summarize, future agent
orchestration, etc.) consume only the `LLMClient` interface and the
`Response` dataclass. Concrete providers are looked up in a registry,
so adding a new one is one import + one entry in `_REGISTRY`.

Today the registry has a single entry:

  - `"openai_compat"` → `OpenAICompatibleClient`, which speaks the OpenAI
    Chat Completions HTTP protocol. That single client covers OpenAI
    direct, OpenRouter (which fronts Claude/Gemini/Llama/etc. with one
    API key), Ollama, vLLM, LM Studio and any other compatible server.

Adding a new provider in the future is trivial:

    # jarvis/llm/my_provider.py
    class MyProviderClient(LLMClient):
        ...

    # jarvis/llm/__init__.py
    def _build_my_provider(cfg):
        from .my_provider import MyProviderClient
        from ..config import MyProviderConfig    # add the sub-config
        sub: MyProviderConfig = cfg.llm.my_provider
        return MyProviderClient(...)

    _REGISTRY["my_provider"] = _build_my_provider

Usage from any caller:

    from jarvis.config import Config
    from jarvis.configfile import load_config_file, apply_config_data
    from jarvis.llm import make_client

    cfg = Config()
    apply_config_data(cfg, load_config_file()[0])
    client = make_client(cfg)
    response = client.complete("Summarize: ...", system="Be concise.")
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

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
from .presets import BUILTIN_PRESETS, LLMPreset, list_presets, resolve_preset

if TYPE_CHECKING:
    from ..config import Config


def _build_openai_compat(cfg: Config) -> LLMClient:
    """Factory for the `openai_compat` provider."""
    from .openai_compat import OpenAICompatibleClient

    sub = cfg.llm.openai_compat
    return OpenAICompatibleClient(
        model=sub.model,
        base_url=sub.base_url,
        api_key_env=sub.api_key_env,
        extra_headers=sub.extra_headers,
        audit_log_path=sub.audit_log,
        timeout_s=sub.timeout_s,
    )


_REGISTRY: dict[str, Callable[[Config], LLMClient]] = {
    "openai_compat": _build_openai_compat,
}


def make_client(cfg: Config) -> LLMClient:
    """Resolve `cfg.llm.provider` against the registry and build a client.

    Raises `LLMConfigError` if the provider is unknown.
    """
    builder = _REGISTRY.get(cfg.llm.provider)
    if builder is None:
        known = ", ".join(sorted(_REGISTRY)) or "(none)"
        raise LLMConfigError(
            f"Unknown LLM provider {cfg.llm.provider!r}. Known providers: {known}."
        )
    return builder(cfg)


__all__ = [
    "BUILTIN_PRESETS",
    "LLMAuthError",
    "LLMClient",
    "LLMConfigError",
    "LLMError",
    "LLMPreset",
    "LLMRateLimitError",
    "LLMTransientError",
    "LLMTransportError",
    "Response",
    "list_presets",
    "make_client",
    "resolve_preset",
]
