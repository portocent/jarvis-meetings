"""Full-transcript loader for the RAG "wide" fallback (§5.19).

The chunked vector search is excellent at "find me the 8 most relevant
sentences", but the user occasionally wants the opposite — *"read the
whole meeting and answer me"*. Two situations make this useful:

1. **Wide fallback**: the chunked search (with or without filters)
   returned nothing relevant, but the user clearly meant a session
   that exists. Without this loader, ``--ask`` is forced to reply
   "no encontré nada" even when the data is right there. Loading the
   full transcript of the most plausible session(s) lets the LLM
   reason against everything that happened — at the cost of more
   input tokens.

2. **Wide forced** (``--wide``): generic questions like *"resumime
   todo lo de hoy"*, *"qué pasó esta semana"*, or *"con qué se
   comprometió cada uno"* don't have a clear semantic anchor. RAG
   would return whatever-the-cosine-said-was-close, which produces
   shallow answers. Skipping RAG entirely and feeding the
   transcripts wholesale is the right call.

The loader is deliberately self-contained (no LEANN dependency) so it
keeps working even if the index is broken. It reads the session
folder directly. Filtering by ``person`` uses the chunker's transcript
regex to identify which sessions actually contain that speaker, so
``--ask "qué dijo Bob" --wide`` doesn't pull every meeting ever.

Hard ceiling: ``max_total_chars`` and ``max_chars_per_session`` cap
the input size to protect the LLM context window. Truncation is
explicit (chunks marked ``truncated=True``) so the LLM knows the
transcript was cut and the caller can warn the user.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jarvis.config import Config

logger = logging.getLogger(__name__)


# Same prefix the rest of jarvis uses (jarvis/storage._write_md).
# We only need it here to enumerate candidate sessions on disk.
_SESSION_PREFIX = "session_"

# Same regex as jarvis.rag.chunker._TRANSCRIPT_LINE_RE — duplicated
# here to keep this module dependency-free (no chunker import). If you
# change the markdown format, update both.
_TRANSCRIPT_LINE_RE = re.compile(
    r"^`\[(?P<ts>\d{2}:\d{2}:\d{2})\]`\s+\*\*(?P<speaker>[^*]+?)\*\*:\s*(?P<text>.*)$"
)

# ISO date in session_YYYYMMDD_HHMMSS prefix.
_SESSION_DATE_RE = re.compile(r"session_(\d{4})(\d{2})(\d{2})_")


@dataclass
class FullTranscript:
    """One loaded session ready to be embedded in the LLM prompt.

    Attributes:
        session_id: e.g. ``session_20260519_103000``.
        date: ISO ``YYYY-MM-DD`` extracted from the session_id. Empty
            string if the prefix didn't match.
        title: Optional meeting title from ``<id>.json::metadata.meeting_title``.
        summary_md: Content of ``<id>.summary.md`` if present, else
            empty string. We include it BEFORE the transcript so the
            LLM gets an executive summary first.
        transcript_md: The ``## Transcript`` section of ``<id>.md``,
            unwrapped (no markdown header). Already trimmed to
            ``max_chars_per_session``.
        char_count: Length of ``transcript_md`` (post-truncation).
        truncated: True when we cut the transcript to honor the size
            cap. The prompt formatter appends a marker so the LLM
            knows the tail is missing.
    """

    session_id: str
    date: str
    title: str
    summary_md: str
    transcript_md: str
    char_count: int
    truncated: bool


@dataclass
class WideLoadResult:
    """What :func:`load_full_transcripts` returns to the caller.

    Attributes:
        transcripts: Loaded sessions in the order they should be fed
            to the LLM (most recent first). Empty when no session
            matched the filters.
        considered: How many session folders matched the filters
            before applying the ``max_sessions`` cap. Useful for
            telling the user "I considered 12 sessions, fed you 5".
        total_chars: Sum of ``char_count`` across all loaded
            transcripts (after truncation).
        budget_hit: True when ``total_chars`` reached
            ``max_total_chars``; later sessions were dropped.
    """

    transcripts: list[FullTranscript] = field(default_factory=list)
    considered: int = 0
    total_chars: int = 0
    budget_hit: bool = False


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def load_full_transcripts(
    cfg: Config,
    *,
    session_ids: list[str] | None = None,
    since: str | None = None,
    until: str | None = None,
    person: str | None = None,
    max_sessions: int = 5,
    max_total_chars: int = 200_000,
    max_chars_per_session: int = 80_000,
    sessions_root: Path | None = None,
) -> WideLoadResult:
    """Load full session transcripts subject to a chars budget.

    Selection algorithm:

      1. Enumerate candidate session folders under ``sessions_root``
         (default ``cfg.paths.sessions_dir``).
      2. Filter by ``session_ids`` (most restrictive, used when the
         caller already knows exactly which session it wants) OR by
         ``since`` / ``until`` (ISO dates compared against the session
         date prefix) OR by ``person`` (substring match against the
         transcript file, since this loader is RAG-independent).
      3. Sort by session_id descending (most recent first).
      4. Take the first ``max_sessions``.
      5. Load each transcript, truncating to ``max_chars_per_session``.
      6. Stop loading more sessions once the cumulative size reaches
         ``max_total_chars``.

    Args:
        cfg: Active config (used to resolve ``paths.sessions_dir``).
        session_ids: If given, load only these (and skip all other
            filters). Useful when the caller has already located the
            target sessions via the RAG index.
        since: ISO ``YYYY-MM-DD``. Drop sessions before this date.
        until: ISO ``YYYY-MM-DD``. Drop sessions after this date.
        person: Drop sessions whose transcript markdown does NOT
            contain this name (case-insensitive substring). Defends
            against loading huge transcripts where the asked-about
            person didn't even attend.
        max_sessions: Hard cap on how many sessions to load. Default 5
            is the sweet spot for typical context windows
            (~200k chars at default char-cap = ~50k tokens).
        max_total_chars: Cumulative byte ceiling across all loaded
            transcripts. The last session that crosses the ceiling
            still gets included (truncated) so we don't return empty
            when one giant transcript exists.
        max_chars_per_session: Per-session ceiling. Prevents one
            6-hour standup from monopolizing the prompt.
        sessions_root: Override the sessions directory. Default
            ``cfg.paths.sessions_dir``. Mostly useful for tests.

    Returns:
        :class:`WideLoadResult`. Always returns a value (never raises)
        so the caller can degrade gracefully — empty result just means
        "no matching session found".
    """
    sessions_root = sessions_root or cfg.paths.sessions_dir
    if not sessions_root.exists():
        logger.info("Sessions dir %s does not exist; wide load returns empty", sessions_root)
        return WideLoadResult()

    candidates = _enumerate_sessions(sessions_root)

    # session_ids is the most explicit signal: respect it AND skip the
    # date/person filters. The caller knows what they want.
    if session_ids:
        wanted = set(session_ids)
        candidates = [(sid, sdir) for sid, sdir in candidates if sid in wanted]
    else:
        if since or until:
            candidates = [
                (sid, sdir)
                for sid, sdir in candidates
                if _session_date_in_range(sid, since, until)
            ]
        if person:
            # Substring match is cheap and avoids reading the chunker.
            # We pre-load only the transcript file (NOT the full
            # session) to test for presence; the actual loading later
            # re-reads it. Could be optimized with a cache.
            candidates = [
                (sid, sdir)
                for sid, sdir in candidates
                if _session_mentions_person(sdir, sid, person)
            ]

    considered = len(candidates)
    if not candidates:
        return WideLoadResult(considered=0)

    # Most recent first (session_id sorts lexicographically because
    # of the YYYYMMDD_HHMMSS format).
    candidates.sort(key=lambda t: t[0], reverse=True)
    candidates = candidates[:max_sessions]

    transcripts: list[FullTranscript] = []
    total = 0
    budget_hit = False
    for sid, sdir in candidates:
        if total >= max_total_chars:
            # Already at budget; subsequent sessions are dropped. The
            # one that crossed the budget IS included (see below) so
            # we never return [] when one large transcript matched.
            budget_hit = True
            break
        ft = _load_one(sdir, sid, max_chars=max_chars_per_session)
        if ft is None:
            continue
        # Defensive: if a single session is bigger than the entire
        # budget, still load it truncated rather than refuse.
        remaining = max(max_total_chars - total, max_chars_per_session)
        if ft.char_count > remaining:
            ft.transcript_md = ft.transcript_md[:remaining]
            ft.char_count = len(ft.transcript_md)
            ft.truncated = True
            budget_hit = True
        transcripts.append(ft)
        total += ft.char_count

    return WideLoadResult(
        transcripts=transcripts,
        considered=considered,
        total_chars=total,
        budget_hit=budget_hit,
    )


def format_transcripts_for_prompt(result: WideLoadResult) -> str:
    """Render loaded transcripts as a single context block for the LLM.

    Each session gets a clear `[SESSION ...]` header with the same
    metadata vocabulary the chunked retrieval uses, so the LLM can
    cite back the same way it does in the normal RAG flow. When a
    transcript was truncated we append a one-line marker so the LLM
    knows the tail is missing (and so an honest "I don't have the
    last 20 minutes" answer is possible).

    Returns an empty string for an empty result; callers handle the
    "no context" UX themselves.
    """
    if not result.transcripts:
        return ""
    blocks: list[str] = []
    for ft in result.transcripts:
        header_bits = [f"SESSION {ft.session_id}"]
        if ft.date:
            header_bits.append(ft.date)
        if ft.title:
            header_bits.append(f'"{ft.title}"')
        header = "[" + " | ".join(header_bits) + "]"
        parts = [header]
        if ft.summary_md.strip():
            parts.append("Summary:\n" + ft.summary_md.strip())
        parts.append("Full transcript:\n" + ft.transcript_md.strip())
        if ft.truncated:
            parts.append(
                "[NOTE: transcript truncated due to size limit — the tail of "
                "this meeting is NOT included.]"
            )
        blocks.append("\n\n".join(parts))
    return "\n\n---\n\n".join(blocks)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------


def _enumerate_sessions(sessions_root: Path) -> list[tuple[str, Path]]:
    """Yield (session_id, session_dir) for every nested session folder.

    Skips flat (legacy) sessions that haven't been migrated; the
    chunker/index path already covers them by reading directly from
    the flat files. For wide load we accept only nested layout
    because we need to find ``<id>.md`` predictably under one folder.
    """
    out: list[tuple[str, Path]] = []
    try:
        for child in sessions_root.iterdir():
            if not child.is_dir():
                continue
            if not child.name.startswith(_SESSION_PREFIX):
                continue
            # Sanity: only return folders that have at least the
            # transcript markdown — otherwise this session is
            # mid-recording or broken.
            if (child / f"{child.name}.md").exists():
                out.append((child.name, child))
    except OSError as e:
        logger.info("Could not enumerate sessions in %s: %s", sessions_root, e)
    return out


def _session_date_in_range(
    session_id: str, since: str | None, until: str | None
) -> bool:
    """Compare the session's ISO date prefix against the bounds.

    Lexicographic comparison is correct for ``YYYY-MM-DD``. Sessions
    whose ID doesn't match the prefix pattern are kept (best-effort
    — better to over-include than to silently drop weird IDs).
    """
    iso = _date_from_session_id(session_id)
    if not iso:
        return True
    if since and iso < since:
        return False
    if until and iso > until:
        return False
    return True


def _date_from_session_id(session_id: str) -> str:
    """Extract ``YYYY-MM-DD`` from ``session_YYYYMMDD_HHMMSS``."""
    m = _SESSION_DATE_RE.match(session_id)
    if not m:
        return ""
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def _session_mentions_person(
    session_dir: Path, session_id: str, person: str
) -> bool:
    """Check whether ``person`` appears as a speaker in the transcript.

    Reads only the transcript markdown (no JSON, no summary) and uses
    a case-insensitive substring match because the user usually types
    the name informally ("bob" → "Bob Smith"). False positives are
    cheap (we load one extra transcript); false negatives would be
    expensive (we'd drop the session the user actually meant).
    """
    md_path = session_dir / f"{session_id}.md"
    if not md_path.exists():
        return False
    needle = person.strip().lower()
    if not needle:
        return False
    try:
        text = md_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return needle in text.lower()


def _load_one(
    session_dir: Path,
    session_id: str,
    *,
    max_chars: int,
) -> FullTranscript | None:
    """Load one session's transcript + summary, capped at ``max_chars``.

    Returns ``None`` if the transcript file is missing or empty. The
    summary is optional — when absent we still return the transcript.
    """
    md_path = session_dir / f"{session_id}.md"
    if not md_path.exists():
        return None
    transcript_md = _extract_transcript_section(md_path)
    if not transcript_md.strip():
        return None

    truncated = False
    if len(transcript_md) > max_chars:
        transcript_md = transcript_md[:max_chars]
        truncated = True

    summary_md = ""
    summary_path = session_dir / f"{session_id}.summary.md"
    if summary_path.exists():
        try:
            summary_md = summary_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            summary_md = ""

    title = ""
    json_path = session_dir / f"{session_id}.json"
    if json_path.exists():
        title = _extract_title(json_path)

    return FullTranscript(
        session_id=session_id,
        date=_date_from_session_id(session_id),
        title=title,
        summary_md=summary_md,
        transcript_md=transcript_md,
        char_count=len(transcript_md),
        truncated=truncated,
    )


def _extract_transcript_section(md_path: Path) -> str:
    """Return the text under the ``## Transcript`` heading.

    Mirrors :func:`jarvis.rag.chunker._extract_transcript_section`
    but returns a single string (with original newlines preserved)
    instead of a list of lines, which is what the prompt builder wants.
    """
    try:
        lines = md_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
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
    return "\n".join(out).strip()


def _extract_title(json_path: Path) -> str:
    """Read ``metadata.meeting_title`` from the session JSON file.

    Never raises — corrupt JSON / missing keys → empty string.
    """
    try:
        import json as _json

        data = _json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, _json.JSONDecodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    md = data.get("metadata", {})
    if not isinstance(md, dict):
        return ""
    return str(md.get("meeting_title", "")).strip()


__all__ = [
    "FullTranscript",
    "WideLoadResult",
    "format_transcripts_for_prompt",
    "load_full_transcripts",
]
