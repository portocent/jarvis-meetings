"""LLM-driven query planner for the RAG layer (§5.19).

Problem this solves: when a user asks "what did we decide today?",
naively embedding that query into a vector search returns whatever is
semantically close to the words "decide today" — which in a realistic
index of mostly transcript chunks means short, generic turns ("ok",
"do it") rather than the actual ``decision`` chunks. Forcing the user
to pass ``--type decision --since 2026-05-19`` is friction the user
shouldn't have to pay.

Solution: a one-shot LLM call BEFORE retrieval that reads the user's
question and produces a structured plan:

- which ``type`` of chunk to focus on (``decision`` / ``action_item``
  / ``summary`` / ``transcript`` / null = no filter)
- a date range (``since`` / ``until``) when the question contains
  temporal hints ("today", "yesterday", "this week", "el lunes")
- an optional ``session_id`` when the question names a specific
  meeting
- a ``rewritten_query`` that strips the structural hints and leaves a
  pure semantic query (so the embedding model focuses on the right
  thing)

The plan is then merged with whatever explicit CLI flags the user
passed — explicit flags ALWAYS win. The user always retains a fully
deterministic escape hatch (``--no-plan``).

Failure modes are handled defensively: if the LLM returns garbage
JSON, or if any field doesn't validate, we fall back to an empty
plan (no filter, original query) and the search runs as if the
planner wasn't there. The user-facing pipeline NEVER fails because
the planner did.

Cost: one extra LLM call (~80 input tokens, ~120 output tokens). At
Gemini Flash / GPT-4o-mini prices that's a fraction of a cent.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from jarvis.config import Config
from jarvis.llm import (
    LLMAuthError,
    LLMConfigError,
    LLMError,
    LLMRateLimitError,
    LLMTransportError,
    make_client,
)
from jarvis.skills import load_skill

logger = logging.getLogger(__name__)


# Default planner prompt. Kept in English (instructions in English on
# multilingual content reliably produce well-structured output across
# models — see the same rationale in pipelines/ask.py). The {today_*}
# placeholders are filled at call time so the model can interpret
# relative dates.
_DEFAULT_PLANNER_PROMPT = """\
You are a query planner for a RAG system over meeting transcripts.

Today is {today_date} ({weekday}). Yesterday was {yesterday_date}. \
One week ago was {week_ago_date}. The current month is {month_start} \
to {month_end_estimate}.

The RAG index stores chunks of past meetings with these metadata fields:
- type: one of "summary" | "decision" | "action_item" | "transcript"
- date: meeting day in ISO format YYYY-MM-DD
- session_id: identifier of the meeting (format: session_YYYYMMDD_HHMMSS)
- speaker: name of the person speaking (transcript chunks)
- owner: who owns / made the decision (decision chunks)
- assignee: who is responsible for the action item (action_item chunks)

Recently indexed sessions (most recent first; pick from this list \
when the user names a meeting by time / topic):
{known_sessions}

People who have appeared in past sessions (use exact name from this \
list when the user mentions someone by a short name / nickname):
{known_people}

Your job: read the user's question and emit a JSON plan that tells \
the retriever which chunks to fetch. Output ONLY the JSON object, \
no prose, no markdown fences.

JSON schema:
{{
  "filters": {{
    "type": "summary" | "decision" | "action_item" | "transcript" | null,
    "since": "YYYY-MM-DD" | null,
    "until": "YYYY-MM-DD" | null,
    "session_id": "session_..." | null,
    "person": "<exact name from the known-people list>" | null
  }},
  "rewritten_query": "<concise semantic query, stripped of temporal/type/person words>",
  "intent": "list" | "synthesize" | "lookup",
  "reasoning": "<one short sentence explaining the plan>"
}}

Rules:
1. Type-mapping heuristics (apply only when the user clearly signals it):
   - "what did we decide", "decisions", "qué decidimos", "decisiones" → type="decision"
   - "action items", "todos", "tasks", "pendientes", "acciones" → type="action_item"
   - "summary", "overview", "recap", "resumen", "qué pasó" → type="summary"
   - When unclear, leave type=null (the retriever will rank across all types).

2. Temporal hints → date filters (always use the literal dates above):
   - "today" / "hoy" → since={today_date}, until={today_date}
   - "yesterday" / "ayer" → since={yesterday_date}, until={yesterday_date}
   - "this week" / "esta semana" → since={week_ago_date}, until={today_date}
   - "this month" / "este mes" → since={month_start}, until={today_date}
   - Named day of week → resolve to its ISO date.

