"""Post-session summarize pipeline (§5.18).

Takes an existing session's `.md` transcript + `.json` metadata, sends
them through the configured `LLMClient`, validates the response against
a JSON schema, and writes back to the same session folder:

    <session>.summary.md             ← flowing narrative (200-400 words)
    <session>.decisions.json         ← [{id, text, owner, context, source_ts}]
    <session>.action_items.json      ← [{id, task, assignee, due, source_ts, source_speaker}]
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
from typing import Any, Callable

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
- Speaker names should match those used in the transcript (e.g. SPEAKER_01, or real names if mapped).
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

    metrics = SummaryMetrics(
        provider=cfg.llm.provider,
        model=response.model,
        input_tokens=response.input_tokens,
        output_tokens=response.output_tokens,
        cache_read_tokens=response.cache_read_tokens,
        cache_creation_tokens=response.cache_creation_tokens,
        cost_usd=response.cost_usd,
        latency_ms=response.latency_ms,
        retries=retries,
        schema_errors=schema_errors,
        transcript_chars=len(transcript_md),
        transcript_sha256=transcript_hash,
        timestamp=time.time(),
    )

    outputs = _write_outputs(
        session_dir, session_id, summary_md, payload, metrics, transcript_hash
    )

    printer(
        f"✓ Summary written for {session_id}: "
        f"{response.input_tokens} in / {response.output_tokens} out, "
        f"{response.latency_ms:.0f} ms"
        + (f", ${response.cost_usd:.4f}" if response.cost_usd else "")
        + (f", {retries} retry/ies" if retries else "")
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


def _write_outputs(
    session_dir: Path,
    session_id: str,
    summary_md: str,
    payload: _Payload,
    metrics: SummaryMetrics,
    transcript_hash: str,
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
        "metrics": metrics_path,
        "hash": hash_path,
    }


def _atomic_write_text(path: Path, content: str) -> None:
    """Best-effort atomic write via a sibling tmp file + rename."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


__all__ = [
    "DEFAULT_SYSTEM_PROMPT",
    "JSON_SEPARATOR",
    "SummarizeError",
    "SummaryMetrics",
    "SummaryResult",
    "SummarySchemaError",
    "summarize_session",
]
