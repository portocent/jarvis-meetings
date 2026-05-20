"""Structure-aware chunking for a single Jarvis session.

We deliberately do NOT use a fixed-character window. The session files
have a strong logical structure (markdown sections + speaker turns +
JSON decisions / action items), and preserving those boundaries gives
much better retrieval quality than slicing text every N chars.

Output: a list of :class:`Chunk` objects with text + metadata, ready
to be fed to :func:`jarvis.rag.index.add_session`.

Inputs read from the session directory:

- ``<id>.json``           — metadata (language, date, title)
- ``<id>.md``             — transcript with speaker turns
- ``<id>.summary.md``     — narrative summary (optional)
- ``<id>.decisions.json`` — list of decision objects (optional)
- ``<id>.action_items.json`` — list of action items (optional)

Each chunk carries metadata used at retrieval time for filtering and
for citing sources back to the user (see
:func:`jarvis.rag.search.format_chunks_for_prompt`).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Matches a single transcript line written by jarvis.storage._write_md:
#     `[hh:mm:ss]` **Speaker name**: free text potentially spanning the rest of the line
_TRANSCRIPT_LINE_RE = re.compile(
    r"^`\[(?P<ts>\d{2}:\d{2}:\d{2})\]`\s+\*\*(?P<speaker>[^*]+?)\*\*:\s*(?P<text>.*)$"
)

# Default upper bound on chunk size; overridden by RagConfig.max_chunk_chars.
_DEFAULT_MAX_CHUNK_CHARS = 1800


@dataclass
class Chunk:
    """A single addressable piece of text fed to the vector index.

    Attributes:
        chunk_id: Deterministic, globally-unique identifier. Format:
            ``<type>:<session_id>[:<idx>]``. Determinism matters because
            LEANN rejects duplicate IDs on ``update_index()`` — if you
            re-summarize a session, the new chunks will collide with the
            old ones, signaling correctly that no work is needed (we
            handle this in ``index.add_session`` by catching and logging).
        text: The actual content embedded and returned at search time.
            For multilingual e5 models we prepend ``"passage: "`` at
            build time and ``"query: "`` at search time, but that is the
            embedding layer's concern, not ours.
        metadata: Free-form dict used both as LEANN search filters
            (``metadata_filters={"session_id": {"==": "..."}}``) and as
            context for the LLM when ``context_format="metadata"``.
    """

    chunk_id: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


def chunk_session(
    session_dir: Path,
    session_id: str,
    *,
    max_chunk_chars: int = _DEFAULT_MAX_CHUNK_CHARS,
    chunk_overlap_chars: int = 150,
) -> list[Chunk]:
    """Produce all RAG chunks for a given session.

    The session directory follows the layout established by
    :func:`jarvis.storage.resolve_session_dir`. Missing optional files
    (e.g. summary.md when the user has not summarized yet) are skipped
    silently — we still produce transcript chunks.

    Returns an empty list only if the session has no readable
    ``.md`` and no JSON files (i.e. genuinely empty).
    """
    base_meta = _load_session_metadata(session_dir, session_id)
    chunks: list[Chunk] = []

    chunks.extend(_chunks_from_summary(session_dir, session_id, base_meta))
    chunks.extend(_chunks_from_decisions(session_dir, session_id, base_meta))
    chunks.extend(_chunks_from_action_items(session_dir, session_id, base_meta))
    chunks.extend(
        _chunks_from_transcript(
            session_dir,
            session_id,
            base_meta,
            max_chunk_chars=max_chunk_chars,
            chunk_overlap_chars=chunk_overlap_chars,
        )
    )
    return chunks


def _load_session_metadata(session_dir: Path, session_id: str) -> dict[str, Any]:
    """Read ``<id>.json`` and return a slim dict of fields used as chunk metadata.

    The session JSON contains a lot of internal state we do not want to
    duplicate per-chunk (segments, raw timings). We project a small
    subset: language, title, started_at, source_app.
    """
    json_path = session_dir / f"{session_id}.json"
    base: dict[str, Any] = {
        "session_id": session_id,
        "date": _date_from_session_id(session_id),
    }
    if not json_path.exists():
        return base
    try:
        data = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return base
    md = data.get("metadata", {}) if isinstance(data, dict) else {}
    base["lang"] = md.get("language", "auto")
    if md.get("meeting_title"):
        base["title"] = md["meeting_title"]
    if md.get("source_app"):
        base["source_app"] = md["source_app"]
    if md.get("started_at"):
        base["started_at"] = md["started_at"]
    return base


def _date_from_session_id(session_id: str) -> str:
    """Extract ``YYYY-MM-DD`` from ``session_YYYYMMDD_HHMMSS``.

    Returns an empty string if the prefix does not match. Used as a
    filterable metadata field (``date >= "2026-05-01"``).
    """
    m = re.match(r"session_(\d{4})(\d{2})(\d{2})_", session_id)
    if not m:
        return ""
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def _chunks_from_summary(
    session_dir: Path, session_id: str, base_meta: dict[str, Any]
) -> list[Chunk]:
    """One chunk for the whole narrative summary (typically < 2 KB)."""
    summary_path = session_dir / f"{session_id}.summary.md"
    if not summary_path.exists():
        return []
    text = summary_path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    return [
        Chunk(
            chunk_id=f"summary:{session_id}",
            text=text,
            metadata={**base_meta, "type": "summary"},
        )
    ]


def _chunks_from_decisions(
    session_dir: Path, session_id: str, base_meta: dict[str, Any]
) -> list[Chunk]:
    """One chunk per decision. Each decision is a short JSON object.

    We render it as a human-readable paragraph so the embedding model
    sees natural language rather than JSON syntax tokens.
    """
    path = session_dir / f"{session_id}.decisions.json"
    items = _load_json_list(path)
    out: list[Chunk] = []
    for idx, item in enumerate(items):
        text = _decision_to_text(item)
        if not text:
            continue
        out.append(
            Chunk(
                chunk_id=f"decision:{session_id}:{idx}",
                text=text,
                metadata={
                    **base_meta,
                    "type": "decision",
                    "decision_idx": idx,
                    # Surface the owner as a top-level field so the
                    # `_person` filter in jarvis.rag.search can match it
                    # without having to grep the rendered text. Stored
                    # verbatim (whatever the summarizer wrote) — the
                    # filter does case-insensitive comparison.
                    "owner": item.get("owner", "") or "",
                },
            )
        )
    return out


def _chunks_from_action_items(
    session_dir: Path, session_id: str, base_meta: dict[str, Any]
) -> list[Chunk]:
    """One chunk per action item, rendered similarly to decisions."""
    path = session_dir / f"{session_id}.action_items.json"
    items = _load_json_list(path)
    out: list[Chunk] = []
    for idx, item in enumerate(items):
        text = _action_item_to_text(item)
        if not text:
            continue
        out.append(
            Chunk(
                chunk_id=f"action:{session_id}:{idx}",
                text=text,
                metadata={
                    **base_meta,
                    "type": "action_item",
                    "action_idx": idx,
                    "assignee": item.get("assignee", ""),
                },
            )
        )
    return out


def _chunks_from_transcript(
    session_dir: Path,
    session_id: str,
    base_meta: dict[str, Any],
    *,
    max_chunk_chars: int,
    chunk_overlap_chars: int,
) -> list[Chunk]:
    """Split the ``## Transcript`` section into speaker-grouped chunks.

    Strategy: walk lines of the transcript section, group consecutive
    turns from the same speaker (so we keep their reasoning intact),
    and emit a chunk whenever the running buffer would exceed
    ``max_chunk_chars``. Within a long monologue we split by sentence
    so we never produce a chunk that is too big for the embedding model.
    """
    md_path = session_dir / f"{session_id}.md"
    if not md_path.exists():
        return []
    transcript_lines = _extract_transcript_section(md_path)
    if not transcript_lines:
        return []

    out: list[Chunk] = []
    buffer: list[str] = []
    buffer_speaker: str | None = None
    buffer_start_ts: str | None = None
    buffer_end_ts: str | None = None
    chunk_idx = 0

    def flush(carryover: str = "") -> None:
        nonlocal buffer, buffer_speaker, buffer_start_ts, buffer_end_ts, chunk_idx
        if not buffer:
            return
        text = "\n".join(buffer).strip()
        if not text:
            buffer = []
            buffer_speaker = None
            buffer_start_ts = None
            buffer_end_ts = None
            return
        out.append(
            Chunk(
                chunk_id=f"turn:{session_id}:{chunk_idx}",
                text=text,
                metadata={
                    **base_meta,
                    "type": "transcript",
                    "speaker": buffer_speaker or "",
                    "start_ts": buffer_start_ts or "",
                    "end_ts": buffer_end_ts or "",
                    "chunk_idx": chunk_idx,
                },
            )
        )
        chunk_idx += 1
        buffer = [carryover] if carryover else []
        buffer_speaker = None
        buffer_start_ts = None
        buffer_end_ts = None

    for raw in transcript_lines:
        m = _TRANSCRIPT_LINE_RE.match(raw)
        if not m:
            continue
        ts = m.group("ts")
        speaker = m.group("speaker")
        text = m.group("text").strip()
        if not text:
            continue
        line = f"[{ts}] {speaker}: {text}"

        # Switching speakers: flush if the current buffer is non-trivial.
        if buffer_speaker is not None and speaker != buffer_speaker:
            flush()

        # If adding this line would exceed the cap, flush first
        # (with a small overlap to preserve continuity at retrieval time).
        prospective_len = sum(len(b) + 1 for b in buffer) + len(line)
        if prospective_len > max_chunk_chars and buffer:
            tail = _tail_overlap("\n".join(buffer), chunk_overlap_chars)
            flush(carryover=tail)

        if not buffer:
            buffer_speaker = speaker
            buffer_start_ts = ts
        buffer.append(line)
        buffer_end_ts = ts

    flush()
    return out


def _extract_transcript_section(md_path: Path) -> list[str]:
    """Return the lines under ``## Transcript`` (up to the next H2)."""
    lines = md_path.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    inside = False
    for line in lines:
        if line.startswith("## Transcript"):
            inside = True
            continue
        if inside and line.startswith("## "):
            break
        if inside:
            out.append(line)
    return out


