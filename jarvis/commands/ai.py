"""AI command handlers: summarize, architecture, run-skill, smoke."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import argparse

    from ..config import Config


def apply_llm_preset(cfg: Config, preset_name: str) -> None:
    """Override `cfg.llm.openai_compat` with the named preset."""
    from ..llm import resolve_preset

    preset = resolve_preset(preset_name, cfg.llm.custom_presets)
    cfg.llm.openai_compat.base_url = preset.base_url
    cfg.llm.openai_compat.api_key_env = preset.api_key_env
    cfg.llm.openai_compat.model = preset.model
    if preset.extra_headers:
        cfg.llm.openai_compat.extra_headers = dict(preset.extra_headers)
    for f in ("base_url", "api_key_env", "model", "extra_headers"):
        cfg.user_overrides.add(f"llm.openai_compat.{f}")


def handle_architecture(cfg: Config, args: argparse.Namespace) -> None:
    from ..llm import (
        LLMAuthError,
        LLMConfigError,
        LLMError,
        LLMRateLimitError,
        LLMTransportError,
    )
    from ..pipelines.architecture import (
        summarize_architecture_session,
    )
    from ..pipelines.summarize import SummarizeError
    from ..storage import resolve_session_dir

    def _has_architecture(session_id: str) -> bool:
        try:
            sdir = resolve_session_dir(cfg.paths.sessions_dir, session_id)
        except Exception:
            return False
        return (sdir / f"{session_id}.architecture.json").exists()

    def _run_architecture(session_id: str) -> str:
        try:
            result = summarize_architecture_session(cfg, session_id)
            return "skipped" if result.skipped else "ok"
        except FileNotFoundError as e:
            print(f"❌ {session_id}: {e}")
        except SummarizeError as e:
            print(f"❌ {session_id}: Architecture: {e}")
        except LLMAuthError as e:
            print(f"❌ Auth: {e}")
            raise
        except LLMConfigError as e:
            print(f"❌ Config: {e}")
            raise
        except LLMRateLimitError as e:
            print(f"⚠️  {session_id}: Rate limited: {e}")
        except LLMTransportError as e:
            print(f"⚠️  {session_id}: Transport: {e}")
        except LLMError as e:
            print(f"❌ {session_id}: LLM error: {e}")
        return "failed"

    if args.architecture:
        try:
            status = _run_architecture(args.architecture)
        except (LLMAuthError, LLMConfigError):
            sys.exit(2)
        sys.exit(0 if status in {"ok", "skipped"} else 3)

    from ..storage import list_sessions

    entries = list_sessions(
        cfg.paths.sessions_dir,
        people_path=cfg.paths.resolve_people_file(),
    )
    if not entries:
        print(f"⚠️  No sessions found under {cfg.paths.sessions_dir}")
        sys.exit(0)

    ok_count = 0
    skipped_count = 0
    exists_count = 0
    fail_count = 0
    try:
        for entry in entries:
            if not args.force and _has_architecture(entry.session_id):
                exists_count += 1
                print(
                    f"   ⏭️  {entry.session_id}: architecture already exists (use --force to regenerate)"
                )
                continue
            status = _run_architecture(entry.session_id)
            if status == "ok":
                ok_count += 1
            elif status == "skipped":
                skipped_count += 1
            else:
                fail_count += 1
    except (LLMAuthError, LLMConfigError):
        sys.exit(2)

    print(
        f"✓ Architecture backfill complete: {ok_count} succeeded, "
        f"{exists_count} already present, {skipped_count} skipped (no arch content), "
        f"{fail_count} failed."
    )
    sys.exit(0 if fail_count == 0 else 3)


def handle_summarize(cfg: Config, args: argparse.Namespace) -> None:
    session_id = args.summarize or args.re_summarize
    force = bool(args.re_summarize)

    from ..llm import (
        LLMAuthError,
        LLMConfigError,
        LLMError,
        LLMRateLimitError,
        LLMTransportError,
    )
    from ..pipelines.summarize import SummarizeError, summarize_session

    try:
        summarize_session(cfg, session_id, force=force)
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)
    except SummarizeError as e:
        print(f"❌ Summarize: {e}")
        sys.exit(3)
    except LLMAuthError as e:
        print(f"❌ Auth: {e}")
        sys.exit(2)
    except LLMConfigError as e:
        print(f"❌ Config: {e}")
        sys.exit(2)
    except LLMRateLimitError as e:
        print(f"⚠️  Rate limited: {e}")
        sys.exit(3)
    except LLMTransportError as e:
        print(f"⚠️  Transport: {e}")
        sys.exit(3)
    except LLMError as e:
        print(f"❌ LLM error: {e}")
        sys.exit(3)
    sys.exit(0)


def handle_llm_smoke(cfg: Config, args: argparse.Namespace) -> None:
    from ..llm import (
        LLMAuthError,
        LLMConfigError,
        LLMError,
        LLMRateLimitError,
        LLMTransportError,
        make_client,
    )

    try:
        client = make_client(cfg)
    except LLMAuthError as e:
        print(f"❌ Auth: {e}")
        sys.exit(2)
    except LLMConfigError as e:
        print(f"❌ Config: {e}")
        sys.exit(2)

    sub_cfg = getattr(cfg.llm, cfg.llm.provider, None)
    display_model = getattr(sub_cfg, "model", "?") if sub_cfg else "?"
    display_url = getattr(sub_cfg, "base_url", None) if sub_cfg else None
    display_audit = getattr(sub_cfg, "audit_log", "") if sub_cfg else ""

    prompt = args.llm_smoke
    print("🧠 LLM smoke test")
    print(f"   provider: {cfg.llm.provider}")
    print(f"   model:    {display_model}")
    if display_url:
        print(f"   url:      {display_url}")
    print(f"   audit:    {display_audit or '(disabled)'}")
    print(f"   prompt:   {prompt!r}")
    print()
    try:
        response = client.complete(
            prompt,
            system="You are concise. Reply with at most one short sentence.",
            max_tokens=128,
        )
    except LLMRateLimitError as e:
        print(f"⚠️  Rate limited: {e}")
        sys.exit(3)
    except LLMTransportError as e:
        print(f"⚠️  Transport: {e}")
        sys.exit(3)
    except LLMError as e:
        print(f"❌ LLM error: {e}")
        sys.exit(3)

    print(f"📝 Response:\n   {response.text.strip()}")
    print()
    print("📊 Stats:")
    print(f"   tokens:    {response.input_tokens} in  /  {response.output_tokens} out")
    if response.cache_read_tokens or response.cache_creation_tokens:
        print(
            f"   cache:     {response.cache_read_tokens} read / "
            f"{response.cache_creation_tokens} write"
        )
    print(f"   latency:   {response.latency_ms:.0f} ms")
    if response.cost_usd is not None:
        print(f"   cost:      ${response.cost_usd:.6f} USD")
    print(f"   stop:      {response.stop_reason or '(unknown)'}")
    print(f"   actual model: {response.model}")
    sys.exit(0)


def handle_run_skill(
    cfg: Config,
    skill_name: str,
    session_id: str,
    client: Any = None,
) -> None:
    """Execute an arbitrary Markdown skill against a session transcript.

    Generic prompt runner: renders the skill, calls the LLM once, and
    writes the raw response to `<session_id>.<skill>.md`. It performs NO
    schema validation and writes NO side artifacts — the structured
    pipelines (`--summarize`, `--architecture`) remain the canonical path
    for the built-in skills. Use this for community skills that only need
    the transcript in context.

    ponytail: the `separator` is a best-effort fill for skills that
    reference it. Built-ins that need the real `---JSON---` separator are
    better served by their dedicated flags; swap in
    `model_settings.separator` here if a skill ever needs a custom one.
    """
    from ..llm import make_client
    from ..skills import load_skill
    from ..storage import resolve_session_dir

    try:
        skill = load_skill(skill_name)
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)

    try:
        session_dir = resolve_session_dir(
            cfg.paths.sessions_dir, session_id, must_exist=True
        )
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)

    transcript_path = session_dir / f"{session_id}.md"
    if not transcript_path.exists():
        print(f"❌ Transcript not found at {transcript_path}")
        sys.exit(1)

    transcript_md = transcript_path.read_text(encoding="utf-8")
    metadata_path = session_dir / f"{session_id}.json"
    language = cfg.summarize.language
    if language.strip().lower() == "auto":
        from ..pipelines.summarize import _detect_language

        language = _detect_language(metadata_path) or "the transcript language"

    print(f"🎯 Running skill '{skill.name}' v{skill.version} on {session_id}...")
    llm = client or make_client(cfg)

    separator = skill.model_settings.get("separator", "---OUTPUT---")
    system_prompt = skill.render_system(
        language=language,
        separator=separator,
    )
    user_prompt = skill.render_user(
        transcript_md=transcript_md,
        language=language,
    ) or f"Meeting transcript follows:\n\n{transcript_md}"

    max_tokens = skill.model_settings.get("max_output_tokens", 4000)
    response = llm.complete(
        user_prompt,
        system=system_prompt,
        max_tokens=max_tokens,
    )

    out_file = session_dir / f"{session_id}.{skill.name}.md"
    out_file.write_text(response.text.strip() + "\n", encoding="utf-8")
    print(f"✓ Output written to: {out_file}")
    print("   (raw LLM response — no schema validation, no side artifacts)")
    print()
    print(response.text.strip())
    sys.exit(0)

