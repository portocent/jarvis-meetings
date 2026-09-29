"""Post-session summarize pipeline (§5.18).

Takes an existing session's `.md` transcript + `.json` metadata, sends
them through the configured `LLMClient`, validates the response against
a JSON schema, and writes back to the same session folder:

    <session>.summary.md             ← flowing narrative (200-400 words)
    <session>.decisions.json         ← [{id, text, owner, context, source_ts}]
    <session>.action_items.json      ← [{id, task, assignee, due, source_ts, source_speaker}]
    <session>.architecture.md        ← architecture-focused brief
    <session>.architecture.json      ← architecture topics / decisions / tasks
    <session>.summary.metrics.json   ← {provider, model, tokens, cost, latency, retries}
    <session>.summary.hash           ← sha256(transcript) for idempotency

Triggered automatically at the end of a normal session (unless
`auto = false` or `--no-summarize` is passed) and on demand via
`./jarvis-cli --summarize <session_id>`.

The LLM response is expected to be split by a literal `---JSON---`
separator line into the prose summary (first part) and a JSON payload
(second part). The JSON is then validated with `pydantic`. On schema
failure, the pipeline retries up to `cfg.summarize.max_retries` times,
each retry feeding the previous error back as a correction prompt.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field, ValidationError

from ..config import Config
from ..llm import (
    LLMAuthError,
    LLMClient,
    LLMConfigError,
    LLMError,
    LLMRateLimitError,
    LLMTransientError,
    LLMTransportError,
    Response,
    make_client,
)
from ..storage import resolve_session_dir

JSON_SEPARATOR = "---JSON---"
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.MULTILINE)


# ---------------------------------------------------------------------------
# Pydantic models for schema validation
# ---------------------------------------------------------------------------


class _Decision(BaseModel):
    id: str
    text: str
    owner: str | None = None
    context: str | None = None
    source_ts: str | None = None


class _ActionItem(BaseModel):
    id: str
    task: str
    assignee: str | None = None
    due: str | None = None
    source_ts: str | None = None
    source_speaker: str | None = None


class _Payload(BaseModel):
    decisions: list[_Decision] = Field(default_factory=list)
    action_items: list[_ActionItem] = Field(default_factory=list)
    # 3-5 short topic labels (noun phrases like "AWS migration",
    # "Q3 roadmap"). Defaults to [] so older summaries still validate
    # and so models that ignore the new field don't break the pipeline.
    topics: list[str] = Field(default_factory=list)


class _ArchitectureTopic(BaseModel):
    id: str
    title: str
    summary: str
    evidence: Literal["explicit", "inferred"]
    source_ts: str | None = None


class _ArchitectureDecision(BaseModel):
    id: str
    text: str
    status: Literal["decided", "proposed", "pending"]
    evidence: Literal["explicit", "inferred"]
    rationale: str | None = None
    owner: str | None = None
    source_ts: str | None = None


class _ArchitectureTask(BaseModel):
    id: str
    task: str
    priority: Literal["high", "medium", "low"]
    rationale: str
    evidence: Literal["explicit", "inferred"]
    owner: str | None = None
    due: str | None = None
    source_ts: str | None = None


class _ArchitectureRisk(BaseModel):
    id: str
    risk: str
    impact: str
    mitigation: str | None = None
    evidence: Literal["explicit", "inferred"]
    source_ts: str | None = None


class _ArchitectureQuestion(BaseModel):
    id: str
    question: str
    why_it_matters: str
    evidence: Literal["explicit", "inferred"]
    source_ts: str | None = None


class _ArchitecturePayload(BaseModel):
    architecture_topics: list[_ArchitectureTopic] = Field(default_factory=list)
    architecture_decisions: list[_ArchitectureDecision] = Field(default_factory=list)
    architecture_tasks: list[_ArchitectureTask] = Field(default_factory=list)
    risks: list[_ArchitectureRisk] = Field(default_factory=list)
    open_questions: list[_ArchitectureQuestion] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Result + custom exceptions
# ---------------------------------------------------------------------------


@dataclass
class SummaryMetrics:
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    cost_usd: float | None = None
    latency_ms: float = 0.0
    retries: int = 0
    schema_errors: list[str] = field(default_factory=list)
    transcript_chars: int = 0
    transcript_sha256: str = ""
    timestamp: float = 0.0


@dataclass
class SummaryResult:
    summary_md: str
    decisions: list[dict]
    action_items: list[dict]
    metrics: SummaryMetrics
    outputs: dict[str, Path]  # kind → path written
    topics: list[str] = field(default_factory=list)
    architecture_md: str = ""
    architecture: dict[str, Any] = field(default_factory=dict)


@dataclass
class ArchitectureResult:
    architecture_md: str
    architecture: dict[str, Any]
    outputs: dict[str, Path]
    response: Response
    retries: int = 0
    schema_errors: list[str] = field(default_factory=list)
    skipped: bool = False


class SummarizeError(Exception):
    """Pipeline-level error (input missing, transcript too long, etc.)."""


class SummarySchemaError(SummarizeError):
    """LLM returned a response that does not match the expected schema."""


# ---------------------------------------------------------------------------
# Default prompts
# ---------------------------------------------------------------------------


DEFAULT_SYSTEM_PROMPT = """You are an expert meeting note-taker. You receive a meeting transcript and produce a STRUCTURED summary plus extracted decisions, action items, and topics.

Output language: {language}.

OUTPUT FORMAT (STRICT — follow exactly):

1. First, a flowing narrative summary in {language}, 200-400 words,
   plain prose (no bullets, no headers, no markdown formatting beyond
   blank lines between paragraphs). Cover: main topics discussed,
   relevant context, tone of the meeting.

2. Then, on its own line, the literal separator:
{separator}

3. Then, ONE JSON object — and nothing else after it — with this exact shape:

{{
  "decisions": [
    {{
      "id": "d1",
      "text": "Concrete decision that was made (in {language}).",
      "owner": "Speaker name (matches the transcript) OR null",
      "context": "Brief context: why it was decided (in {language}) OR null",
      "source_ts": "Timestamp HH:MM:SS from the transcript OR null"
    }}
  ],
  "action_items": [
    {{
      "id": "a1",
      "task": "Concrete task to be done (in {language}).",
      "assignee": "Speaker name responsible OR null",
      "due": "Explicit due date if mentioned (free text) OR null",
      "source_ts": "Timestamp HH:MM:SS from the transcript OR null",
      "source_speaker": "Speaker who proposed the action OR null"
    }}
  ],
  "topics": ["Short topic label", "Another topic"]
}}

RULES:
- The narrative AND the JSON values must be in {language}.
- Speaker names must EXACTLY match the labels used in the transcript. Never invent, merge, alias or transform speaker labels (no SPEAKER_XX unless it literally appears in the transcript).
- If there are no decisions, return "decisions": [].
- If there are no action items, return "action_items": [].
- Do NOT add any text after the JSON object.
- Do NOT wrap the JSON in ```code fences```.
- Generate sequential ids: d1, d2, ... for decisions; a1, a2, ... for action items.

TOPICS:
- Extract 3 to 5 topics that capture the *themes* of the meeting
  (NOT a play-by-play of what was discussed, NOT the action items).
  Examples of good topics: "AWS migration", "Intake process", "Q3 roadmap",
  "Onboarding playbook". Avoid: "Meeting", "Discussion", "Project",
  "Sync", or vague terms with no information.
