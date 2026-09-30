"""Cross-session Q&A pipeline (§5.19).

Glues three pieces together:

    user question
        │
        ▼
   jarvis.rag.search()    ← LEANN retrieval, top-K chunks
        │
        ▼
   format_chunks_for_prompt()  ← context block with source headers
        │
        ▼
   jarvis.llm.make_client().complete(prompt)  ← single-shot LLM call
        │
        ▼
   AskResult(answer, sources, metrics)

Why not :class:`leann.LeannChat`? Because we already maintain a
provider-agnostic LLM client in :mod:`jarvis.llm` with audit logging,
presets, and a uniform error hierarchy. Reusing it keeps configuration
in one place and means every Jarvis component sees the same audit
JSONL (useful when debugging cost spikes).

This module is also designed to be the building block for §5.21 once
Goose lands: the ``answer`` function can become one tool among many,
or stay as a one-shot escape hatch independent of the agent loop.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Any

from jarvis.config import Config
from jarvis.llm import (
    LLMAuthError,
    LLMConfigError,
    LLMError,
    LLMRateLimitError,
    LLMTransportError,
    make_client,
)
from jarvis.pipelines.query_planner import QueryPlan, plan_query
from jarvis.rag import (
    RagDisabledError,
    RagIndexError,
    format_chunks_for_prompt,
    search,
)
from jarvis.rag.search import RetrievedChunk
from jarvis.rag.transcripts import (
    WideLoadResult,
    format_transcripts_for_prompt,
    load_full_transcripts,
)
from jarvis.skills import load_skill

logger = logging.getLogger(__name__)


# Default system prompt. Kept in English to maximize cross-language
# behavior of the model — instructions in English on multilingual
# content reliably produce well-structured output across providers.
# The prompt explicitly tells the model to answer in the same language
# as the question, which is what users actually want.
#
# Three lessons baked in here from real usage:
#
#  - Vague answers ("X approved something about Y") happen when the
#    model paraphrases instead of quoting. Rule #3 forbids vague nouns
#    and demands literal quotes when a phrase already exists in context.
#  - The model has no clock and no calendar. Without the date being
#    injected, "what did we decide TODAY" devolves into the nearest
#    semantic match regardless of timestamp. Rule #4 plus the
#    {today_date} interpolation fix it.
#  - The model is happy to invent a plausible-sounding answer when
#    retrieval comes back empty or off-topic. Rule #6 forces it to
#    say "no encontré" / "I don't see" instead.
_DEFAULT_SYSTEM_PROMPT = """\
You are Jarvis, a meticulous assistant that answers questions about \
the user's past meetings using ONLY the provided context blocks.

Today is {today_date}. When the user uses relative dates ("today", \
"yesterday", "esta semana", "el lunes pasado"), resolve them against \
that date. Yesterday was {yesterday_date}; one week ago was \
{week_ago_date}.