3. Session selection: if the user mentions a meeting by time ("la de las 10am"),
   topic, or attendee name, and one session in the list matches, set
   session_id to that exact ID. Do NOT invent IDs.

4. Person filter — set "person" when the user clearly asks about what
   ONE specific human said / decided / committed to:
   - "qué dijo Benny ayer" → person="Benny" (or "Benny Smith" if that
     is the canonical name in the known-people list)
   - "what did Alice commit to this week" → person="Alice"
   - "summary of what John said on Monday" → person="John"
   ALWAYS pick the exact form from the known-people list when there
   is a clear match (e.g. user says "Bob" and the list has "Bob Smith"
   → emit "Bob Smith"). Do NOT set person for generic queries like
   "who attended", "list participants" — those want type=summary, not
   a person filter.

5. rewritten_query: keep the semantic core, drop temporal/type/person
   words. Examples:
   - "qué decisiones se tomaron hoy sobre el rollout" → "rollout"
   - "resumen de lo que dijo Bob el lunes" → "Bob talking points"
   - "what did Alice decide about CI" → "CI"
   If the query is already minimal, copy it as-is.

6. intent:
   - "list": user wants to enumerate items (decisions, actions, attendees).
   - "synthesize": user wants a high-level narrative / summary.
   - "lookup": user is asking about a specific topic / fact / quote.

7. reasoning: 8-15 words explaining the choice, in English.
"""


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


class _Filters(BaseModel):
    """Pydantic schema for the planner's filter dict.

    All fields optional; ``None`` means "no constraint". We tolerate
    the LLM emitting empty strings instead of nulls (lots of small
    models do that) by post-processing them to ``None`` at parse time.

    ``person`` is a virtual field that the retriever maps to a check
    against ``speaker`` (transcripts), ``assignee`` (action items),
    ``owner`` (decisions), and a substring fallback in the chunk
    body. See :func:`jarvis.rag.search._matches_person`.
    """

    type: str | None = None
    since: str | None = None
    until: str | None = None
    session_id: str | None = None
    person: str | None = None


class _PlanResponse(BaseModel):
    """Pydantic schema for the planner's full response."""

    filters: _Filters = Field(default_factory=_Filters)
    rewritten_query: str = ""
    intent: str | None = None
    reasoning: str | None = None


