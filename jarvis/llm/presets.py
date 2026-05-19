"""Named bundles of overrides for `[llm.openai_compat]` — provider/model combos.

A preset is a tiny dataclass that pins `base_url`, `api_key_env`, `model`
(and optionally `extra_headers`) so you can switch backends with a single
flag instead of editing the TOML:

    ./jarvis_dual --llm-preset gemini-flash --llm-smoke

Built-in presets live in `BUILTIN_PRESETS`. Users can define their own
under `[llm.presets.<name>]` in `~/.config/jarvis/config.toml`, and those
override (or extend) the built-in registry — useful for pinning your own
OpenRouter `HTTP-Referer`, a niche model name, or a self-hosted endpoint.

Listing:    ./jarvis_dual --list-llm-presets
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class LLMPreset:
    """Override bundle for the `openai_compat` provider."""

    name: str
    description: str
    base_url: str
    api_key_env: str
    model: str
    extra_headers: dict[str, str] = field(default_factory=dict)


# ----------------------------------------------------------------------------
# Built-in presets. Grouped by provider for readability.
# Model identifiers tracked as of 2026-05-19. Easy to override per-user in
# ~/.config/jarvis/config.toml under [llm.presets.<name>].
# ----------------------------------------------------------------------------
_OPENROUTER = "https://openrouter.ai/api/v1"
_OPENAI = "https://api.openai.com/v1"
_GOOGLE_AISTUDIO = "https://generativelanguage.googleapis.com/v1beta/openai/"
_OLLAMA = "http://localhost:11434/v1"
_LMSTUDIO = "http://localhost:1234/v1"
_VLLM = "http://localhost:8000/v1"


BUILTIN_PRESETS: dict[str, LLMPreset] = {
    # --- OpenRouter (one key for everything; +~5% markup) ----------------
    "openrouter-claude": LLMPreset(
        name="openrouter-claude",
        description="Claude Sonnet 4.5 via OpenRouter (default-quality, balanced cost)",
        base_url=_OPENROUTER,
        api_key_env="OPENROUTER_API_KEY",
        model="anthropic/claude-sonnet-4.5",
    ),
    "openrouter-claude-haiku": LLMPreset(
        name="openrouter-claude-haiku",
        description="Claude Haiku 3.5 via OpenRouter (cheap, fast, decent quality)",
        base_url=_OPENROUTER,
        api_key_env="OPENROUTER_API_KEY",
        model="anthropic/claude-3.5-haiku",
    ),
    "openrouter-gpt": LLMPreset(
        name="openrouter-gpt",
        description="OpenAI GPT-4o via OpenRouter",
        base_url=_OPENROUTER,
        api_key_env="OPENROUTER_API_KEY",
        model="openai/gpt-4o",
    ),
    "openrouter-gpt-mini": LLMPreset(
        name="openrouter-gpt-mini",
        description="OpenAI GPT-4o-mini via OpenRouter (cheap)",
        base_url=_OPENROUTER,
        api_key_env="OPENROUTER_API_KEY",
        model="openai/gpt-4o-mini",
    ),
    "openrouter-gemini": LLMPreset(
        name="openrouter-gemini",
        description="Google Gemini 2.5 Pro via OpenRouter",
        base_url=_OPENROUTER,
        api_key_env="OPENROUTER_API_KEY",
        model="google/gemini-2.5-pro",
    ),
    "openrouter-gemini-flash": LLMPreset(
        name="openrouter-gemini-flash",
        description="Google Gemini 2.5 Flash via OpenRouter (very cheap, very fast)",
        base_url=_OPENROUTER,
        api_key_env="OPENROUTER_API_KEY",
        model="google/gemini-2.5-flash",
    ),
    "openrouter-llama": LLMPreset(
        name="openrouter-llama",
        description="Meta Llama 3.3 70B via OpenRouter (open-weight, hosted)",
        base_url=_OPENROUTER,
        api_key_env="OPENROUTER_API_KEY",
        model="meta-llama/llama-3.3-70b-instruct",
    ),
    "openrouter-deepseek": LLMPreset(
        name="openrouter-deepseek",
        description="DeepSeek Chat via OpenRouter (cheap, strong reasoning)",
        base_url=_OPENROUTER,
        api_key_env="OPENROUTER_API_KEY",
        model="deepseek/deepseek-chat",
    ),
    # --- OpenAI direct (no markup; only OpenAI models) -------------------
    "openai": LLMPreset(
        name="openai",
        description="OpenAI GPT-4o (direct, native pricing)",
        base_url=_OPENAI,
        api_key_env="OPENAI_API_KEY",
        model="gpt-4o",
    ),
    "openai-mini": LLMPreset(
        name="openai-mini",
        description="OpenAI GPT-4o-mini (direct, cheap)",
        base_url=_OPENAI,
        api_key_env="OPENAI_API_KEY",
        model="gpt-4o-mini",
    ),
    # --- Google AI Studio direct (free tier on Flash) --------------------
    "gemini": LLMPreset(
        name="gemini",
        description="Gemini 2.5 Pro direct via Google AI Studio (no markup)",
        base_url=_GOOGLE_AISTUDIO,
        api_key_env="GEMINI_API_KEY",
        model="gemini-2.5-pro",
    ),
    "gemini-flash": LLMPreset(
        name="gemini-flash",
        description="Gemini 2.5 Flash direct via Google AI Studio (free tier: 60 req/min)",
        base_url=_GOOGLE_AISTUDIO,
        api_key_env="GEMINI_API_KEY",
        model="gemini-2.5-flash",
    ),
    # --- Local servers (no cost, offline) --------------------------------
    "ollama": LLMPreset(
        name="ollama",
        description="Ollama local — Llama 3.1 8B (run `ollama serve` first)",
        base_url=_OLLAMA,
        api_key_env="OLLAMA_API_KEY",  # any value works; not validated
        model="llama3.1:8b",
    ),
    "ollama-qwen": LLMPreset(
        name="ollama-qwen",
        description="Ollama local — Qwen 2.5 14B (run `ollama serve` first)",
        base_url=_OLLAMA,
        api_key_env="OLLAMA_API_KEY",
        model="qwen2.5:14b",
    ),
    "lmstudio": LLMPreset(
        name="lmstudio",
        description="LM Studio local — whatever model you loaded in the GUI",
        base_url=_LMSTUDIO,
        api_key_env="LMSTUDIO_API_KEY",
        model="local-model",  # LM Studio accepts any name; uses the loaded one
    ),
    "vllm": LLMPreset(
        name="vllm",
        description="vLLM local — Llama 3.1 8B Instruct",
        base_url=_VLLM,
        api_key_env="VLLM_API_KEY",
        model="meta-llama/Llama-3.1-8B-Instruct",
    ),
}


def resolve_preset(
    name: str,
    custom: dict[str, LLMPreset] | None = None,
) -> LLMPreset:
    """Look up `name` first in `custom`, then in `BUILTIN_PRESETS`.

    Raises `KeyError` with a helpful message listing what IS available.
    """
    if custom and name in custom:
        return custom[name]
    if name in BUILTIN_PRESETS:
        return BUILTIN_PRESETS[name]
    known_custom = sorted(custom or {})
    known_builtin = sorted(BUILTIN_PRESETS)
    msg = (
        f"Unknown LLM preset {name!r}. Known presets:\n"
        f"  built-in: {', '.join(known_builtin)}"
    )
    if known_custom:
        msg += f"\n  custom:   {', '.join(known_custom)}"
    raise KeyError(msg)


def list_presets(
    custom: dict[str, LLMPreset] | None = None,
) -> list[tuple[str, LLMPreset, str]]:
    """Return all presets as `[(name, preset, source), ...]` sorted by name.

    `source` is "custom" if the preset comes from user config, else "built-in".
    Custom presets shadow built-ins with the same name (and report "custom").
    """
    custom = custom or {}
    out: dict[str, tuple[LLMPreset, str]] = {}
    for n, p in BUILTIN_PRESETS.items():
        out[n] = (p, "built-in")
    for n, p in custom.items():
        out[n] = (p, "custom")
    return [(n, p, src) for n, (p, src) in sorted(out.items())]
