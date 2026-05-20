"""Search side of the RAG layer.

Wraps :class:`leann.LeannSearcher` with three quality-of-life features
specific to Jarvis:

1. **No daemon left running.** ``use_daemon=False`` forces every
   ``--ask`` / ``--search`` call to spin up and tear down its own
   embedding compute. Slightly slower per query but honors the project
   requirement that nothing stays alive in the background.
2. **Typed results.** Returns a list of plain Python dataclasses
   instead of LEANN's internal ``SearchResult`` so callers in the CLI
   layer don't depend on LEANN's import path.
3. **Prompt-ready formatter.** :func:`format_chunks_for_prompt` turns
   retrieved chunks into a single string the LLM can read, optionally
   inlining session metadata so the model can cite sources.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from jarvis.config import Config

from ._quiet import init_quiet_loggers, quiet_leann
from .index import RagDisabledError, RagIndexError, index_paths

logger = logging.getLogger(__name__)


@dataclass
class RetrievedChunk:
    """One result from the vector search.

    Attributes:
        chunk_id: Echoed back from the metadata ``id`` we stored at
            build time. Used by the formatter to produce stable
            citations.
        score: Similarity / distance score returned by LEANN; sign and
            range depend on the distance metric (MIPS default → higher
            is better; cosine → higher is better; L2 → lower is better).
            We never compare across metrics, so we just forward it.
        text: The chunk's text content as stored at build time.
        metadata: All metadata fields stored at build time (see
            :class:`jarvis.rag.chunker.Chunk`). Always a dict, never
            None.
    """

    chunk_id: str
    score: float
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


def search(
    cfg: Config,
    query: str,
    *,
    top_k: int | None = None,
    metadata_filters: dict[str, dict[str, Any]] | None = None,
) -> list[RetrievedChunk]:
    """Run a single semantic query against the configured index.

    Args:
        cfg: Active Jarvis config.
        query: Natural-language question or keywords. The multilingual
            e5 model handles Spanish + English transparently.
        top_k: How many results to return. Defaults to ``cfg.rag.top_k``.
        metadata_filters: Optional dict of ``{"field": {"op": value}}``
            applied post-retrieval (see LEANN ``metadata_filters``
            operator table). Useful for date ranges or per-speaker
            queries.

    Returns:
        List of :class:`RetrievedChunk`, sorted by descending relevance.
        Empty list (not error) when the index doesn't exist yet — caller
        prints a friendlier "no sessions indexed" message.

    Raises:
        RagDisabledError: when ``cfg.rag.enabled`` is False.
        RagIndexError: on LEANN load failure (missing dep, corrupt index).
    """
    if not cfg.rag.enabled:
        raise RagDisabledError(
            "RAG is disabled (`[rag] enabled = false` in config). "
            "Enable it or remove the override before querying."
        )
    paths = index_paths(cfg)
    if not paths.exists():
        logger.info(
            "RAG index not found at %s — returning no results", paths.index_path
        )
        return []

    try:
        from leann import LeannSearcher
    except ImportError as e:
        raise RagIndexError(
            "LEANN is not installed. Run `./scripts/setup.sh --recreate` "
            "or disable RAG with `[rag] enabled = false`."
        ) from e

    init_quiet_loggers()

    k = top_k if top_k is not None else cfg.rag.top_k

    # Two paths based on whether filters are present:
    #
    # 1. **No filters** → ordinary LEANN vector search. Returns the
    #    top-K most similar chunks regardless of metadata.
    #
    # 2. **Filters present** → scan the passages.jsonl directly. We
    #    discovered the hard way that LEANN's HNSW backend caps its
    #    explored set at roughly ``complexity * beam_width`` (~300 by
    #    default) regardless of the requested ``top_k``. In a realistic
    #    index where 99% of chunks are transcript turns and only a
    #    handful are decision/action_item/summary, the rare types are
    #    "far" in the graph and the search never finds them. Filtering
    #    post-retrieval thus returns zero.
    #
    #    Direct scan is the correct primitive for "show me everything
    #    of type X" anyway — semantic similarity is moot when the user
    #    is explicitly enumerating. Cost: one pass over the JSONL
    #    (~50 ms for 100k chunks). When the filtered subset is large
    #    (e.g. all transcript chunks of one session), we still truncate
    #    to ``k`` — but in insertion order, not by score, so the caller
    #    knows what they asked for.
    if metadata_filters:
        return _scan_and_filter(paths, metadata_filters, k=k)

    searcher: Any = None
    try:
        # Pass `recompute_embeddings=False` to the constructor (LEANN
        # deprecated the per-call kwarg in 0.3.x). Stored embeddings →
        # no ZMQ daemon.
        with quiet_leann():
            searcher = LeannSearcher(
                str(paths.index_path),
                use_daemon=False,
                enable_warmup=False,
                recompute_embeddings=False,
            )
            raw = searcher.search(query, top_k=k)
    except Exception as e:
        raise RagIndexError(
            f"LEANN search failed against {paths.index_path}: {e}"
        ) from e
    finally:
        # LEANN 0.3.x doesn't expose a .close() — the searcher cleans
        # up its embedding server on GC. We keep the call best-effort so
        # we stay forward-compatible if a future version adds it.
        if searcher is not None:
            closer = getattr(searcher, "close", None)
            if callable(closer):
                try:
                    with quiet_leann():
                        closer()
                except Exception:
                    pass

    return [_to_chunk(r) for r in raw]


def _scan_and_filter(
    paths: Any,
    filters: dict[str, dict[str, Any]],
    *,
    k: int,
) -> list[RetrievedChunk]:
    """Stream ``passages.jsonl`` and return the first ``k`` matching chunks.

    This bypasses the vector store entirely, which is the right tool
    when the user asked for "everything of type X" / "everything from
    session Y" / "everything since date Z" — semantic similarity is
    not what they meant. The order is insertion order (the order each
    chunk was added at build time), so callers always get a stable,
    explainable selection.

    Score is set to a constant placeholder (1.0) because we have no
    vector distance to report. The CLI rendering tolerates this.

    If the file is missing (index doesn't exist), returns ``[]`` — the
    caller's caller handles empty-result UX.
    """
    passages = paths.base_dir / f"{paths.name}.leann.passages.jsonl"
    if not passages.exists():
        return []
    out: list[RetrievedChunk] = []
    try:
        import json as _json

        with passages.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = _json.loads(line)
                except _json.JSONDecodeError:
                    continue
                if not isinstance(obj, dict):
                    continue
                md = obj.get("metadata", {}) or {}
                if not isinstance(md, dict):
                    md = {}
                body = str(obj.get("text", ""))
                if not _matches_filters(md, filters, text=body):
                    continue
                out.append(
                    RetrievedChunk(
                        chunk_id=str(obj.get("id", "")),
                        score=1.0,
                        text=body,
                        metadata=md,
                    )
                )
                if len(out) >= k:
                    break
    except OSError:
        return out
    return out


def _matches_filters(
    metadata: dict[str, Any],
    filters: dict[str, dict[str, Any]],
    *,
    text: str = "",
) -> bool:
    """Client-side metadata filter — same semantics as LEANN's docs,
    plus one Jarvis-specific virtual field: ``_person``.

    Operators supported: ``==``, ``!=``, ``<``, ``<=``, ``>``, ``>=``,
    ``in``, ``not_in``, ``contains``, ``starts_with``, ``ends_with``,
    ``eq_ci`` (case-insensitive equality, Jarvis-only). Unknown
    operators are skipped silently rather than raising so a typo or
    a future LEANN operator doesn't crash the whole query.

    All operators on the same field are AND-combined; different fields
    are likewise AND-combined.

    The ``_person`` virtual field is the way to answer "what did
    <person> say / decide / commit to" without forcing the user to
    know which metadata key the relevant chunk type uses. It matches
    when ANY of these holds (OR-combined, case-insensitive):

      * ``metadata.speaker`` equals the target  (transcript chunks)
      * ``metadata.assignee`` equals the target (action_item chunks)
      * ``metadata.owner`` equals the target    (decision chunks)
      * the chunk ``text`` contains the target as a substring
        (last-resort match for summary chunks and for older decision
        chunks that pre-date the metadata.owner addition)

    The ``text`` kwarg is required for the substring fallback; pass
    ``""`` if you can't supply it (then the substring leg is skipped).
    """
    for field, ops in filters.items():
        if not isinstance(ops, dict):
            continue
        if field == "_person":
            if not _matches_person(metadata, ops, text):
                return False
            continue
        value = metadata.get(field)
        for op, target in ops.items():
            if not _apply_op(value, op, target):
                return False
    return True


def _matches_person(
    metadata: dict[str, Any],
    ops: dict[str, Any],
    text: str,
) -> bool:
    """Check the ``_person`` virtual field against multiple metadata keys.

    See :func:`_matches_filters` for the full semantics. We currently
    only honor the ``eq_ci`` and ``==`` operators on this virtual
    field — anything else is treated as "no match" (rather than "match
    everything") because there's no obvious useful interpretation.
    """
    # The CLI / planner always emits exactly one operator on _person.
    # Multiple ops would be ambiguous (AND across speaker fields?), so
    # we don't try to support it.
    for op, target in ops.items():
        if op not in ("eq_ci", "=="):
            return False
        if not isinstance(target, str) or not target.strip():
            return False
        needle = target.strip().lower()
        for key in ("speaker", "assignee", "owner"):
            candidate = metadata.get(key)
            if isinstance(candidate, str) and candidate.strip().lower() == needle:
                return True
        # Last-resort substring match in the chunk body — catches
        # mentions in summary chunks and protects against pre-owner
        # decision chunks indexed before the chunker change.
        if text and needle in text.lower():
            return True
        return False
    return False


def _apply_op(value: Any, op: str, target: Any) -> bool:
    """Evaluate a single ``(value, op, target)`` triple."""
    if op == "==":
        return value == target
    if op == "!=":
        return value != target
    if op in ("<", "<=", ">", ">="):
        # Lexicographic for strings (ISO dates work because they're
        # zero-padded YYYY-MM-DD), numeric for numbers. We avoid
        # raising on mixed types — just say "no match".
        if value is None or target is None:
            return False
        try:
            if op == "<":
                return value < target
            if op == "<=":
                return value <= target
            if op == ">":
                return value > target
            return value >= target
        except TypeError:
            return False
    if op == "in":
        return value in (target or [])
    if op == "not_in":
        return value not in (target or [])
    if op == "contains" and isinstance(value, str) and isinstance(target, str):
        return target in value
    if op == "starts_with" and isinstance(value, str) and isinstance(target, str):
        return value.startswith(target)
    if op == "ends_with" and isinstance(value, str) and isinstance(target, str):
        return value.endswith(target)
    # Unknown operator: be permissive rather than reject everything.
    return True


def known_people(cfg: Config, *, limit: int = 50) -> list[str]:
    """Return a deduplicated list of people the index has seen, ordered
    by recency-of-appearance (latest sessions first).

    Used by :mod:`jarvis.pipelines.query_planner` to feed the planner
    the universe of names so it can resolve "Bob" → "Bob Smith" when
    the user is informal. Cheap one-pass scan of ``passages.jsonl``;
    skips chunks without speaker/assignee/owner metadata and ignores
    empty strings / generic ``SPEAKER_NN`` placeholders.

    Args:
        cfg: Active config (used to locate the index files).
        limit: Hard cap on returned names. 50 covers the universe of
            most users without bloating the planner prompt.

    Returns:
        List of unique names. Returns ``[]`` when the index doesn't
        exist or when no labeled speakers were found (e.g. the user
        hasn't run ``--label-speakers`` yet).
    """
    paths = index_paths(cfg)
    if not paths.exists():
        return []
    passages = paths.base_dir / f"{paths.name}.leann.passages.jsonl"
    if not passages.exists():
        return []
    seen: dict[str, None] = {}
    try:
        import json as _json

        with passages.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = _json.loads(line)
                except _json.JSONDecodeError:
                    continue
                md = (obj.get("metadata") or {}) if isinstance(obj, dict) else {}
                if not isinstance(md, dict):
                    continue
                for key in ("speaker", "assignee", "owner"):
                    name = md.get(key)
                    if not isinstance(name, str):
                        continue
                    name = name.strip()
                    if not name:
                        continue
                    if name.upper().startswith("SPEAKER_"):
                        # Diarizer placeholders are useless to the
                        # planner — skip until the user has labeled them.
                        continue
                    seen.setdefault(name, None)
    except OSError:
        return []
    # passages.jsonl is append-only with the most recent sessions at
    # the tail; reverse the dict order so the planner sees newer names
    # first within the ``limit`` cap.
    names = list(seen.keys())
    names.reverse()
    return names[:limit]


def _to_chunk(result: Any) -> RetrievedChunk:
    """Adapter from LEANN's ``SearchResult`` to our public dataclass.

    Defensive against minor schema drift across LEANN versions: every
    field has a fallback so a missing attribute doesn't crash the CLI.
    """
    chunk_id = getattr(result, "id", "")
    score = float(getattr(result, "score", 0.0))
    text = getattr(result, "text", "")
    metadata = getattr(result, "metadata", {}) or {}
    if not isinstance(metadata, dict):
        metadata = {}
    return RetrievedChunk(
        chunk_id=str(chunk_id),
        score=score,
        text=text,
        metadata=metadata,
    )


def format_chunks_for_prompt(
    chunks: list[RetrievedChunk],
    *,
    format: str = "metadata",
) -> str:
    """Render retrieved chunks into a single context string for the LLM.

    Two modes:

    - ``"metadata"`` (default): each chunk gets a small ``[#N | type |
      session_id | date | speaker]`` header so the LLM can cite back.
      Burns ~30 tokens per chunk but is essential for the `--ask`
      pipeline to produce useful answers like *"as decided in
      session_20260519_103000…"*.
    - ``"plain"``: just the texts concatenated with separator lines.
      Cheaper when you don't care about provenance.

    Returns a single string. If ``chunks`` is empty, returns an empty
    string (callers decide how to phrase "no results" to the user).
    """
    if not chunks:
        return ""
    parts: list[str] = []
    for i, ch in enumerate(chunks, start=1):
        if format == "plain":
            parts.append(ch.text.strip())
        else:
            header = _chunk_header(i, ch)
            parts.append(f"{header}\n{ch.text.strip()}")
    return "\n\n---\n\n".join(parts)


def _chunk_header(idx: int, chunk: RetrievedChunk) -> str:
    """Build a compact one-line provenance header for the LLM prompt.

    Format: ``[#1 | type=summary | session_20260519 | 2026-05-19 |
    speaker=Alice]``. Fields without a value are omitted to keep the
    line short.
    """
    md = chunk.metadata
    bits: list[str] = [f"#{idx}"]
    ctype = md.get("type")
    if ctype:
        bits.append(f"type={ctype}")
    sid = md.get("session_id")
    if sid:
        bits.append(sid)
    date = md.get("date")
    if date:
        bits.append(date)
    speaker = md.get("speaker")
    if speaker:
        bits.append(f"speaker={speaker}")
    title = md.get("title")
    if title:
        bits.append(f'"{title}"')
    return "[" + " | ".join(bits) + "]"
