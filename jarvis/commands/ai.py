"""AI and RAG command handlers: summarize, architecture, ask, search, reindex, smoke."""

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


def handle_reindex(cfg: Config, args: argparse.Namespace) -> None:
    from ..rag import RagDisabledError, RagIndexError, index_stats, rebuild_index

    if not args.rebuild:
        from ..rag import add_session

        sessions_root = cfg.paths.sessions_dir
        if not sessions_root.exists():
            print(f"❌ No sessions directory at {sessions_root}")
            sys.exit(1)
        try:
            from ..rag.index import _discover_sessions

            discovered = _discover_sessions(sessions_root)
        except Exception as e:
            print(f"❌ Could not enumerate sessions: {e}")
            sys.exit(3)
        if not discovered:
            print(f"⚠️  No sessions found under {sessions_root}")
            sys.exit(0)
        total_added = 0
        total_skipped = 0
        bootstrapped = False
        for sess_id, sess_dir in discovered:
            try:
                stats = add_session(cfg, sess_dir, sess_id)
            except RagDisabledError as e:
                print(f"❌ {e}")
                sys.exit(2)
            except RagIndexError as e:
                print(f"❌ RAG: {e}")
                sys.exit(3)
            total_added += stats.get("added", 0)
            total_skipped += stats.get("skipped", 0)
            bootstrapped = bootstrapped or stats.get("bootstrapped", False)
        stats_info = index_stats(cfg)
        print(
            f"✓ Incremental reindex: {len(discovered)} session(s) scanned, "
            f"{total_added} chunk(s) added, {total_skipped} skipped (already present)."
        )
        print(
            f"   • index: {stats_info.get('index_path')} ({stats_info.get('size_mb', '?')} MB)"
        )
        sys.exit(0)

    sessions_root = cfg.paths.sessions_dir
    if not sessions_root.exists():
        print(f"❌ No sessions directory at {sessions_root}")
        sys.exit(1)
    print("🔨 Rebuilding RAG index from scratch (this will re-embed every session)...")
    try:
        result = rebuild_index(cfg, sessions_root)
    except RagDisabledError as e:
        print(f"❌ {e}")
        sys.exit(2)
    except RagIndexError as e:
        print(f"❌ RAG: {e}")
        sys.exit(3)
    print(
        f"✓ Rebuild complete: {result['sessions']} session(s) indexed, "
        f"{result['chunks']} chunk(s) embedded."
    )
    print(f"   • index: {result['index_path']}")
    if result["deleted"]:
        print(f"   • removed {len(result['deleted'])} stale file(s).")
    sys.exit(0)


def handle_search(cfg: Config, args: argparse.Namespace) -> None:
    from ..pipelines.ask import _build_metadata_filters
    from ..rag import RagDisabledError, RagIndexError, search
    from ..rag._quiet import init_quiet_loggers

    init_quiet_loggers()
    filters = _build_metadata_filters(
        since=args.since,
        until=args.until,
        session_id=args.ask_session,
        chunk_type=args.chunk_type,
        person=args.person,
        extra=None,
    )
    try:
        results = search(cfg, args.search, top_k=args.k, metadata_filters=filters)
    except RagDisabledError as e:
        print(f"❌ {e}")
        sys.exit(2)
    except RagIndexError as e:
        print(f"❌ RAG: {e}")
        sys.exit(3)
    if not results:
        print(
            f"(no results for {args.search!r}. Run `./jarvis-cli --reindex` first if the index is empty.)"
        )
        sys.exit(0)
    print(f"🔎 Top {len(results)} match(es) for: {args.search!r}\n")
    for i, r in enumerate(results, start=1):
        md = r.metadata
        header_bits = [f"#{i}", f"score={r.score:.3f}"]
        if md.get("type"):
            header_bits.append(f"type={md['type']}")
        if md.get("session_id"):
            header_bits.append(md["session_id"])
        if md.get("date"):
            header_bits.append(md["date"])
        if md.get("speaker"):
            header_bits.append(f"speaker={md['speaker']}")
        print("  [" + " | ".join(header_bits) + "]")
        for line in r.text.splitlines():
            print(f"    {line}")
        print()
    sys.exit(0)


def handle_ask(cfg: Config, args: argparse.Namespace) -> None:
    from ..pipelines.ask import AskError, ask
    from ..rag._quiet import init_quiet_loggers

    init_quiet_loggers()
    plan_override: bool | None = False if args.no_plan else None
    try:
        result = ask(
            cfg,
            args.ask,
            top_k=args.k,
            since=args.since,
            until=args.until,
            session_id=args.ask_session,
            chunk_type=args.chunk_type,
            person=args.person,
            auto_plan=plan_override,
            wide=args.wide or None,
        )
    except AskError as e:
        print(f"❌ {e}")
        sys.exit(3)

    if args.show_plan and result.metrics.used_planner:
        print("🧭 Planner:")
        if result.metrics.planner_reasoning:
            print(f"   reasoning: {result.metrics.planner_reasoning}")
        if result.metrics.fallback_triggered:
            print("   note: filtered search returned 0 chunks, retried unfiltered")
        print()

    if result.metrics.wide_mode:
        verb = (
            "forced via --wide"
            if result.metrics.wide_mode == "forced"
            else "auto-fallback (no chunks matched)"
        )
        trunc = " (truncated)" if result.metrics.wide_truncated else ""
        print(
            f"📜 Wide mode {verb}: loaded {result.metrics.wide_sessions_loaded}/"
            f"{result.metrics.wide_sessions_considered} session(s), "
            f"{result.metrics.wide_total_chars:,} chars{trunc}."
        )
        print()
    print(result.answer)
    if result.sources:
        print()
        print(f"📚 Sources ({len(result.sources)}):")
        for sid in result.sources:
            print(f"   • {sid}")
    m = result.metrics
    print()
    plan_bit = f"  planner={m.planner_ms:.0f} ms" if m.used_planner else ""
    fallback_bit = "  (fallback)" if m.fallback_triggered else ""
    print(
        f"⏱️ {plan_bit}  retrieval={m.retrieval_ms:.0f} ms  "
        f"llm={m.llm_ms:.0f} ms  total={m.total_ms:.0f} ms  "
        f"chunks={m.retrieved_chunks}{fallback_bit}  "
        f"tokens=({m.llm_input_tokens} in / {m.llm_output_tokens} out)"
        + (f"  cost=${m.llm_cost_usd:.4f}" if m.llm_cost_usd else "")
    )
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