- Topics must be SHORT noun phrases (2-4 words), Title-Cased, in
  English even if the meeting language is something else (this keeps
  cross-language meetings linkable to the same topic node — e.g. a
  meeting in Spanish about "migración a AWS" and one in English about
  "AWS migration" should BOTH use the topic "AWS migration").
- REUSE EXISTING TOPICS when applicable: pick verbatim from the
  "EXISTING TOPICS" list below when the meeting clearly continues
  that thread. Only invent a new topic when none of the existing ones
  fit. Reusing topics is what makes the knowledge graph useful.
- Acronyms stay UPPER CASE: "AWS", "ERP", "API", "Q3" (not "Aws",
  "Erp", "Api", "q3").
- If the transcript is too sparse to identify meaningful topics
  (e.g. very short or off-topic), return "topics": [].

EXISTING TOPICS (re-use these when relevant; one per line):
{existing_topics}
"""


_USER_PROMPT_TEMPLATE = """Meeting transcript follows. Produce the summary and the JSON as instructed.

{transcript_md}"""


DEFAULT_TOPIC_SYNTHESIS_SYSTEM_PROMPT = """You maintain living synthesis notes for project topics. Each topic has an existing synthesis (prose summarizing what has been decided about that topic so far, across many meetings). A NEW meeting just happened; your job is to fold its content into each affected topic's synthesis AND classify each topic into its project.

Return ONLY one JSON object — nothing else, no markdown fences:

{{
  "topics": {{
    "<Topic Name>": "<updated synthesis prose>"
  }},
  "assignments": {{
    "<Topic Name>": "<Project Name>"
  }}
}

`topics`: one entry per topic listed in the user prompt, keyed EXACTLY as listed.
`assignments`: one entry per topic as well, value = the project name picked VERBATIM from the PROJECTS list in the user prompt.

Rules for each synthesis:
- ENGLISH prose, 3-8 sentences.
- Emphasize concrete decisions: state each decision with its meeting date, e.g. "On 2026-09-23 it was decided that ...".
- Merge the NEW meeting's decisions/findings into the existing synthesis: keep still-valid prior decisions, supersede or extend ones the new meeting changed (say so explicitly with both dates), and add what is new.
- Reference 1-3 key meetings by title as Obsidian wikilinks, e.g. [[2026-09-23 PT IdP and architecture decisions]].
- Do not invent decisions that are not in the provided material. If the existing synthesis is empty, write a fresh one from the meeting content alone.
- Keep the prose compact: this note is the canonical "what did we decide about X" answer.

Rules for assignments:
- Each project in the PROJECTS list has a one-paragraph description. Match the TOPIC to the project whose description covers its subject matter.
- Use the project name EXACTLY as listed (it is a note name; renaming breaks links).
- Every topic must get exactly one assignment. When genuinely torn between two, pick the more specific fit; only fall back to the default project if none of the descriptions covers the topic at all.
"""


DEFAULT_ARCHITECTURE_SYSTEM_PROMPT = """You are a senior software architect reviewing a meeting transcript for architecture-relevant content.

Output language: {language}.

Your job:
- Detect architecture topics, risks, trade-offs, decisions, pending decisions, and concrete architecture tasks.
- Include both explicit meeting content and useful architect-level inferences.
- NEVER present inferred recommendations as decisions that were already made.
- Mark every item with "evidence": "explicit" or "inferred".
- Prefer source timestamps when the transcript provides them; otherwise use null.
- Speaker names should match the transcript when an owner is known.
- If the meeting does not contain meaningful architecture-relevant content,
  return ALL JSON arrays empty. Do NOT invent architecture work from generic
  project management, scheduling, status updates, bug triage, or low-level
  implementation details unless they materially affect system design,
  cross-service contracts, non-functional requirements, technology choices,
  integration boundaries, data flows, security, scalability, reliability,
  deployment architecture, or long-term technical debt.

OUTPUT FORMAT (STRICT — follow exactly):

1. First, a markdown architecture brief in {language}. Use these sections when relevant:
   # Architecture Brief
   ## Architecture Topics
   ## Decisions And Pending Decisions
   ## Risks And Trade-offs
   ## Architecture Tasks
   ## Open Questions

2. Then, on its own line, the literal separator:
{separator}

3. Then, ONE JSON object — and nothing else after it — with this exact shape:

{{
  "architecture_topics": [
    {{
      "id": "at1",
      "title": "Short architecture topic title (in {language})",
      "summary": "Why this is architecturally relevant (in {language})",
      "evidence": "explicit OR inferred",
      "source_ts": "Timestamp HH:MM:SS OR null"
    }}
  ],
  "architecture_decisions": [
    {{
      "id": "ad1",
      "text": "Decision made or decision candidate (in {language})",
      "status": "decided OR proposed OR pending",
      "evidence": "explicit OR inferred",
      "rationale": "Context or trade-off behind it (in {language}) OR null",
      "owner": "Speaker name OR null",
      "source_ts": "Timestamp HH:MM:SS OR null"
    }}
  ],
  "architecture_tasks": [
    {{
      "id": "aa1",
      "task": "Concrete task for the architect or architecture track (in {language})",
      "priority": "high OR medium OR low",
      "rationale": "Why this task matters (in {language})",
      "evidence": "explicit OR inferred",
      "owner": "Speaker name OR null",
      "due": "Explicit due date if mentioned OR null",
      "source_ts": "Timestamp HH:MM:SS OR null"
    }}
  ],
  "risks": [
    {{
      "id": "ar1",
      "risk": "Architecture risk, constraint, or technical debt (in {language})",
      "impact": "Expected impact if ignored (in {language})",
      "mitigation": "Potential mitigation (in {language}) OR null",
      "evidence": "explicit OR inferred",
      "source_ts": "Timestamp HH:MM:SS OR null"
    }}
  ],
  "open_questions": [
    {{
      "id": "aq1",
      "question": "Question the architect should resolve (in {language})",
      "why_it_matters": "Why it affects architecture or delivery (in {language})",
      "evidence": "explicit OR inferred",
      "source_ts": "Timestamp HH:MM:SS OR null"
    }}
  ]
}}

RULES:
- The markdown brief AND JSON values must be in {language}.
- If a category has no relevant items, return an empty list for it.
- If there is no meaningful architecture-relevant content, return empty lists
  for EVERY category. A short markdown note saying no architecture content was
  detected is acceptable before the separator.
- Use sequential ids with prefixes: at, ad, aa, ar, aq.
- Do NOT wrap the JSON in ```code fences```.
- Do NOT add text after the JSON object.
"""


_ARCHITECTURE_USER_PROMPT_TEMPLATE = """Analyze this meeting for architecture-relevant content.

Use the transcript as the source of truth. The existing summary artifacts are context only.

EXISTING SUMMARY:
{summary_md}

EXISTING DECISIONS JSON:
{decisions_json}

EXISTING ACTION ITEMS JSON:
{actions_json}

EXISTING TOPICS JSON:
{topics_json}

MEETING TRANSCRIPT:
{transcript_md}"""


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def summarize_session(
    cfg: Config,
    session_id: str,
    *,
    client: LLMClient | None = None,
    force: bool = False,
    printer: Callable[[str], None] = print,
) -> SummaryResult | None:
    """Run the summarize pipeline on `session_id`. Returns None if skipped.

    Args:
        cfg: fully-loaded `Config`.
        session_id: the session identifier (e.g. `session_20260519_093222`).
        client: optional pre-built `LLMClient`. If `None`, one is built
            from `cfg` via `make_client`. Pass a `MockLLMClient` to test
            without hitting a real provider.
        force: ignore idempotency and re-run even if the hash matches.
        printer: where to send progress messages (default: `print`).

    Returns:
        `SummaryResult` on success, `None` if skipped (idempotency hit).

    Raises:
        SummarizeError: input missing / transcript too long / schema retries exhausted.
        LLMError (or subclasses): provider-level failure.
        FileNotFoundError: session directory or transcript not found.
    """
    session_dir = resolve_session_dir(cfg.paths.sessions_dir, session_id)
    transcript_path = session_dir / f"{session_id}.md"
    metadata_path = session_dir / f"{session_id}.json"

    if not transcript_path.exists():
        raise FileNotFoundError(
            f"Transcript not found at {transcript_path}. "
            f"Has the session been finalized?"
        )

    transcript_md = transcript_path.read_text(encoding="utf-8")
    transcript_hash = hashlib.sha256(transcript_md.encode("utf-8")).hexdigest()

    hash_path = session_dir / f"{session_id}.summary.hash"
    if (
        cfg.summarize.idempotent
        and not force
        and hash_path.exists()
        and hash_path.read_text(encoding="utf-8").strip() == transcript_hash
    ):
        printer(
            f"⏭️  Summary up-to-date for {session_id} "
            f"(transcript hash matches). Use --re-summarize to force."
        )
        return None

    # Resolve language: 'auto' = read from metadata.
    language = cfg.summarize.language
    if language.strip().lower() == "auto":
        language = _detect_language(metadata_path) or "the transcript language"

    # Effective token caps (0 = inherit from [llm]).
    max_in = cfg.summarize.max_input_tokens or cfg.llm.max_input_tokens
    max_out = cfg.summarize.max_output_tokens or cfg.llm.max_output_tokens

    # Rough size check: ~4 chars per token. We only guardrail, not block
    # exactly. The provider returns the real count after the call.
    est_tokens = len(transcript_md) // 4
    if est_tokens > max_in:
        raise SummarizeError(
            f"Transcript estimated at {est_tokens:,} tokens, which exceeds "
            f"max_input_tokens={max_in:,}. The single-shot pipeline is not "
            f"appropriate for transcripts this large. Enable the map-reduce "
            f"pipeline (§7.2, not implemented in the MVP) or split the "
            f"session into smaller chunks."
        )

    client = client or make_client(cfg)

    printer(f"📝 Summarizing {session_id} (≈{est_tokens:,} input tokens, "
            f"lang={language}) ...")

    # Inject the list of topics already present in the Obsidian vault
    # so the LLM can re-use them instead of coining a new variant
    # ("AWS migration" vs "Migration to AWS"). Best-effort: if
    # Obsidian is disabled or the vault is missing, we feed an empty
    # list and the model invents fresh topics. Either way summarize
    # works; only the cross-meeting linking quality differs.
    existing_topics = _gather_existing_topics(cfg)
    existing_topics_block = (
        "\n".join(f"- {t}" for t in existing_topics)
        if existing_topics
        else "(none yet — invent fresh topics that follow the rules above)"
    )

    system_prompt = (cfg.summarize.system_prompt or DEFAULT_SYSTEM_PROMPT).format(
        language=language,
        separator=JSON_SEPARATOR,
        existing_topics=existing_topics_block,
    )
    user_prompt = _USER_PROMPT_TEMPLATE.format(transcript_md=transcript_md)

    summary_md, payload, response, retries, schema_errors = _call_with_retries(
        client,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        max_output_tokens=max_out,
        max_retries=cfg.summarize.max_retries,
        printer=printer,
    )

    architecture_md = ""
    architecture_payload: _ArchitecturePayload | None = None
    arch_response: Response | None = None
    arch_retries = 0
    arch_schema_errors: list[str] = []
    if cfg.summarize.architecture.enabled:
        # The architecture pass is a SECONDARY artifact: it must never sink
        # the (already generated and paid-for) primary summary. We therefore
        # run it best-effort — any failure (schema retries exhausted, rate
        # limit, transport error, …) is logged and we continue to write the
        # summary, mirroring how RAG indexing / Obsidian export degrade.
        arch_max_out = cfg.summarize.architecture.max_output_tokens or max_out
        # Guardrail: the architecture input is the full transcript PLUS the
        # summary artifacts, so it can be larger than the summary call.
        # Estimate (~4 chars/token) and skip if it would blow past max_in.
        arch_est_tokens = (
            len(transcript_md)
            + len(summary_md)
            + sum(len(d.text or "") for d in payload.decisions)
            + sum(len(a.task or "") for a in payload.action_items)
        ) // 4
        if arch_est_tokens > max_in:
            printer(
                f"   • architecture: skipped for {session_id} "
                f"(estimated {arch_est_tokens:,} input tokens exceeds "
                f"max_input_tokens={max_in:,})"
            )
        else:
            printer(f"🏛️  Analyzing architecture for {session_id} ...")
            try:
                (
                    architecture_md,
                    architecture_payload,
                    arch_response,
                    arch_retries,
                    arch_schema_errors,
                ) = _generate_architecture_brief(
                    client,
                    cfg=cfg,
                    language=language,
                    transcript_md=transcript_md,
                    summary_md=summary_md,
                    payload=payload,
                    max_output_tokens=arch_max_out,
                    max_retries=cfg.summarize.max_retries,
                    printer=printer,
                )
            except (SummarizeError, LLMError) as e:
                architecture_md = ""
                architecture_payload = None
                arch_response = None
                printer(
                    f"⚠️  Architecture pass failed for {session_id} "
                    f"(summary is unaffected): {e}"
                )
            else:
                if not _architecture_payload_has_content(architecture_payload):
                    _remove_architecture_outputs(session_dir, session_id)
                    architecture_md = ""
                    architecture_payload = None
                    printer(
                        f"   • architecture: skipped for {session_id} "
                        f"(no architecture-relevant content detected)"
                    )

    _warn_topic_duplicates(cfg, list(payload.topics), printer)
    topic_syntheses: tuple[dict[str, str], dict[str, str]] | None = None
    if cfg.summarize.topic_synthesis.enabled:
        synth_max_out = (
            cfg.summarize.topic_synthesis.max_output_tokens or max_out
        )
        topic_syntheses = _generate_topic_syntheses_best_effort(
            client,
            session_id=session_id,
            cfg=cfg,
            summary_md=summary_md,
            payload=payload,
            max_output_tokens=synth_max_out,
            printer=printer,
        )

    metrics = SummaryMetrics(
        provider=cfg.llm.provider,
        model=response.model,
        input_tokens=(
            response.input_tokens
            + (arch_response.input_tokens if arch_response else 0)
        ),
        output_tokens=(
            response.output_tokens
            + (arch_response.output_tokens if arch_response else 0)
        ),
        cache_read_tokens=(
            response.cache_read_tokens
            + (arch_response.cache_read_tokens if arch_response else 0)
        ),
        cache_creation_tokens=(
            response.cache_creation_tokens
            + (arch_response.cache_creation_tokens if arch_response else 0)
        ),
        cost_usd=_sum_optional_costs(
            response.cost_usd,
            arch_response.cost_usd if arch_response else None,
        ),
        latency_ms=(
            response.latency_ms
            + (arch_response.latency_ms if arch_response else 0.0)
        ),
        retries=retries + arch_retries,
        schema_errors=schema_errors + arch_schema_errors,
        transcript_chars=len(transcript_md),
        transcript_sha256=transcript_hash,
        timestamp=time.time(),
    )

    outputs = _write_outputs(
        session_dir,
        session_id,
        summary_md,
        payload,
        metrics,
        transcript_hash,
        architecture_md=architecture_md,
        architecture_payload=architecture_payload,
        topic_syntheses=topic_syntheses,
    )

    # Report the COMBINED summary + architecture cost (metrics already
    # aggregates both passes) so the printed total matches metrics.json.
    arch_suffix = " (incl. architecture)" if arch_response is not None else ""
    printer(
        f"✓ Summary written for {session_id}{arch_suffix}: "
        f"{metrics.input_tokens} in / {metrics.output_tokens} out, "
        f"{metrics.latency_ms:.0f} ms"
        + (f", ${metrics.cost_usd:.4f}" if metrics.cost_usd else "")
        + (f", {metrics.retries} retry/ies" if metrics.retries else "")
    )
    for kind, path in outputs.items():
        printer(f"   • {kind}: {path}")

    _index_session_for_rag(cfg, session_dir, session_id, printer)
    _export_session_to_obsidian_if_enabled(cfg, session_id, printer)

    return SummaryResult(
        summary_md=summary_md,
        decisions=[d.model_dump() for d in payload.decisions],
        action_items=[a.model_dump() for a in payload.action_items],
        metrics=metrics,
        outputs=outputs,
        topics=list(payload.topics),
        architecture_md=architecture_md,
        architecture=architecture_payload.model_dump() if architecture_payload else {},
    )


def summarize_architecture_session(
    cfg: Config,
    session_id: str,
    *,
    client: LLMClient | None = None,
    printer: Callable[[str], None] = print,
) -> ArchitectureResult:
    """Generate only `<session>.architecture.md/json` for an existing session.

    This is intentionally independent from `summarize_session()` idempotency:
    it never rewrites the existing summary, decisions, action items, topics,
    metrics, hash, RAG index, or Obsidian notes. It is meant for backfilling
    architecture artifacts across older sessions.
    """
    session_dir = resolve_session_dir(cfg.paths.sessions_dir, session_id)
    transcript_path = session_dir / f"{session_id}.md"
    metadata_path = session_dir / f"{session_id}.json"

    if not transcript_path.exists():
        raise FileNotFoundError(
            f"Transcript not found at {transcript_path}. "
            f"Has the session been finalized?"
        )

    transcript_md = transcript_path.read_text(encoding="utf-8")
    language = cfg.summarize.language
    if language.strip().lower() == "auto":
        language = _detect_language(metadata_path) or "the transcript language"

    max_in = cfg.summarize.max_input_tokens or cfg.llm.max_input_tokens
    max_out = (
        cfg.summarize.architecture.max_output_tokens
        or cfg.summarize.max_output_tokens
        or cfg.llm.max_output_tokens
    )

    est_tokens = len(transcript_md) // 4
    if est_tokens > max_in:
        raise SummarizeError(
            f"Transcript estimated at {est_tokens:,} tokens, which exceeds "
            f"max_input_tokens={max_in:,}. Split the session or raise the "
            f"summarize max input token limit before generating architecture."
        )

    summary_md = _load_optional_text(session_dir / f"{session_id}.summary.md")
    payload = _load_existing_payload(session_dir, session_id)

    client = client or make_client(cfg)
    printer(
        f"🏛️  Generating architecture artifacts for {session_id} "
        f"(≈{est_tokens:,} input tokens, lang={language}) ..."
    )
    architecture_md, architecture_payload, response, retries, schema_errors = (
        _generate_architecture_brief(
            client,
            cfg=cfg,
            language=language,
            transcript_md=transcript_md,
            summary_md=summary_md,
            payload=payload,
            max_output_tokens=max_out,
            max_retries=cfg.summarize.max_retries,
            printer=printer,
        )
    )
    if not _architecture_payload_has_content(architecture_payload):
        _remove_architecture_outputs(session_dir, session_id)
        printer(
            f"↷ Architecture skipped for {session_id}: "
            f"no architecture-relevant content detected. No files written."
        )
        return ArchitectureResult(
            architecture_md="",
            architecture={},
            outputs={},
            response=response,
            retries=retries,
            schema_errors=schema_errors,
            skipped=True,
        )

    outputs = _write_architecture_outputs(
        session_dir,
        session_id,
        architecture_md,
        architecture_payload,
    )

    printer(
        f"✓ Architecture written for {session_id}: "
        f"{response.input_tokens} in / {response.output_tokens} out, "
        f"{response.latency_ms:.0f} ms"
        + (f", ${response.cost_usd:.4f}" if response.cost_usd else "")
        + (f", {retries} retry/ies" if retries else "")
    )
    for kind, path in outputs.items():
        printer(f"   • {kind}: {path}")

    return ArchitectureResult(
        architecture_md=architecture_md,
        architecture=architecture_payload.model_dump(),
        outputs=outputs,
        response=response,
        retries=retries,
        schema_errors=schema_errors,
    )


def _index_session_for_rag(
    cfg: Config,
    session_dir: Path,
    session_id: str,
    printer: Callable[[str], None],
) -> None:
    """Best-effort: feed the freshly summarized session into the RAG index.

    Lives at the tail of ``summarize_session`` so every successful
    summarize call automatically grows the cross-session index (§5.19).
    Failures here NEVER raise — the summary itself was already written
    to disk and is what matters. We print a clear warning so the user
    knows the index didn't update, with the exact recovery command.

    Skipped silently when ``[rag] enabled = false``: the user explicitly
    asked for RAG to be off, no need to spam them.
    """
    if not cfg.rag.enabled:
        return
    try:
        # Local import keeps `jarvis.pipelines.summarize` importable even
        # if the user's venv is broken for LEANN (e.g. half-installed
        # extras). Summarize keeps working, only the index update is skipped.
        from jarvis.rag import RagDisabledError, RagIndexError, add_session
    except Exception as e:
        printer(
            f"⚠️  RAG indexing skipped: could not import jarvis.rag ({e}). "
            f"Summary saved anyway."
        )
        return
    try:
        stats = add_session(cfg, session_dir, session_id)
    except RagDisabledError:
        return
    except RagIndexError as e:
        printer(
            f"⚠️  RAG indexing failed for {session_id}: {e}\n"
            f"   Summary is saved. To retry, run "
            f"`./jarvis-cli --reindex` (or `--reindex --rebuild` to start fresh)."
        )
        return
    except Exception as e:  # noqa: BLE001 — defensive: never fail summarize
        printer(
            f"⚠️  RAG indexing unexpectedly errored for {session_id}: {e}\n"
            f"   Summary is saved. Run `./jarvis-cli --reindex --rebuild` to recover."
        )
        return

    if stats.get("bootstrapped"):
        printer(
            f"📚 RAG index bootstrapped with {stats['added']} chunk(s) "
            f"from {session_id}."
        )
    elif stats.get("added"):
        msg = f"📚 RAG index updated: +{stats['added']} chunk(s)"
        if stats.get("skipped"):
            msg += f", {stats['skipped']} already present (re-summarize)"
        printer(msg + ".")
    elif stats.get("skipped"):
        printer(
            f"📚 RAG index unchanged: {stats['skipped']} chunk(s) already "
            f"indexed (re-summarize of {session_id})."
        )


def _gather_existing_topics(cfg: Config) -> list[str]:
    """Return the topic names already present in the Obsidian vault.

    The list is fed to the LLM in `existing_topics` so it can re-use
    them verbatim instead of inventing a near-duplicate (the difference
    between "AWS migration" and "Migration to AWS" is the difference
    between a useful knowledge graph and a useless one).

    Best-effort: silently returns ``[]`` when Obsidian export is
    disabled, the vault path is unset, the Topics dir does not exist
    yet, or anything raises. Summarize must keep working even if the
    user never touches Obsidian.

    Topic names are derived from filenames (``Topics/AWS migration.md``
    → ``AWS migration``) — same source of truth the exporter writes
    to, no need to read frontmatter.
    """
    if not cfg.export.obsidian.enabled:
        return []
    if not cfg.export.obsidian.vault_path:
        return []
    try:
        from jarvis.export_obsidian import resolve_paths
    except Exception:  # noqa: BLE001
        return []
    try:
        paths = resolve_paths(cfg)
    except Exception:  # noqa: BLE001 — invalid vault path
        return []
    topics_dir = paths.topics_dir
    if not topics_dir.is_dir():
        return []
    names: list[str] = []
    try:
        for entry in topics_dir.iterdir():
            if entry.is_file() and entry.suffix.lower() == ".md":
                names.append(entry.stem)
    except OSError:
        return []
    names.sort(key=str.casefold)
    # Hard cap: keep the system prompt short. 200 is a lot of topics
    # for a personal assistant but if the user really has more we
    # want to fail visibly (truncated, not silently dropped).
    return names[:200]


def _export_session_to_obsidian_if_enabled(
    cfg: Config,
    session_id: str,
    printer: Callable[[str], None],
) -> None:
    """Best-effort Obsidian export at the tail of a successful summarize.

    Gated on ``cfg.export.obsidian.auto_on_summarize`` (default
    ``False``) so users who don't use Obsidian see no behavior change.
    Failures here are emitted as warnings — they never fail the
    summarize: the summary itself is on disk and that's what matters.

    Mirrors the structure of `_index_session_for_rag()` so anyone
    debugging one is at home reading the other.
    """
    if not cfg.export.obsidian.enabled:
        return
    if not cfg.export.obsidian.auto_on_summarize:
        return
    try:
        from jarvis.export_obsidian import (
            ObsidianExportError,
            export_session_to_obsidian,
        )
    except Exception as e:  # noqa: BLE001 — defensive: never fail summarize
        printer(
            f"⚠️  Obsidian export skipped: could not import "
            f"jarvis.export_obsidian ({e}). Summary saved anyway."
        )
        return
    try:
        result = export_session_to_obsidian(cfg, session_id)
    except ObsidianExportError as e:
        printer(
            f"⚠️  Obsidian export failed for {session_id}: {e}\n"
            f"   Summary is saved. Retry with "
            f"`./jarvis-cli --export-obsidian {session_id}`."
        )
        return
    except FileNotFoundError as e:
        # Race: the session folder vanished between summarize and
        # export. Extremely rare in practice, but worth flagging.
        printer(
            f"⚠️  Obsidian export could not locate {session_id}: {e}. "
            f"Summary saved anyway."
        )
        return
    except Exception as e:  # noqa: BLE001
        printer(
            f"⚠️  Obsidian export unexpectedly errored for {session_id}: "
            f"{e}\n   Summary is saved."
        )
        return

    bits = [
        f"📓 Obsidian export: {result.meeting_path.name}",
    ]
    extras = []
    if result.people_created:
        extras.append(f"+{len(result.people_created)} People")
    if result.people_refreshed:
        extras.append(f"↻{len(result.people_refreshed)} People")
    if result.daily_created or result.daily_refreshed:
        verb = "+" if result.daily_created else "↻"
        extras.append(f"{verb} Daily")
    if result.topics_created:
        extras.append(f"+{len(result.topics_created)} Topics")
    if result.topics_refreshed:
        extras.append(f"↻{len(result.topics_refreshed)} Topics")
    if extras:
        bits.append("(" + ", ".join(extras) + ")")
    printer(" ".join(bits) + ".")


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _detect_language(metadata_path: Path) -> str | None:
    """Read `metadata.language` from the session JSON. Returns None if missing."""
    if not metadata_path.exists():
        return None
    try:
        data = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    md = (data.get("metadata") or {})
    lang = md.get("language")
    if not lang or str(lang).strip().lower() == "auto":
        return None
    # Normalize common ISO codes to descriptive names so the LLM gets a
    # clear signal in the prompt.
    canonical = {
        "en": "English",
        "es": "Spanish",
        "pt": "Portuguese",
        "fr": "French",
        "de": "German",
        "it": "Italian",
        "ja": "Japanese",
        "zh": "Chinese",
    }
    return canonical.get(str(lang).strip().lower(), str(lang))


def _sum_optional_costs(*costs: float | None) -> float | None:
    present = [c for c in costs if c is not None]
    if not present:
        return None
    return sum(present)


def _load_optional_text(path: Path) -> str:
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _load_existing_payload(session_dir: Path, session_id: str) -> _Payload:
    """Load existing summary structured artifacts without rewriting them."""
    decisions: list[_Decision] = []
    for item in _load_json_dict_list(session_dir / f"{session_id}.decisions.json"):
        try:
            decisions.append(_Decision.model_validate(item))
        except ValidationError:
            continue
    actions: list[_ActionItem] = []
    for item in _load_json_dict_list(session_dir / f"{session_id}.action_items.json"):
        try:
            actions.append(_ActionItem.model_validate(item))
        except ValidationError:
            continue
    topics = _load_json_string_list(session_dir / f"{session_id}.topics.json")
    return _Payload(decisions=decisions, action_items=actions, topics=topics)


def _load_json_dict_list(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _load_json_string_list(path: Path) -> list[str]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if text:
            out.append(text)
    return out


def _generate_architecture_brief(
    client: LLMClient,
    *,
    cfg: Config,
    language: str,
    transcript_md: str,
    summary_md: str,
    payload: _Payload,
    max_output_tokens: int,
    max_retries: int,
    printer: Callable[[str], None],
) -> tuple[str, _ArchitecturePayload, Response, int, list[str]]:
    """Run the architecture-focused second pass over a summarized session."""
    system_prompt = (
        cfg.summarize.architecture.system_prompt
        or DEFAULT_ARCHITECTURE_SYSTEM_PROMPT
    ).format(
        language=language,
        separator=JSON_SEPARATOR,
    )
    user_prompt = _ARCHITECTURE_USER_PROMPT_TEMPLATE.format(
        summary_md=summary_md,
        decisions_json=json.dumps(
            [d.model_dump() for d in payload.decisions],
            ensure_ascii=False,
            indent=2,
        ),
        actions_json=json.dumps(
            [a.model_dump() for a in payload.action_items],
            ensure_ascii=False,
            indent=2,
        ),
        topics_json=json.dumps(list(payload.topics), ensure_ascii=False, indent=2),
        transcript_md=transcript_md,
    )

    errors: list[str] = []
    prompt = user_prompt
    last_response: Response | None = None
    last_error: str | None = None

    for attempt in range(max_retries + 1):
        if attempt > 0:
            printer(
                f"   ↻ Retry {attempt}/{max_retries} after architecture schema error..."
            )
            prompt = (
                f"{user_prompt}\n\n"
                f"--- IMPORTANT ---\n"
                f"Your previous architecture response was invalid. "
                f"Error: {last_error}\n"
                f"Return ONLY the markdown architecture brief, then the "
                f"literal separator `{JSON_SEPARATOR}` on its own line, "
                f"then a single valid JSON object with the schema described "
                f"in the system prompt. Do NOT include anything else."
            )

        last_response = _complete_with_transient_backoff(
            client,
            prompt=prompt,
            system_prompt=system_prompt,
            max_output_tokens=max_output_tokens,
            printer=printer,
        )

        try:
            brief, arch_payload = _parse_architecture_response(last_response.text)
            return brief, arch_payload, last_response, attempt, errors
        except (SummarySchemaError, ValidationError) as e:
            last_error = str(e)[:400]
            errors.append(last_error)

    raise SummarySchemaError(
        f"LLM architecture response failed schema validation after "
        f"{max_retries + 1} attempt(s). Last error: {last_error}"
    )


def _read_existing_topic_synthesis(topic: str, topics_dir: Path) -> str:
    """Return the current synthesis prose of `Topics/<Topic>.md`, or "".

    Reads the text between the managed `synthesis` markers — the same
    block the Obsidian exporter maintains. Missing file or missing
    markers → "" (fresh synthesis will be written from scratch).
    """
    note = topics_dir / f"{topic}.md"
    try:
        text = note.read_text(encoding="utf-8")
    except OSError:
        return ""
    start = "<!-- jarvis:managed:start:synthesis -->"
    end = "<!-- jarvis:managed:end:synthesis -->"
    s = text.find(start)
    e = text.find(end, s + len(start)) if s != -1 else -1
    if s == -1 or e == -1:
        return ""
    body = text[s + len(start) : e].strip()
    # Drop the heading and surrounding whitespace the exporter writes.
    return body.removeprefix("## Synthesis").strip()


def _read_project_catalog(cfg: Config) -> list[tuple[str, str]]:
    """Read the Projects/ hub notes: `[(name, overview)]` per project.

    The overview text is whatever hand-written prose sits between the
    `# Title` line and the first managed marker — that's where the
    human describes what the project is. Missing vault/disabled
    Projects → empty list (the LLM prompt then has no catalog and
    assignments fall back to `default_project`).
    """
    try:
        from jarvis.export_obsidian import resolve_paths

        projects_dir = resolve_paths(cfg).projects_dir
    except Exception:  # noqa: BLE001 — catalog is optional input
        return []
    if str(projects_dir) in {"", "."} or not projects_dir.is_dir():
        return []
    catalog: list[tuple[str, str]] = []
    for p in sorted(projects_dir.glob("*.md")):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = re.search(r"(?m)^# (.+)$", text)
        if not m:
            continue
        name = m.group(1).strip()
        # Overview: between the H1 line and the first managed marker,
        # with the "(add description here)" placeholder filtered out.
        after_title = text[m.end():]
        first_marker = after_title.find("<!-- jarvis:managed:start:")
        overview = (after_title[:first_marker] if first_marker != -1
                    else after_title).strip()
        overview = re.sub(r"_\([^)]*\)_", "", overview).strip()
        if name and overview:
            catalog.append((name, overview[:600]))
    return catalog


def _warn_topic_duplicates(
    cfg: Config,
    topics: list[str],
    printer: Callable[[str], None],
) -> None:
    """Warn when a topic label is fuzzy-close to an existing one.

    Topic equality is casefolded EXACT match, so near-duplicates
    ("Order Line Items" vs "Order Line Item Management") silently
    fork the graph. This is only a warning — the reuse policy lives
    in the LLM prompt; a human decides if a fork is real.
    """
    import difflib

    try:
        from jarvis.export_obsidian import resolve_paths

        topics_dir = resolve_paths(cfg).topics_dir
        if str(topics_dir) in {"", "."} or not topics_dir.is_dir():
            return
        existing = [p.stem for p in topics_dir.glob("*.md")]
    except Exception:  # noqa: BLE001 — warning only, never fail
        return
    for t in topics:
        if t in existing:
            continue
        for e in existing:
            if difflib.SequenceMatcher(None, t.casefold(), e.casefold()).ratio() >= 0.85:
                printer(
                    f"⚠️  Topic '{t}' is very similar to existing '{e}' — "
                    f"consider reusing '{e}' verbatim (topics match "
                    f"case-insensitively and exactly)."
                )
                break


def _generate_topic_syntheses(
    client: LLMClient,
    *,
    cfg: Config,
    summary_md: str,
    payload: _Payload,
    max_output_tokens: int,
    max_retries: int,
    printer: Callable[[str], None],
) -> tuple[dict[str, str], dict[str, str]]:
    """Fold the new meeting's content into every touched topic's synthesis
    and classify each topic into a project.

    One LLM call per session: the prompt carries the meeting summary,
    decisions, each topic's current synthesis, and the project catalog
    (name + hand-written description). The model returns a JSON
    `{topics: {<name>: <prose>}, assignments: {<name>: <project>}}`
    mapping. Assignments are normalized against the catalog (unknown
    project names → `default_project`). Raises SummarySchemaError when
    the response never parses — callers run this best-effort.
    """
    system_prompt = (
        cfg.summarize.topic_synthesis.system_prompt
        or DEFAULT_TOPIC_SYNTHESIS_SYSTEM_PROMPT
    )

    from jarvis.export_obsidian import resolve_paths

    paths = resolve_paths(cfg)
    topics_dir = paths.topics_dir
    catalog = _read_project_catalog(cfg)

    topic_blocks = []
    for topic in payload.topics:
        existing = _read_existing_topic_synthesis(topic, topics_dir)
        topic_blocks.append(
            f"### {topic}\n{existing or '(no prior synthesis — write a fresh one)'}"
        )

    project_block = ""
    if catalog:
        project_block = (
            "PROJECTS (assign every topic to one of these, name VERBATIM):\n"
            + "\n".join(f"- {n}: {d}" for n, d in catalog)
            + "\n\n"
        )

    user_prompt = (
        "TOPICS DISCUSSED IN THIS MEETING:\n"
        f"{json.dumps(list(payload.topics), ensure_ascii=False)}\n\n"
        f"{project_block}"
        f"MEETING SUMMARY:\n{summary_md}\n\n"
        "MEETING DECISIONS:\n"
        f"{json.dumps([d.model_dump() for d in payload.decisions], ensure_ascii=False, indent=2)}\n\n"
        "TOPICS TO UPDATE (one JSON entry per topic, keyed exactly):\n"
        + "\n\n".join(topic_blocks)
    )

    errors: list[str] = []
    prompt = user_prompt
    last_error: str | None = None

    for attempt in range(max_retries + 1):
        if attempt > 0:
            printer(
                f"   ↻ Retry {attempt}/{max_retries} after topic-synthesis "
                f"schema error..."
            )
            prompt = (
                f"{user_prompt}\n\n--- IMPORTANT ---\nYour previous response "
                f"was invalid. Error: {last_error}\nReturn ONLY one JSON "
                f'object: {{"topics": {{"<Topic Name>": "<prose>"}}, '
                f'"assignments": {{"<Topic Name>": "<Project Name>"}}}}.'
            )

        response = _complete_with_transient_backoff(
            client,
            prompt=prompt,
            system_prompt=system_prompt,
            max_output_tokens=max_output_tokens,
            printer=printer,
        )

        try:
            raw = response.text.strip()
            if raw.startswith("```"):
                raw = raw.split("```")[1]
                if raw.startswith("json"):
                    raw = raw[4:]
            data = json.loads(raw)
            topics = data["topics"]
            if not isinstance(topics, dict):
                raise ValueError("`topics` must be an object")
            known = {n for n, _ in catalog}
            default = cfg.summarize.topic_synthesis.default_project
            raw_assignments = data.get("assignments") or {}
            if not isinstance(raw_assignments, dict):
                raise ValueError("`assignments` must be an object")
            assignments: dict[str, str] = {}
            for t in topics:
                given = str(raw_assignments.get(t) or "")
                assignments[str(t)] = given if given in known else default
            return (
                {str(k): str(v) for k, v in topics.items() if str(v).strip()},
                assignments,
            )
        except Exception as e:  # noqa: BLE001 — parse/shape errors drive retries
            last_error = str(e)[:400]
            errors.append(last_error)

    raise SummarySchemaError(
        f"LLM topic-synthesis response failed validation after "
        f"{max_retries + 1} attempt(s). Last error: {last_error}"
    )


def _generate_topic_syntheses_best_effort(
    client: LLMClient,
    *,
    session_id: str,
    cfg: Config,
    summary_md: str,
    payload: _Payload,
    max_output_tokens: int,
    printer: Callable[[str], None],
) -> tuple[dict[str, str], dict[str, str]] | None:
    """Run `_generate_topic_syntheses` best-effort; any failure → None.

    Mirrors the architecture pass: the synthesis is a secondary artifact
    and must never sink the (already generated and paid-for) summary.
    """
    if not payload.topics:
        return None
    try:
        printer(
            f"🧠 Synthesizing topics for {session_id}: "
            f"{', '.join(payload.topics)} ..."
        )
        return _generate_topic_syntheses(
            client,
            cfg=cfg,
            summary_md=summary_md,
            payload=payload,
            max_output_tokens=max_output_tokens,
            max_retries=cfg.summarize.max_retries,
            printer=printer,
        )
    except Exception as e:  # noqa: BLE001 — best-effort by design
        printer(
            f"⚠️  Topic synthesis failed (summary is unaffected): {e}"
        )
        return None


def _call_with_retries(
    client: LLMClient,
    *,
    system_prompt: str,
    user_prompt: str,
    max_output_tokens: int,
    max_retries: int,
    printer: Callable[[str], None],
) -> tuple[str, _Payload, Response, int, list[str]]:
    """Call the LLM up to `1 + max_retries` times until schema validates.

    Two failure modes drive retries here:

    1. **Schema mismatch**: the model returned text that doesn't parse
       as our `(narrative ---JSON--- payload)` contract. We retry with
       an amended prompt that explains the error, up to `max_retries`.

    2. **Transient provider overload** (`LLMTransientError`): HTTP 503
       / 502 / 504 / 529 — the provider is healthy but capacity-
       constrained on this model right now. We retry with exponential
       backoff (1s, 2s, 4s, 8s capped at 30s). These retries DO NOT
       consume `max_retries`, since the model never even got to
       produce content — they're network-layer hiccups, not schema
       bugs. We cap them separately at `_TRANSIENT_MAX_RETRIES`
       to avoid runaway loops when the provider is truly down.

    Returns `(summary_md, payload, last_response, retries_done, errors)`.
    `retries_done` counts only schema retries (kept stable for callers
    that surface a "retried N times" metric — transient retries are
    operationally invisible noise).

    Raises:
        SummarySchemaError: all schema attempts failed validation.
        LLMTransientError: provider stayed overloaded past the
            transient-retry cap. Surfaces with a clear "wait and retry"
            message so users don't think it's a billing issue.
        Any other LLMError subclass: non-transient provider error
            (propagates immediately).
    """
    errors: list[str] = []
    prompt = user_prompt
    last_response: Response | None = None
    last_error: str | None = None

    for attempt in range(max_retries + 1):
        if attempt > 0:
            printer(f"   ↻ Retry {attempt}/{max_retries} after schema error...")
            prompt = (
                f"{user_prompt}\n\n"
                f"--- IMPORTANT ---\n"
                f"Your previous response was invalid. Error: {last_error}\n"
                f"Return ONLY the narrative summary, then the literal "
                f"separator `{JSON_SEPARATOR}` on its own line, then a "
                f"single valid JSON object with the schema described in the "
                f"system prompt. Do NOT include anything else."
            )

        last_response = _complete_with_transient_backoff(
            client,
            prompt=prompt,
            system_prompt=system_prompt,
            max_output_tokens=max_output_tokens,
            printer=printer,
        )

        try:
            summary, payload = _parse_response(last_response.text)
            return summary, payload, last_response, attempt, errors
        except (SummarySchemaError, ValidationError) as e:
            last_error = str(e)[:400]
            errors.append(last_error)

    raise SummarySchemaError(
        f"LLM response failed schema validation after "
        f"{max_retries + 1} attempt(s). Last error: {last_error}"
    )


# How many transient-overload retries we accept before giving up. Six
# attempts with the backoff schedule (1+2+4+8+16+30) waits ~60 s total
# in the worst case before erroring out — long enough to ride out a
# typical Gemini "high demand" spike, short enough to not look hung.
_TRANSIENT_MAX_RETRIES = 6
_TRANSIENT_BASE_DELAY_S = 1.0
_TRANSIENT_MAX_DELAY_S = 30.0


def _complete_with_transient_backoff(
    client: LLMClient,
    *,
    prompt: str,
    system_prompt: str,
    max_output_tokens: int,
    printer: Callable[[str], None],
) -> Response:
    """Call `client.complete()` retrying transient 5xx with exp backoff.

    Wraps `LLMClient.complete()` so any retry-aware pipeline can use
    the same policy by calling this helper instead. Lives here rather
    than in the client because the retry policy is a *pipeline*
    decision (how aggressively to wait) — the client should classify
    errors, not decide how long to sleep.

    Backoff schedule: 1s, 2s, 4s, 8s, 16s, 30s (capped). This matches
    OpenAI's published guidance and Anthropic's recommended pattern.

    Non-transient errors propagate immediately so a config issue
    doesn't get hidden behind 30s of pointless retrying.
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

    # Out of transient retries — surface a friendly message that makes
    # clear this is provider capacity, NOT a billing issue.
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


def _parse_response(text: str) -> tuple[str, _Payload]:
    """Split `text` on `---JSON---` and parse the JSON tail with pydantic."""
    if JSON_SEPARATOR not in text:
        raise SummarySchemaError(
            f"Response missing the `{JSON_SEPARATOR}` separator line. "
            f"Got {len(text)} chars; first 200 chars: {text[:200]!r}"
        )
    summary, json_str = text.split(JSON_SEPARATOR, 1)
    summary = summary.strip()
    if not summary:
        raise SummarySchemaError("Narrative summary (before the separator) is empty.")

    # Strip optional ```json ... ``` fences in case the model insists.
    json_str = _CODE_FENCE_RE.sub("", json_str).strip()
    if not json_str:
        raise SummarySchemaError("JSON payload (after the separator) is empty.")

    try:
        raw = json.loads(json_str)
    except json.JSONDecodeError as e:
        raise SummarySchemaError(f"JSON decode error: {e}") from e

    if not isinstance(raw, dict):
        raise SummarySchemaError(
            f"JSON payload must be an object, got {type(raw).__name__}."
        )

    payload = _Payload.model_validate(raw)
    return summary, payload


def _parse_architecture_response(text: str) -> tuple[str, _ArchitecturePayload]:
    """Split an architecture brief response and validate its JSON tail."""
    if JSON_SEPARATOR not in text:
        raise SummarySchemaError(
            f"Architecture response missing the `{JSON_SEPARATOR}` separator line. "
            f"Got {len(text)} chars; first 200 chars: {text[:200]!r}"
        )
    brief, json_str = text.split(JSON_SEPARATOR, 1)
    brief = brief.strip()
    if not brief:
        raise SummarySchemaError(
            "Architecture brief (before the separator) is empty."
        )

    json_str = _CODE_FENCE_RE.sub("", json_str).strip()
    if not json_str:
        raise SummarySchemaError("Architecture JSON payload is empty.")

    try:
        raw = json.loads(json_str)
    except json.JSONDecodeError as e:
        raise SummarySchemaError(f"Architecture JSON decode error: {e}") from e

    if not isinstance(raw, dict):
        raise SummarySchemaError(
            f"Architecture JSON payload must be an object, got {type(raw).__name__}."
        )

    payload = _ArchitecturePayload.model_validate(raw)
    return brief, payload


def _architecture_payload_has_content(payload: _ArchitecturePayload) -> bool:
    return any(
        (
            payload.architecture_topics,
            payload.architecture_decisions,
            payload.architecture_tasks,
            payload.risks,
            payload.open_questions,
        )
    )


def _write_outputs(
    session_dir: Path,
    session_id: str,
    summary_md: str,
    payload: _Payload,
    metrics: SummaryMetrics,
    transcript_hash: str,
    *,
    architecture_md: str = "",
    architecture_payload: _ArchitecturePayload | None = None,
    topic_syntheses: tuple[dict[str, str], dict[str, str]] | None = None,
) -> dict[str, Path]:
    """Persist all derived files atomically (write to tmp + rename)."""
    base = session_dir / session_id

    summary_path = base.with_name(f"{session_id}.summary.md")
    decisions_path = base.with_name(f"{session_id}.decisions.json")
    actions_path = base.with_name(f"{session_id}.action_items.json")
    topics_path = base.with_name(f"{session_id}.topics.json")
    metrics_path = base.with_name(f"{session_id}.summary.metrics.json")
    hash_path = base.with_name(f"{session_id}.summary.hash")

    _atomic_write_text(summary_path, summary_md.rstrip() + "\n")
    _atomic_write_text(
        decisions_path,
        json.dumps(
            [d.model_dump() for d in payload.decisions],
            indent=2,
            ensure_ascii=False,
        ) + "\n",
    )
    _atomic_write_text(
        actions_path,
        json.dumps(
            [a.model_dump() for a in payload.action_items],
            indent=2,
            ensure_ascii=False,
        ) + "\n",
    )
    # Topics are persisted as a JSON list of strings (e.g.
    # ["AWS migration", "Q3 roadmap"]). Kept in a sibling file rather
    # than the metadata JSON so older sessions are easy to backfill
    # with `--re-summarize` without rewriting unrelated metadata.
    _atomic_write_text(
        topics_path,
        json.dumps(list(payload.topics), indent=2, ensure_ascii=False) + "\n",
    )
    if architecture_payload is not None:
        architecture_outputs = _write_architecture_outputs(
            session_dir,
            session_id,
            architecture_md,
            architecture_payload,
        )
    else:
        architecture_outputs = {}
    topic_synthesis_outputs: dict[str, Path] = {}
    if topic_syntheses:
        syntheses, assignments = topic_syntheses
        topic_synthesis_path = base.with_name(
            f"{session_id}.topic_synthesis.json"
        )
        _atomic_write_text(
            topic_synthesis_path,
            json.dumps(
                {"topics": syntheses, "assignments": assignments},
                indent=2,
                ensure_ascii=False,
            ) + "\n",
        )
        topic_synthesis_outputs = {"topic_synthesis": topic_synthesis_path}
    _atomic_write_text(
        metrics_path,
        json.dumps(asdict(metrics), indent=2, ensure_ascii=False) + "\n",
    )
    _atomic_write_text(hash_path, transcript_hash + "\n")

    return {
        "summary": summary_path,
        "decisions": decisions_path,
        "action_items": actions_path,
        "topics": topics_path,
        **architecture_outputs,
        **topic_synthesis_outputs,
        "metrics": metrics_path,
        "hash": hash_path,
    }


def _write_architecture_outputs(
    session_dir: Path,
    session_id: str,
    architecture_md: str,
    architecture_payload: _ArchitecturePayload,
) -> dict[str, Path]:
    base = session_dir / session_id
    architecture_md_path = base.with_name(f"{session_id}.architecture.md")
    architecture_json_path = base.with_name(f"{session_id}.architecture.json")

    _atomic_write_text(architecture_md_path, architecture_md.rstrip() + "\n")
    _atomic_write_text(
        architecture_json_path,
        json.dumps(
            architecture_payload.model_dump(),
            indent=2,
            ensure_ascii=False,
        ) + "\n",
    )
    return {
        "architecture": architecture_md_path,
        "architecture_json": architecture_json_path,
    }


def _remove_architecture_outputs(session_dir: Path, session_id: str) -> None:
    base = session_dir / session_id
    for path in (
        base.with_name(f"{session_id}.architecture.md"),
        base.with_name(f"{session_id}.architecture.json"),
    ):
        try:
            path.unlink()
        except FileNotFoundError:
            continue


def _atomic_write_text(path: Path, content: str) -> None:
    """Best-effort atomic write via a sibling tmp file + rename."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


__all__ = [
    "DEFAULT_ARCHITECTURE_SYSTEM_PROMPT",
    "DEFAULT_SYSTEM_PROMPT",
    "JSON_SEPARATOR",
    "SummarizeError",
    "ArchitectureResult",
    "SummaryMetrics",
    "SummaryResult",
    "SummarySchemaError",
    "summarize_architecture_session",
    "summarize_session",
]