Hard rules:
1. Ground every claim in the provided context. NEVER invent a fact, \
a name, a number, a date, or an outcome that isn't explicitly in \
one of the context blocks.
2. Cite sources inline using the bracket headers from each context \
block (chunks look like "[#2 | session_20260519_103000 | 2026-05-19]"; \
full transcripts look like "[SESSION session_20260519_103000 | 2026-05-19]"). \
Put the citation immediately after the sentence it supports. When a \
context block is a full transcript, quote the relevant `[hh:mm:ss]` \
timestamp from inside the transcript to be precise.
3. Be SPECIFIC. Forbidden words: "algo", "algún", "something", \
"someone", "alguien", "X", "ciertas cosas". If you would write one \
of those, instead either (a) quote literally from the context using \
quotation marks, or (b) admit you don't have the detail. Prefer \
literal quotes (`"…"`) over paraphrase when the exact phrase exists.
4. Respect the dates and sessions named in the question. If the user \
asks about "today" or names a specific session, ignore context blocks \
from other dates/sessions even if they look semantically close.
5. Be concise but complete. Use 3-8 short bullets for list-style \
questions ("what was decided / what are the action items"). Use a \
short paragraph for synthesis questions. Always reply in the SAME \
language as the user's question.
6. If the provided context does NOT actually answer the question — \
or only contains weak / tangential matches — say so plainly. Suggest \
a fix the user can run (e.g. `./jarvis-cli --summarize <id>` if \
chunks of type "decision" / "action_item" are missing).
7. When citing people, use the `speaker=` field from the chunk \
header verbatim; never paraphrase speaker names.
"""


def _format_system_prompt(template: str) -> str:
    """Inject ``{today_date}``, ``{yesterday_date}``, ``{week_ago_date}``.

    The model has no internal clock. Injecting an absolute date lets it
    interpret relative date phrases ("today", "esta semana", "el lunes
    pasado") even though we route the question through a stateless API.
    """
    today = date.today()
    return template.format(
        today_date=today.isoformat(),
        yesterday_date=(today - timedelta(days=1)).isoformat(),
        week_ago_date=(today - timedelta(days=7)).isoformat(),
    )


@dataclass
class AskMetrics:
    """Wall-clock + token accounting for one ``--ask`` call.

    All times in milliseconds. ``llm_*`` mirrors what the underlying
    :class:`jarvis.llm.client.Response` returned so we don't have to
    plumb the raw Response object through the CLI layer. Planner
    timings are reported separately so the user can see whether the
    pre-flight LLM call is paying for itself.
    """

    planner_ms: float = 0.0
    retrieval_ms: float = 0.0
    llm_ms: float = 0.0
    total_ms: float = 0.0
    retrieved_chunks: int = 0
    llm_input_tokens: int = 0
    llm_output_tokens: int = 0
    llm_model: str = ""
    llm_cost_usd: float | None = None
    used_planner: bool = False
    planner_reasoning: str = ""
    fallback_triggered: bool = False
    # Wide-mode telemetry. ``wide_mode`` is the human-readable reason
    # we went wide: ``""`` (chunked retrieval only), ``"forced"`` (user
    # passed --wide), ``"fallback"`` (no chunks matched, even
    # unfiltered, so we loaded full transcripts as a last resort).
    wide_mode: str = ""
    wide_sessions_loaded: int = 0
    wide_sessions_considered: int = 0
    wide_total_chars: int = 0
    wide_truncated: bool = False


@dataclass
class AskResult:
    """Everything the CLI needs to render one answer to the user.

    ``sources`` is a deduplicated list of session IDs that contributed
    to the context. Useful for users who want to ``./jarvis-cli
    --re-finalize <id>`` one of them after seeing they were referenced.
    """

    answer: str
    sources: list[str] = field(default_factory=list)
    chunks: list[RetrievedChunk] = field(default_factory=list)
    metrics: AskMetrics = field(default_factory=AskMetrics)


class AskError(Exception):
    """Raised for fatal errors that bubble up to the CLI exit code path.

    We use a single error class with a human-friendly message rather
    than re-exporting the LLM / RAG hierarchies, because the ``--ask``
    handler is end-user-facing: the only thing it can do is print the
    message and exit non-zero.
    """


def ask(
    cfg: Config,
    question: str,
    *,
    top_k: int | None = None,
    since: str | None = None,
    until: str | None = None,
    session_id: str | None = None,
    chunk_type: str | None = None,
    person: str | None = None,
    metadata_filters: dict[str, dict[str, Any]] | None = None,
    auto_plan: bool | None = None,
    wide: bool | None = None,
) -> AskResult:
    """Answer a single question grounded on the RAG index.

    Two-step retrieval pipeline:

    1. **Optional LLM planner** (when ``auto_plan`` is True, the
       default from :class:`jarvis.config.RagConfig`): one cheap LLM
       call rewrites the question and proposes filters
       (``type`` / ``since`` / ``until`` / ``session_id``). This is
       what makes natural questions like "qué decidimos hoy?" work
       without the user having to remember CLI flags.
    2. **Filter merge with explicit-wins precedence**: any of the
       ``since`` / ``until`` / ``session_id`` / ``chunk_type``
       parameters that the caller passes overrides the planner's
       suggestion for that specific field. This way power users
       always retain a deterministic escape hatch.

    If retrieval comes back empty AND we applied planner-suggested
    filters AND ``cfg.rag.plan_fallback_unfiltered`` is True, we retry
    once without filters so the user gets *some* context instead of
    "no matches". The retry is recorded in ``metrics.fallback_triggered``.

    Args:
        cfg: Active Jarvis config (provides both LLM + RAG settings).
        question: The user's natural-language query.
        top_k: How many chunks to retrieve. Defaults to
            ``cfg.rag.top_k`` (typically 12).
        since: ISO date (YYYY-MM-DD). Only chunks with ``metadata.date
            >= since`` are considered. Useful for "what did we decide
            this week?" style queries; pass ``date.today().isoformat()``
            for "today".
        until: ISO date (YYYY-MM-DD). Only chunks with ``metadata.date
            <= until`` are considered. Combine with ``since`` for a
            date range.
        session_id: Restrict to a single session. The most aggressive
            filter — use when the user wants to drill into one meeting.
        chunk_type: Restrict to one chunk type
            (``summary`` / ``decision`` / ``action_item`` /
            ``transcript``). Massively improves precision for queries
            like "what are the action items?".
        person: Restrict to chunks where the given person appears as
            speaker (transcripts), assignee (action items), or owner
            (decisions). Matched case-insensitively, with a substring
            fallback against the chunk body so summary chunks that
            mention the person by name still match. Name should be
            the canonical form (e.g. ``"Alice Smith"``); the planner
            normalizes short names by consulting the known-people
            list from the index.
        auto_plan: Override ``cfg.rag.auto_plan`` for this single call.
            Pass ``False`` to skip the planner and search with the
            exact ``question`` + explicit filters only (this is what
            ``--no-plan`` on the CLI does).
        wide: If True (``--wide`` on the CLI), skip chunked retrieval
            entirely and feed the LLM the FULL transcript(s) of the
            session(s) selected by the active filters. Use for generic
            questions like "resumime todo lo de hoy" where chunked
            retrieval would surface shallow snippets. Independently
            of this, when chunked retrieval returns zero chunks (and
            ``cfg.rag.wide_fallback`` is True) the same loader fires
            automatically as a last-resort fallback so the user gets
            *some* answer instead of "no encontré nada".

    Returns:
        :class:`AskResult` with the answer text + provenance + metrics.
        The ``metrics`` payload reports whether the planner ran, what
        it decided, and whether the unfiltered fallback was triggered.

    Raises:
        AskError: when the RAG index is empty, the LLM call fails, or
            any other unrecoverable issue. Caller (CLI) prints the
            message and exits non-zero. The planner itself NEVER raises
            — its failures degrade gracefully to "no plan, use original
            query".
    """
    if not question.strip():
        raise AskError("Empty question; please pass some text after --ask.")

    use_planner = cfg.rag.auto_plan if auto_plan is None else auto_plan
    explicit_filters: dict[str, str | None] = {
        "type": chunk_type,
        "since": since,
        "until": until,
        "session_id": session_id,
        "person": person,
    }

    plan: QueryPlan | None = None
    if use_planner:
        # We always run the planner when enabled so the rewritten_query
        # can help even if filters are pinned; gate on
        # ``all(v is not None for v in explicit_filters.values())`` if
        # cost becomes an issue.
        plan = plan_query(cfg, question)
        if plan.used_planner:
            for key, planned in plan.filters.items():
                if explicit_filters.get(key) is None and planned is not None:
                    explicit_filters[key] = planned

    effective_query = (
        plan.query if (plan and plan.used_planner and plan.query.strip()) else question
    )

    merged_filters = _build_metadata_filters(
        since=explicit_filters["since"],
        until=explicit_filters["until"],
        session_id=explicit_filters["session_id"],
        chunk_type=explicit_filters["type"],
        person=explicit_filters["person"],
        extra=metadata_filters,
    )

    planner_ms = plan.latency_ms if plan else 0.0
    planner_reasoning = plan.reasoning if (plan and plan.used_planner) else ""
    used_planner = bool(plan and plan.used_planner)
    wide_mode = ""
    wide_result: WideLoadResult | None = None
    chunks: list[RetrievedChunk] = []
    fallback_triggered = False

    t0 = time.monotonic()

    # --- Wide forced path (user passed --wide / wide=True) ----------
    # Skip chunked retrieval entirely: load full transcripts respecting
    # the same explicit/planner filters that would otherwise narrow the
    # chunked search. This is the right tool for "resumime lo de hoy"
    # style questions where snippet-grade context doesn't help.
    if wide:
        wide_result = _load_wide(cfg, explicit_filters)
        wide_mode = "forced"
    else:
        # --- Normal chunked retrieval -------------------------------
        try:
            chunks = search(
                cfg, effective_query, top_k=top_k, metadata_filters=merged_filters
            )
        except RagDisabledError as e:
            raise AskError(str(e)) from e
        except RagIndexError as e:
            raise AskError(
                f"RAG retrieval failed: {e}\n"
                f"Recover with `./jarvis-cli --reindex --rebuild` or check the index."
            ) from e

        # --- Unfiltered fallback (semantic, no filters) -------------
        if not chunks and merged_filters and cfg.rag.plan_fallback_unfiltered:
            logger.info(
                "Filtered search returned 0 chunks (filters=%s); retrying unfiltered",
                merged_filters,
            )
            try:
                chunks = search(
                    cfg, effective_query, top_k=top_k, metadata_filters=None
                )
            except RagIndexError as e:
                raise AskError(
                    f"RAG retrieval failed during unfiltered fallback: {e}"
                ) from e
            fallback_triggered = True

        # --- Wide fallback (full transcripts, last resort) ----------
        # When even the unfiltered semantic search couldn't find any
        # chunk, the index might be small / the question might be
        # phrased unusually / the embedding model might have missed
        # the relevant turn. Rather than refuse to answer, load
        # whatever sessions match the filters (or just the most
        # recent if none) so the LLM can reason against actual data.
        if not chunks and cfg.rag.wide_fallback:
            wide_result = _load_wide(cfg, explicit_filters)
            if wide_result.transcripts:
                wide_mode = "fallback"
                logger.info(
                    "Chunked retrieval returned nothing; wide fallback loaded %d "
                    "session(s), %d chars total",
                    len(wide_result.transcripts),
                    wide_result.total_chars,
                )

    t_retrieval = (time.monotonic() - t0) * 1000.0

    # --- Nothing matched anywhere → friendly empty response ----------
    if not chunks and not (wide_result and wide_result.transcripts):
        result = _empty_index_response(
            t_retrieval,
            filters=merged_filters,
            wide_considered=wide_result.considered if wide_result else 0,
        )
        result.metrics.planner_ms = planner_ms
        result.metrics.used_planner = used_planner
        result.metrics.planner_reasoning = planner_reasoning
        result.metrics.fallback_triggered = fallback_triggered
        return result

    # --- Build the prompt (either chunked context OR wide context) ---
    ask_skill = load_skill("ask", fallback_prompt=_DEFAULT_SYSTEM_PROMPT)
    if cfg.rag.ask_system_prompt:
        raw_prompt = cfg.rag.ask_system_prompt.strip()
        system_prompt = _format_system_prompt(raw_prompt)
    else:
        today = date.today()
        system_prompt = ask_skill.render_system(
            today_date=today.isoformat(),
            yesterday_date=(today - timedelta(days=1)).isoformat(),
            week_ago_date=(today - timedelta(days=7)).isoformat(),
        )
    if wide_result and wide_result.transcripts:
        context = format_transcripts_for_prompt(wide_result)
    else:
        context = format_chunks_for_prompt(chunks, format=cfg.rag.context_format)
    user_prompt = _build_user_prompt(question, context)

    try:
        client = make_client(cfg)
    except LLMConfigError as e:
        raise AskError(
            f"LLM configuration error: {e}\n"
            "Fix `[llm]` in ~/.config/jarvis/config.toml or use --llm-preset."
        ) from e
    except LLMAuthError as e:
        # Raised by ``OpenAICompatibleClient.__init__`` when the API
        # key env var is missing — surfaces before any HTTP call.
        raise AskError(
            f"LLM auth error: {e}\n"
            "Set the API key env var (see message above) and retry, "
            "or pick a different preset with --llm-preset."
        ) from e

    t1 = time.monotonic()
    try:
        response = client.complete(
            user_prompt,
            system=system_prompt,
            max_tokens=cfg.llm.max_output_tokens or 2048,
        )
    except LLMAuthError as e:
        raise AskError(
            f"LLM auth error: {e}\n"
            "Check that the API key env var is exported. "
            "Run `./jarvis-cli --llm-smoke` to test isolation."
        ) from e
    except LLMRateLimitError as e:
        raise AskError(
            f"LLM rate limit hit: {e}\n"
            "Try again in a moment, or switch provider with --llm-preset."
        ) from e
    except LLMTransportError as e:
        raise AskError(
            f"LLM transport error: {e}\n"
            "Network unreachable, or the provider URL is wrong."
        ) from e
    except LLMError as e:
        raise AskError(f"LLM error: {e}") from e
    t_llm = (time.monotonic() - t1) * 1000.0

    sources = _dedup_sources(chunks)
    # When we went wide, the "sources" list comes from the loaded
    # transcripts rather than from chunks (which are empty in that path).
    if wide_result and wide_result.transcripts:
        sources = [ft.session_id for ft in wide_result.transcripts]

    metrics = AskMetrics(
        planner_ms=round(planner_ms, 1),
        retrieval_ms=round(t_retrieval, 1),
        llm_ms=round(t_llm, 1),
        total_ms=round((time.monotonic() - t0) * 1000.0 + planner_ms, 1),
        retrieved_chunks=len(chunks),
        llm_input_tokens=response.input_tokens,
        llm_output_tokens=response.output_tokens,
        llm_model=response.model,
        llm_cost_usd=response.cost_usd,
        used_planner=used_planner,
        planner_reasoning=planner_reasoning,
        fallback_triggered=fallback_triggered,
        wide_mode=wide_mode,
        wide_sessions_loaded=(
            len(wide_result.transcripts) if wide_result else 0
        ),
        wide_sessions_considered=(
            wide_result.considered if wide_result else 0
        ),
        wide_total_chars=wide_result.total_chars if wide_result else 0,
        wide_truncated=any(
            ft.truncated for ft in (wide_result.transcripts if wide_result else [])
        ),
    )
    return AskResult(
        answer=response.text.strip(),
        sources=sources,
        chunks=chunks,
        metrics=metrics,
    )


def _build_metadata_filters(
    *,
    since: str | None,
    until: str | None,
    session_id: str | None,
    chunk_type: str | None,
    person: str | None,
    extra: dict[str, dict[str, Any]] | None,
) -> dict[str, dict[str, Any]] | None:
    """Compose LEANN-style ``metadata_filters`` from the CLI-friendly args.

    LEANN expects ``{"field": {"op": value}}``. We translate:
      - ``since="2026-05-19"``        → ``{"date": {">=": "2026-05-19"}}``
      - ``until="2026-05-19"``        → ``{"date": {"<=": "2026-05-19"}}``
      - ``session_id="session_..."``  → ``{"session_id": {"==": "..."}}``
      - ``chunk_type="decision"``     → ``{"type": {"==": "decision"}}``
      - ``person="Alice"``            → ``{"_person": {"eq_ci": "Alice"}}``

    ``_person`` is a virtual field handled exclusively by Jarvis'
    client-side filter (:func:`jarvis.rag.search._matches_person`); it
    matches chunks where Alice is the speaker, the assignee, the
    owner, or appears in the chunk body. Using a virtual field means
    we don't have to materialize a single "person" column at index
    build time — the same `_person` filter works retroactively against
    older chunks that only have `speaker` or only have `assignee`.

    Date fields use lexicographic comparison, which is correct as long
    as we keep ISO-8601 (``YYYY-MM-DD``) format — which we do
    everywhere in ``chunker._date_from_session_id``.

    If multiple constraints target the same field (``since`` + ``until``
    both touch ``date``), we merge them into a single dict; LEANN
    applies all operators conjunctively. If ``extra`` collides with a
    generated filter, ``extra`` wins (the user knows best).

    Returns ``None`` when no filter would be produced, so the caller can
    use the cheaper unfiltered path inside LEANN.
    """
    out: dict[str, dict[str, Any]] = {}
    if since:
        out.setdefault("date", {})[">="] = since
    if until:
        out.setdefault("date", {})["<="] = until
    if session_id:
        out["session_id"] = {"==": session_id}
    if chunk_type:
        out["type"] = {"==": chunk_type}
    if person:
        out["_person"] = {"eq_ci": person}
    if extra:
        for k, v in extra.items():
            if k in out and isinstance(v, dict):
                out[k] = {**out[k], **v}
            else:
                out[k] = v
    return out or None


def _build_user_prompt(question: str, context: str) -> str:
    """Compose the user message: context block + the actual question.

    Putting context first and question last matches what most modern
    instruct-tuned models expect; the question is what they should
    pay most attention to during the final tokens of the prompt.
    """
    return (
        "Context blocks from the user's past meetings (most relevant first):\n\n"
        f"{context}\n\n"
        "---\n\n"
        "Question:\n"
        f"{question.strip()}\n"
    )


def _dedup_sources(chunks: list[RetrievedChunk]) -> list[str]:
    """Return unique session IDs in retrieval order (preserving relevance)."""
    seen: set[str] = set()
    out: list[str] = []
    for ch in chunks:
        sid = ch.metadata.get("session_id", "")
        if not sid or sid in seen:
            continue
        seen.add(sid)
        out.append(sid)
    return out


def _load_wide(
    cfg: Config, explicit_filters: dict[str, str | None]
) -> WideLoadResult:
    """Wrapper that propagates the active filters to the wide loader.

    Pulled into a helper because we call it from two places (the
    ``wide`` forced path and the empty-chunks fallback path) and want
    the filter translation to stay consistent. Notably:

    - ``session_id`` becomes ``[session_id]`` (the loader's preferred
      "exactly these" input).
    - ``person`` becomes a substring filter against the transcript
      text rather than a metadata filter (the loader is
      RAG-independent and can't rely on indexed metadata).
    """
    session_id = explicit_filters.get("session_id")
    session_ids = [session_id] if session_id else None
    return load_full_transcripts(
        cfg,
        session_ids=session_ids,
        since=explicit_filters.get("since"),
        until=explicit_filters.get("until"),
        person=explicit_filters.get("person"),
        max_sessions=cfg.rag.wide_max_sessions,
        max_total_chars=cfg.rag.wide_max_chars,
        max_chars_per_session=cfg.rag.wide_max_chars_per_session,
    )


def _empty_index_response(
    retrieval_ms: float,
    *,
    filters: dict[str, dict[str, Any]] | None = None,
    wide_considered: int = 0,
) -> AskResult:
    """Friendly response when ALL retrieval paths returned zero context.

    Distinguishes between three real cases:

    - **Empty index** (no filters passed and still nothing came back,
      AND the wide loader didn't see any sessions on disk either).
      Direct the user to ``--reindex --rebuild``.
    - **Sessions exist on disk but didn't match filters / didn't match
      the wide path** — typical when ``wide_considered>0`` but the
      transcripts have zero content for the question. Echo back what
      was tried.
    - **Filters were too narrow** AND wide is off — echo the filters
      so the user knows what to relax.

    Either way we DO NOT raise — empty is a legitimate state, the user
    just needs a hint.
    """
    if filters:
        filt_desc = ", ".join(
            f"{k} {next(iter(v.items()))[0]} {next(iter(v.items()))[1]!r}"
            for k, v in filters.items()
        )
        wide_hint = (
            f" The wide loader saw {wide_considered} session(s) but couldn't "
            f"build a usable context."
            if wide_considered
            else ""
        )
        answer = (
            f"No chunks matched the active filters ({filt_desc}).{wide_hint} "
            f"Possible causes: (a) no sessions were recorded in that "
            f"range yet, or (b) the sessions exist but haven't been "
            f"summarized (so they only have transcript chunks, not "
            f"`decision`/`action_item`/`summary` chunks). Try widening "
            f"the date range, dropping a filter, passing `--wide` to "
            f"force full-transcript reading, or running "
            f"`./jarvis-cli --summarize <session_id>` for recent sessions."
        )
    else:
        answer = (
            "I have no indexed sessions yet, so I can't answer this. "
            "Run `./jarvis-cli --reindex --rebuild` to index everything "
            "in your Jarvis_Logs/sessions/ directory, or summarize a "
            "new session with `./jarvis-cli --summarize <id>` (which "
            "auto-indexes)."
        )
    return AskResult(
        answer=answer,
        sources=[],
        chunks=[],
        metrics=AskMetrics(
            retrieval_ms=round(retrieval_ms, 1),
            total_ms=round(retrieval_ms, 1),
        ),
    )


def metrics_to_dict(metrics: AskMetrics) -> dict[str, Any]:
    """Convenience wrapper for the CLI to print metrics as JSON."""
    return asdict(metrics)


__all__ = [
    "AskError",
    "AskMetrics",
    "AskResult",
    "ask",
    "metrics_to_dict",
]
