"""Architecture-focused second-pass review pipeline (§7.3).

Analyzes meeting transcripts for software architecture decisions,
trade-offs, risks, architecture tasks, and open questions.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, ValidationError

from ..config import Config
from ..llm import LLMClient, Response, make_client
from ..skills import load_skill
from ..storage import _date_from_session_id, resolve_session_dir
from .retries import complete_with_transient_backoff
from .task_fields import _TaskFields

if TYPE_CHECKING:
    from .summarize import _Payload

logger = logging.getLogger(__name__)

JSON_SEPARATOR = "---JSON---"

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

{
  "architecture_topics": [
    {
      "id": "at1",
      "title": "Short architecture topic title (in {language})",
      "summary": "Why this is architecturally relevant (in {language})",
      "evidence": "explicit OR inferred",
      "source_ts": "Timestamp HH:MM:SS OR null"
    }
  ],
  "architecture_decisions": [
    {
      "id": "ad1",
      "text": "Decision made or decision candidate (in {language})",
      "status": "decided OR proposed OR pending",
      "evidence": "explicit OR inferred",
      "rationale": "Context or trade-off behind it (in {language}) OR null",
      "owner": "Speaker name OR null",
      "source_ts": "Timestamp HH:MM:SS OR null"
    }
  ],
  "architecture_tasks": [
    {
      "id": "aa1",
      "task": "Concrete task for the architect or architecture track (in {language})",
      "priority": "high OR medium OR low",
      "rationale": "Why this task matters (in {language})",
      "evidence": "explicit OR inferred",
      "owner": "Speaker name OR null",
      "due": "Explicit due date if mentioned OR null",
      "source_ts": "Timestamp HH:MM:SS OR null",
      "source_speaker": "Speaker who asked for the task OR null",
      "owed_to": "Speaker the result is delivered to OR null",
      "due_date": "YYYY-MM-DD resolved against the meeting date OR null",
      "effort": "quick OR normal",
      "initiative": "One name copied from ACTIVE INITIATIVES OR null"
    }
  ],
  "risks": [
    {
      "id": "ar1",
      "risk": "Architecture risk, constraint, or technical debt (in {language})",
      "impact": "Expected impact if ignored (in {language})",
      "mitigation": "Potential mitigation (in {language}) OR null",
      "evidence": "explicit OR inferred",
      "source_ts": "Timestamp HH:MM:SS OR null"
    }
  ],
  "open_questions": [
    {
      "id": "aq1",
      "question": "Question the architect should resolve (in {language})",
      "why_it_matters": "Why it affects architecture or delivery (in {language})",
      "evidence": "explicit OR inferred",
      "source_ts": "Timestamp HH:MM:SS OR null"
    }
  ]
}

RULES:
- The markdown brief AND JSON values must be in {language}.
- If a category has no relevant items, return an empty list for it.
- If there is no meaningful architecture-relevant content, return empty lists
  for EVERY category. A short markdown note saying no architecture content was
  detected is acceptable before the separator.
- Use sequential ids with prefixes: at, ad, aa, ar, aq.
- Do NOT wrap the JSON in ```code fences```.
- Do NOT add text after the JSON object.
- Architecture tasks: the meeting date is {meeting_date}. "due_date" is an
  absolute YYYY-MM-DD resolved against it, or null (never relative text).
  "effort" is "quick" for 10 minutes or less, else "normal". "initiative"
  is copied verbatim from ACTIVE INITIATIVES, or null.

ACTIVE INITIATIVES (one per line):
{active_initiatives}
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


class _ArchitectureTask(_TaskFields):
    id: str
    task: str
    priority: Literal["high", "medium", "low"]
    rationale: str
    evidence: Literal["explicit", "inferred"]
    owner: str | None = None
    due: str | None = None
    source_ts: str | None = None
    source_speaker: str | None = None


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


@dataclass
class ArchitectureResult:
    architecture_md: str
    architecture: dict[str, Any]
    outputs: dict[str, Path]
    response: Response
    retries: int = 0
    schema_errors: list[str] = field(default_factory=list)
    skipped: bool = False


def parse_architecture_response(text: str) -> tuple[str, _ArchitecturePayload]:
    """Split an architecture brief response and validate its JSON tail."""
    from .summarize import _CODE_FENCE_RE, SummarySchemaError

    if JSON_SEPARATOR not in text:
        raise SummarySchemaError(
            f"Architecture response missing the `{JSON_SEPARATOR}` separator line. "
            f"Got {len(text)} chars; first 200 chars: {text[:200]!r}"
        )
    brief, json_str = text.split(JSON_SEPARATOR, 1)
    brief = brief.strip()
    if not brief:
        raise SummarySchemaError("Architecture brief (before the separator) is empty.")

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


def architecture_payload_has_content(payload: _ArchitecturePayload) -> bool:
    return any(
        (
            payload.architecture_topics,
            payload.architecture_decisions,
            payload.architecture_tasks,
            payload.risks,
            payload.open_questions,
        )
    )


def generate_architecture_brief(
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
    meeting_date: str = "",
    active_initiatives: str = "(none)",
) -> tuple[str, _ArchitecturePayload, Response, int, list[str]]:
    """Run the architecture-focused second pass over a summarized session."""
    from .summarize import SummarySchemaError

    arch_skill = load_skill("architecture", fallback_prompt=DEFAULT_ARCHITECTURE_SYSTEM_PROMPT)
    if cfg.summarize.architecture.system_prompt:
        system_prompt = cfg.summarize.architecture.system_prompt.format(
            language=language,
            separator=JSON_SEPARATOR,
            meeting_date=meeting_date or date.today().isoformat(),
            active_initiatives=active_initiatives,
        )
    else:
        system_prompt = arch_skill.render_system(
            language=language,
            separator=JSON_SEPARATOR,
            meeting_date=meeting_date or date.today().isoformat(),
            active_initiatives=active_initiatives,
        )
    user_prompt = arch_skill.render_user(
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
    ) or _ARCHITECTURE_USER_PROMPT_TEMPLATE.format(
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

        last_response = complete_with_transient_backoff(
            client,
            prompt=prompt,
            system_prompt=system_prompt,
            max_output_tokens=max_output_tokens,
            printer=printer,
        )

        try:
            brief, arch_payload = parse_architecture_response(last_response.text)
            return brief, arch_payload, last_response, attempt, errors
        except (SummarySchemaError, ValidationError) as e:
            last_error = str(e)[:400]
            errors.append(last_error)

    raise SummarySchemaError(
        f"LLM architecture response failed schema validation after "
        f"{max_retries + 1} attempt(s). Last error: {last_error}"
    )


def write_architecture_outputs(
    session_dir: Path,
    session_id: str,
    architecture_md: str,
    architecture_payload: _ArchitecturePayload,
) -> dict[str, Path]:
    from .summarize import _atomic_write_text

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
        )
        + "\n",
    )
    return {
        "architecture": architecture_md_path,
        "architecture_json": architecture_json_path,
    }


def remove_architecture_outputs(session_dir: Path, session_id: str) -> None:
    base = session_dir / session_id
    for name in (
        f"{session_id}.architecture.md",
        f"{session_id}.architecture.json",
    ):
        path = base.with_name(name)
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def summarize_architecture_session(
    cfg: Config,
    session_id: str,
    *,
    client: LLMClient | None = None,
    printer: Callable[[str], None] = print,
) -> ArchitectureResult:
    """Generate only `<session>.architecture.md/json` for an existing session."""
    from .summarize import (
        SummarizeError,
        _detect_language,
        _load_existing_payload,
        _load_optional_text,
    )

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
        generate_architecture_brief(
            client,
            meeting_date=_date_from_session_id(session_id),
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

    if not architecture_payload_has_content(architecture_payload):
        remove_architecture_outputs(session_dir, session_id)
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

    outputs = write_architecture_outputs(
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