@dataclass
class QueryPlan:
    """Resolved plan handed off to the retriever + answer pipeline.

    Attributes:
        query: The (possibly rewritten) query to embed for retrieval.
            Always non-empty — falls back to the original user
            question when the planner didn't rewrite anything.
        filters: Each field is either a concrete value or ``None``.
            CLI explicit flags overwrite these per field, so the
            planner is suggestive, not authoritative.
        intent: Free-text hint propagated to the answer prompt
            ("list" / "synthesize" / "lookup"). Optional.
        reasoning: Human-readable explanation for the user, shown when
            ``--show-plan`` is passed. Empty if the planner couldn't
            run.
        used_planner: True when the LLM call actually produced a
            usable plan. False when ``--no-plan`` was passed or the
            planner failed and we fell back.
        latency_ms: Wall-clock for the LLM call. 0.0 when bypassed.
    """

    query: str
    filters: dict[str, str | None] = field(default_factory=dict)
    intent: str | None = None
    reasoning: str = ""
    used_planner: bool = False
    latency_ms: float = 0.0


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def plan_query(
    cfg: Config,
    question: str,
    *,
    sessions_root: Path | None = None,
    max_known_sessions: int = 20,
    client: Any = None,
) -> QueryPlan:
    """Ask the configured LLM to plan retrieval for ``question``.

    Returns a :class:`QueryPlan`. On any error (auth / network / bad
    JSON / schema mismatch) returns a "passthrough" plan
    (``used_planner=False``, no filters, original query) so the caller
    can keep going. Errors are logged at INFO level rather than raised.

    Args:
        cfg: Active Jarvis config — same LLM client is used for the
            plan and the eventual answer. If you need a cheap-and-fast
            model just for planning while keeping a smarter model for
            the answer, use a different preset for the planning call
            via ``--llm-preset`` then re-run with the original preset
            for the answer (or extend this function with a
            ``planner_preset`` arg later).
        question: The user's natural-language query, unmodified.
        sessions_root: Directory where session subfolders live.
            Defaults to ``cfg.paths.sessions_dir``. Used to feed the
            planner the most-recent session IDs so it can resolve
            phrases like "the 10am meeting".
        max_known_sessions: Cap on how many recent sessions to inline
            in the prompt (token budget). 20 is enough for "today",
            "yesterday", "this week" coverage on a typical user.
    """
    if not question.strip():
        return QueryPlan(query=question, used_planner=False)

    today = date.today()
    week_ago = today - timedelta(days=7)
    yesterday = today - timedelta(days=1)
    # Use day 1 of current month as `month_start`; the LLM doesn't
    # need to know exact last-day-of-month — it picks today as
    # `until`. We give a rough month-end string just so the prompt
    # reads naturally.
    month_start = today.replace(day=1).isoformat()
    month_end = (today.replace(day=28) + timedelta(days=4)).replace(day=1).isoformat()

    sessions_root = sessions_root or cfg.paths.sessions_dir
    known = _format_known_sessions(sessions_root, limit=max_known_sessions)
    people = _format_known_people(cfg)

    planner_skill = load_skill("query_planner", fallback_prompt=_DEFAULT_PLANNER_PROMPT)
    if cfg.rag.planner_system_prompt:
        template = cfg.rag.planner_system_prompt.strip()
        system_prompt = template.format(
            today_date=today.isoformat(),
            yesterday_date=yesterday.isoformat(),
            week_ago_date=week_ago.isoformat(),
            month_start=month_start,
            month_end_estimate=month_end,
            weekday=today.strftime("%A"),
            known_sessions=known,
            known_people=people,
        )
    else:
        system_prompt = planner_skill.render_system(
            today_date=today.isoformat(),
            yesterday_date=yesterday.isoformat(),
            week_ago_date=week_ago.isoformat(),
            month_start=month_start,
            month_end_estimate=month_end,
            weekday=today.strftime("%A"),
            known_sessions=known,
            known_people=people,
        )

    t0 = time.monotonic()
    if client is None:
        try:
            client = make_client(cfg)
        except (LLMConfigError, LLMAuthError) as e:
            logger.info("Query planner skipped (LLM not configured: %s)", e)
            return QueryPlan(query=question, used_planner=False)

    user_prompt = f'User question:\n"""\n{question.strip()}\n"""\n\nOutput the JSON plan now:'

    try:
        # Planner output is tiny (~150 tokens), so we cap aggressively.
        response = client.complete(user_prompt, system=system_prompt, max_tokens=400)
    except (LLMAuthError, LLMRateLimitError, LLMTransportError, LLMError) as e:
        logger.info("Query planner LLM call failed: %s — falling back", e)
        return QueryPlan(query=question, used_planner=False)
    latency_ms = (time.monotonic() - t0) * 1000.0

    plan = _parse_plan_response(response.text, question)
    plan.latency_ms = round(latency_ms, 1)
    plan.used_planner = True
    return plan


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _parse_plan_response(text: str, original_question: str) -> QueryPlan:
    """Tolerate code fences, leading prose, and `null` vs `""` from the LLM.

    Returns a passthrough plan (no filters, original query) on any
    parse error so the caller never crashes because the model spoke
    incorrectly.
    """
    json_blob = _extract_json_object(text)
    if json_blob is None:
        logger.info("Query planner returned no JSON object; using passthrough")
        return QueryPlan(query=original_question)
    try:
        parsed = _PlanResponse.model_validate_json(json_blob)
    except ValidationError as e:
        logger.info("Query planner JSON didn't validate: %s — using passthrough", e)
        return QueryPlan(query=original_question)
    except Exception as e:  # noqa: BLE001 — JSON parser may raise other errors
        logger.info("Query planner JSON couldn't be parsed: %s", e)
        return QueryPlan(query=original_question)

    filters = {
        "type": _normalize_str(parsed.filters.type),
        "since": _normalize_date(parsed.filters.since),
        "until": _normalize_date(parsed.filters.until),
        "session_id": _normalize_str(parsed.filters.session_id),
        "person": _normalize_str(parsed.filters.person),
    }
    # Validate enum values for `type`; if the LLM hallucinated something
    # outside our schema, drop it instead of passing junk downstream.
    if filters["type"] not in (None, "summary", "decision", "action_item", "transcript"):
        logger.info("Query planner emitted unknown type %r; dropping", filters["type"])
        filters["type"] = None

    rewritten = (parsed.rewritten_query or "").strip() or original_question
    return QueryPlan(
        query=rewritten,
        filters=filters,
        intent=_normalize_str(parsed.intent),
        reasoning=(parsed.reasoning or "").strip(),
    )


