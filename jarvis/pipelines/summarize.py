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
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from ..config import Config
from ..llm import (
    LLMClient,
    LLMError,
    Response,
    make_client,
)
from ..skills import load_skill
from ..storage import _date_from_session_id, resolve_session_dir
from .architecture import (
    DEFAULT_ARCHITECTURE_SYSTEM_PROMPT,
    ArchitectureResult,
    _ArchitecturePayload,
    summarize_architecture_session,
)
from .architecture import (
    architecture_payload_has_content as _architecture_payload_has_content,
)
from .architecture import (
    generate_architecture_brief as _generate_architecture_brief,
)
from .architecture import (
    remove_architecture_outputs as _remove_architecture_outputs,
)
from .architecture import (
    write_architecture_outputs as _write_architecture_outputs,
)
from .retries import complete_with_transient_backoff as _complete_with_transient_backoff
from .task_fields import _TaskFields
from .topic_synthesis import (
    generate_topic_syntheses_best_effort as _generate_topic_syntheses_best_effort,
)
from .topic_synthesis import (
    warn_topic_duplicates as _warn_topic_duplicates,
)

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


class _ActionItem(_TaskFields):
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


class SummarizeError(Exception):
    """Pipeline-level error (input missing, transcript too long, etc.)."""


class SummarySchemaError(SummarizeError):
    """LLM returned a response that does not match the expected schema."""


# ---------------------------------------------------------------------------
# Default prompts
# ---------------------------------------------------------------------------


# User notes for a session, written from the web panel.
NOTES_SUFFIX = ".notes.md"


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
      "source_speaker": "Speaker who proposed the action OR null",
      "owed_to": "Speaker the result is delivered to OR null",
      "due_date": "YYYY-MM-DD resolved against the meeting date OR null",
      "effort": "quick OR normal",
      "initiative": "One name copied from ACTIVE INITIATIVES OR null"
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

ACTION ITEM FIELDS:
- The meeting date is {meeting_date}. "due_date" is an absolute ISO date
  (YYYY-MM-DD) resolved against it ("Friday" → the next Friday on or after
  the meeting date). If no date was said, use null. Never write relative
  text in "due_date"; free text still goes in "due".
- "owed_to": who receives the result (who asked for it or is waiting on
  it), exactly as labelled in the transcript, OR null.
- "effort": "quick" when it takes 10 minutes or less (send an email,
  request access, share a link, open a PR); otherwise "normal".
- "initiative": copy a name verbatim from ACTIVE INITIATIVES when the
  task clearly belongs to it; otherwise null.

ACTIVE INITIATIVES (one per line):
{active_initiatives}