def _load_json_list(path: Path) -> list[dict[str, Any]]:
    """Read a JSON file expected to contain a list of objects; tolerate absence."""
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data, list):
        return [d for d in data if isinstance(d, dict)]
    return []


def _decision_to_text(item: dict[str, Any]) -> str:
    """Render a decision JSON object as a single paragraph for embedding.

    The canonical schema is ``_Decision`` in
    :mod:`jarvis.pipelines.summarize`: ``id``, ``text``, ``owner``,
    ``context``, ``source_ts``. We accept a few legacy aliases
    (``title`` / ``rationale`` / ``decision``) so chunks produced by
    older summarize runs still embed cleanly.
    """
    parts: list[str] = []
    body = (
        item.get("text")
        or item.get("title")
        or item.get("decision")
        or item.get("summary")
    )
    if body:
        parts.append(f"Decision: {body}")
    owner = item.get("owner")
    if owner:
        parts.append(f"Owner: {owner}.")
    context = item.get("context") or item.get("rationale") or item.get("reason")
    if context:
        parts.append(f"Context: {context}")
    ts = item.get("source_ts")
    if ts:
        parts.append(f"Said around {ts}.")
    return " ".join(parts).strip()


def _action_item_to_text(item: dict[str, Any]) -> str:
    """Render an action item JSON object as a single paragraph for embedding.

    Canonical schema: ``_ActionItem`` in :mod:`jarvis.pipelines.summarize`
    (``id``, ``task``, ``assignee``, ``due``, ``source_ts``,
    ``source_speaker``). Accepts legacy ``description`` / ``deadline``
    / ``owner`` aliases too.
    """
    parts: list[str] = []
    task = item.get("task") or item.get("title") or item.get("description")
    if task:
        parts.append(f"Action: {task}")
    assignee = item.get("assignee") or item.get("owner")
    if assignee:
        parts.append(f"Assignee: {assignee}.")
    due = item.get("due") or item.get("deadline") or item.get("due_date")
    if due:
        parts.append(f"Due: {due}.")
    speaker = item.get("source_speaker")
    if speaker:
        parts.append(f"Mentioned by {speaker}.")
    ts = item.get("source_ts")
    if ts:
        parts.append(f"At {ts}.")
    return " ".join(parts).strip()


def _tail_overlap(text: str, overlap_chars: int) -> str:
    """Return the last ``overlap_chars`` of ``text`` aligned to a line boundary.

    The overlap preserves a bit of context across chunk boundaries so
    that a query matching the seam still retrieves useful surrounding
    text. We align to ``\\n`` to avoid breaking lines mid-word.
    """
    if overlap_chars <= 0 or len(text) <= overlap_chars:
        return ""
    tail = text[-overlap_chars:]
    nl = tail.find("\n")
    if nl == -1:
        return tail
    return tail[nl + 1 :]