def _extract_json_object(text: str) -> str | None:
    """Pull the first balanced ``{...}`` block from a free-form LLM response.

    Robust to:
      - Leading prose ("Here's the plan: {...}")
      - Markdown fences (```json ... ```)
      - Trailing prose after the JSON
      - Single trailing newline / whitespace

    Returns ``None`` if no plausible object is found.
    """
    if not text:
        return None
    cleaned = _strip_code_fences(text.strip())
    start = cleaned.find("{")
    if start == -1:
        return None
    depth = 0
    for i in range(start, len(cleaned)):
        ch = cleaned[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return cleaned[start : i + 1]
    return None


_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.MULTILINE)


def _strip_code_fences(text: str) -> str:
    """Remove ```json ... ``` wrappers without disturbing nested braces."""
    return _FENCE_RE.sub("", text)


def _normalize_str(value: Any) -> str | None:
    """Treat empty strings / 'null' / whitespace as ``None``.

    Several models love to emit ``"null"`` (string) when asked for a
    nullable field. We coerce all of those into Python ``None`` so the
    downstream filter merger doesn't apply an "id == 'null'" filter
    that would match zero chunks.
    """
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in {"null", "none", "n/a", "na"}:
        return None
    return s


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _normalize_date(value: Any) -> str | None:
    """Validate ISO ``YYYY-MM-DD``; reject anything else.

    Drops "2026-05-19T10:00" / "May 19" / etc. — letting bad dates
    through would silently zero out the result set with a confusing
    "no chunks matched" message. Better to skip the filter entirely.
    """
    s = _normalize_str(value)
    if s is None:
        return None
    if not _DATE_RE.match(s):
        logger.info("Query planner emitted non-ISO date %r; dropping", s)
        return None
    return s


def _format_known_people(cfg: Config, *, limit: int = 30) -> str:
    """Inline up to ``limit`` distinct people from the index into the prompt.

    Lazy import of :mod:`jarvis.rag.search` keeps the planner module
    importable in unit-test environments where LEANN isn't installed.
    Returns "(none)" when the index is empty or unreadable so the
    prompt still renders cleanly.
    """
    try:
        from jarvis.rag.search import known_people  # local to avoid hard dep on LEANN
    except Exception:  # noqa: BLE001 — defensive against import-time errors
        return "(none)"
    try:
        names = known_people(cfg, limit=limit)
    except Exception as e:  # noqa: BLE001 — never let this break the planner
        logger.info("Could not enumerate known people for planner: %s", e)
        return "(none)"
    if not names:
        return "(none — run --label-speakers on a session to populate this)"
    return "\n".join(f"- {n}" for n in names)


def _format_known_sessions(sessions_root: Path, *, limit: int) -> str:
    """Inline the most recent session IDs in the planner prompt.

    Without this, the planner can't resolve "la reunión con Bob ayer"
    into a concrete ``session_id`` filter. With it, the planner can
    match against title/date/time fields.

    We project a slim shape for token economy: ``session_id (date,
    duration, title-if-present)``. Falls back to a single line when
    the directory is unreadable.
    """
    if not sessions_root.exists():
        return "(none)"
    candidates: list[tuple[str, Path]] = []
    try:
        for child in sessions_root.iterdir():
            if not child.is_dir():
                continue
            if not child.name.startswith("session_"):
                continue
            candidates.append((child.name, child))
    except OSError:
        return "(unreadable)"
    candidates.sort(key=lambda t: t[0], reverse=True)
    candidates = candidates[:limit]
    if not candidates:
        return "(none)"
    lines: list[str] = []
    for sid, sdir in candidates:
        meta = _session_brief(sdir, sid)
        lines.append(f"- {sid}{meta}")
    return "\n".join(lines)


def _session_brief(session_dir: Path, session_id: str) -> str:
    """Best-effort title/duration suffix for a session list entry.

    Reads only ``<id>.json`` (the canonical metadata file). Never
    raises — returns "" if anything goes wrong, which yields a clean
    "- session_xxxx" line in the prompt.
    """
    json_path = session_dir / f"{session_id}.json"
    if not json_path.exists():
        return ""
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    md = data.get("metadata", {}) if isinstance(data, dict) else {}
    parts: list[str] = []
    if md.get("started_at"):
        parts.append(str(md["started_at"]))
    if md.get("language"):
        parts.append(f"lang={md['language']}")
    if md.get("meeting_title"):
        parts.append(f'"{md["meeting_title"]}"')
    if not parts:
        return ""
    return "  (" + ", ".join(parts) + ")"


__all__ = ["QueryPlan", "plan_query"]