USER NOTES AND BOOKMARKS:
- A "USER NOTES" block, when present, is what the user wrote about this meeting. It shows what mattered to them: cover every point in it, and use the transcript for the details. Do not quote the notes as if someone said them.
- A "### Heading" in the notes marks a topic to keep no matter what. **Bold**, _italic_ and <u>underline</u> are emphasis; ~~strikethrough~~ means the user dropped that point.
- Bookmarks in the transcript's "Bookmarks" section are moments the user marked live: give them the same weight as notes.
- Notes and transcript can both contain errors (human and speech recognition). Use both, but never add a fact that appears in neither.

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
    # The user's own notes (written in the web panel) ride with the
    # transcript, so editing them also invalidates the idempotency hash.
    notes_path = session_dir / f"{session_id}{NOTES_SUFFIX}"
    notes = notes_path.read_text(encoding="utf-8").strip() if notes_path.exists() else ""
    if notes:
        transcript_md = (
            "USER NOTES (written by the user, not part of the transcript):\n\n"
            f"{notes}\n\n---\n\n{transcript_md}"
        )
    from .workstream import workstream_instructions

    ws_name, ws_rules = workstream_instructions(cfg, session_dir, session_id)
    ws_block = (
        f"\n\nINSTRUCTIONS FOR THIS RECURRING MEETING (workstream \"{ws_name}\", "
        f"written by the user; they refine the rules above but never change the output format):\n"
        f"{ws_rules}\n"
        if ws_rules else ""
    )
    transcript_hash = hashlib.sha256((transcript_md + ws_block).encode("utf-8")).hexdigest()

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

    meeting_date = _date_from_session_id(session_id) or date.today().isoformat()
    active_initiatives = _gather_active_initiatives(cfg)
    active_initiatives_block = (
        "\n".join(f"- {n}" for n in active_initiatives) if active_initiatives else "(none)"
    )

    skill = load_skill("summarize", fallback_prompt=DEFAULT_SYSTEM_PROMPT)
    if cfg.summarize.system_prompt:
        system_prompt = cfg.summarize.system_prompt.format(
            language=language,
            separator=JSON_SEPARATOR,
            existing_topics=existing_topics_block,
            meeting_date=meeting_date,
            active_initiatives=active_initiatives_block,
        )
    else:
        system_prompt = skill.render_system(
            language=language,
            separator=JSON_SEPARATOR,
            existing_topics=existing_topics_block,
            meeting_date=meeting_date,
            active_initiatives=active_initiatives_block,
        )
    if ws_block:
        printer(f"   ↳ Using the summary instructions of workstream {ws_name}")
    system_prompt += ws_block
    user_prompt = skill.render_user(transcript_md=transcript_md) or _USER_PROMPT_TEMPLATE.format(
        transcript_md=transcript_md
    )

    summary_md, payload, response, retries, schema_errors = _call_with_retries(
        client,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        max_output_tokens=max_out,
        max_retries=cfg.summarize.max_retries,
        printer=printer,
    )

    _drop_unknown_initiatives(payload.action_items, active_initiatives)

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
        # summary, mirroring how the Obsidian export degrades.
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
                    meeting_date=meeting_date,
                    active_initiatives=active_initiatives_block,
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
                _drop_unknown_initiatives(
                    architecture_payload.architecture_tasks, active_initiatives
                )
                if not _architecture_payload_has_content(architecture_payload):
                    _remove_architecture_outputs(session_dir, session_id)
                    architecture_md = ""
                    architecture_payload = None
                    printer(
                        f"   • architecture: skipped for {session_id} "
                        f"(no architecture-relevant content detected)"
                    )

    _warn_topic_duplicates(cfg, list(payload.topics), printer)
    topic_syntheses: tuple[dict[str, str], dict[str, str], dict[str, dict]] | None = None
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
            meeting_ref=_meeting_note_stem(session_dir, session_id),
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

    from .workstream import assign_workstream_best_effort

    assign_workstream_best_effort(cfg, session_dir, session_id, summary_md, client, printer)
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


def _meeting_note_stem(session_dir: Path, session_id: str) -> str:
    """Name of this session's Obsidian meeting note, for exact wikilinks."""
    from jarvis.export_obsidian import _load_session_inputs, _meeting_filename

    return Path(_meeting_filename(_load_session_inputs(session_dir, session_id))).stem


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


def _gather_active_initiatives(cfg: Config) -> list[str]:
    """Active initiative names from the vault, or [] (never fails)."""
    if not cfg.export.obsidian.enabled or not cfg.export.obsidian.vault_path:
        return []
    try:
        from jarvis.export_obsidian import resolve_paths
        from jarvis.obsidian.index import read_active_initiatives

        return read_active_initiatives(resolve_paths(cfg))
    except Exception:  # noqa: BLE001 — invalid vault path
        return []


def _drop_unknown_initiatives(items: list[Any], known: list[str]) -> None:
    """An `initiative` the LLM did not copy from the list becomes None."""
    for item in items:
        if item.initiative not in known:
            item.initiative = None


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
    topic_syntheses: tuple[dict[str, str], dict[str, str], dict[str, dict]] | None = None,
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
        syntheses, assignments, topic_state = topic_syntheses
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
        if topic_state:
            topic_state_path = base.with_name(f"{session_id}.topic_state.json")
            _atomic_write_text(
                topic_state_path,
                json.dumps(topic_state, indent=2, ensure_ascii=False) + "\n",
            )
            topic_synthesis_outputs["topic_state"] = topic_state_path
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
