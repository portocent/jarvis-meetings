"""Index management for the RAG layer.

Thin wrapper around :class:`leann.LeannBuilder` that:

1. Resolves the on-disk location of the index from
   :class:`jarvis.config.RagConfig` (lives under
   ``<cfg.paths.logs>/rag/<index_name>.leann``).
2. Knows how to bootstrap (first session ever indexed) vs append
   (every subsequent ``--summarize``).
3. Translates LEANN errors into Jarvis-flavored exceptions with
   actionable messages.
4. Provides ``rebuild_index()`` for the ``--reindex --rebuild`` flow
   (delete + recreate from every session on disk).

We deliberately do NOT use ``LeannChat`` — chat lives in
:mod:`jarvis.pipelines.ask`, which composes RAG retrieval with the
existing :class:`jarvis.llm.client.LLMClient` so we keep one source of
truth for provider/model/audit config.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jarvis.config import Config

from ._quiet import init_quiet_loggers, quiet_leann
from .chunker import Chunk, chunk_session

logger = logging.getLogger(__name__)


class RagIndexError(Exception):
    """Raised for any unrecoverable error while building or updating the index."""


class RagDisabledError(Exception):
    """Raised when RAG ops are invoked but ``[rag] enabled = false``."""


@dataclass
class IndexPaths:
    """Locations for a single named index on disk.

    LEANN derives several sibling files from the base path
    (``.meta.json``, ``.passages.jsonl``, ``.index``, ``.ids.txt``…).
    We keep only the canonical ``<dir>/<name>.leann`` path that
    ``LeannBuilder/Searcher`` expect; cleanup helpers glob the rest.
    """

    base_dir: Path
    name: str

    @property
    def index_path(self) -> Path:
        return self.base_dir / f"{self.name}.leann"

    @property
    def meta_path(self) -> Path:
        return self.base_dir / f"{self.name}.leann.meta.json"

    def exists(self) -> bool:
        """Index is considered to exist if its meta file is present."""
        return self.meta_path.exists()

    def all_files(self) -> list[Path]:
        """All files LEANN may have created for this index (used by rebuild)."""
        if not self.base_dir.exists():
            return []
        return sorted(self.base_dir.glob(f"{self.name}.leann*"))


def index_paths(cfg: Config) -> IndexPaths:
    """Resolve the canonical index location for the given config.

    The default is ``<paths.log_dir>/rag/<index_name>.leann``. This keeps
    everything Jarvis-related under one root and makes backup trivial
    (a single ``tar`` of ``~/Jarvis_Logs`` captures both raw sessions
    and the derived RAG index).
    """
    base_dir = cfg.paths.log_dir / "rag"
    return IndexPaths(base_dir=base_dir, name=cfg.rag.index_name)


def index_stats(cfg: Config) -> dict[str, Any]:
    """Light stats for ``--list-llm-presets``-style introspection.

    Returns size on disk + meta-derived info if the index exists; an
    ``exists=False`` skeleton otherwise. Never raises.
    """
    paths = index_paths(cfg)
    if not paths.exists():
        return {"exists": False, "index_path": str(paths.index_path)}
    total_bytes = 0
    for f in paths.all_files():
        try:
            total_bytes += f.stat().st_size
        except OSError:
            pass
    return {
        "exists": True,
        "index_path": str(paths.index_path),
        "size_bytes": total_bytes,
        "size_mb": round(total_bytes / (1024 * 1024), 2),
        "files": [f.name for f in paths.all_files()],
    }


def add_session(
    cfg: Config,
    session_dir: Path,
    session_id: str,
) -> dict[str, Any]:
    """Add (or refresh) a single session in the index.

    Behavior:

    - If the index does **not** exist yet, this call bootstraps it via
      ``build_index()`` with just this session's chunks. Subsequent
      calls append to it.
    - If the index exists, we call ``update_index()`` which is
      add-only on HNSW non-compact mode.
    - If the LLM has re-summarized a session (so chunk IDs collide
      with existing ones), LEANN raises ``ValueError("Passage ID ...
      already exists")``. We catch this and skip silently — the user
      can force a full reindex with ``--reindex --rebuild``.

    Returns a dict with stats: ``{"added": N, "skipped": M,
    "bootstrapped": bool}``. Errors are wrapped in :class:`RagIndexError`
    with an actionable message and the original error chained.

    Raises:
        RagDisabledError: when ``cfg.rag.enabled`` is False.
        RagIndexError: on any unrecoverable LEANN / IO failure.
    """
    if not cfg.rag.enabled:
        raise RagDisabledError(
            "RAG is disabled (`[rag] enabled = false` in config). "
            "Set it to true or remove the override to enable indexing."
        )

    chunks = chunk_session(
        session_dir,
        session_id,
        max_chunk_chars=cfg.rag.max_chunk_chars,
        chunk_overlap_chars=cfg.rag.chunk_overlap_chars,
    )
    if not chunks:
        return {"added": 0, "skipped": 0, "bootstrapped": False}

    paths = index_paths(cfg)
    paths.base_dir.mkdir(parents=True, exist_ok=True)

    if paths.exists():
        added, skipped = _append_chunks(paths, chunks, cfg.rag)
        return {"added": added, "skipped": skipped, "bootstrapped": False}

    _bootstrap_index(paths, chunks, cfg.rag)
    return {"added": len(chunks), "skipped": 0, "bootstrapped": True}


def rebuild_index(
    cfg: Config,
    sessions_root: Path,
) -> dict[str, Any]:
    """Wipe the index and rebuild from every session under ``sessions_root``.

    Used by ``./jarvis-cli --reindex --rebuild``. Scans both the
    nested layout (``<root>/<id>/<id>.json``) and the legacy flat one
    (``<root>/<id>.json``) for backward compatibility.

    Returns a summary dict: ``{"sessions": N, "chunks": M,
    "deleted": [...], "index_path": "..."}``.
    """
    if not cfg.rag.enabled:
        raise RagDisabledError(
            "RAG is disabled (`[rag] enabled = false` in config). "
            "Cannot rebuild while disabled."
        )

    paths = index_paths(cfg)
    deleted = [str(f) for f in paths.all_files()]
    for f in paths.all_files():
        try:
            f.unlink()
        except OSError as e:
            logger.warning("Could not delete %s: %s", f, e)
    paths.base_dir.mkdir(parents=True, exist_ok=True)

    sessions = _discover_sessions(sessions_root)
    all_chunks: list[Chunk] = []
    for sess_id, sess_dir in sessions:
        all_chunks.extend(
            chunk_session(
                sess_dir,
                sess_id,
                max_chunk_chars=cfg.rag.max_chunk_chars,
                chunk_overlap_chars=cfg.rag.chunk_overlap_chars,
            )
        )

    if all_chunks:
        _bootstrap_index(paths, all_chunks, cfg.rag)

    return {
        "sessions": len(sessions),
        "chunks": len(all_chunks),
        "deleted": deleted,
        "index_path": str(paths.index_path),
    }


def _bootstrap_index(paths: IndexPaths, chunks: list[Chunk], rag_cfg: Any) -> None:
    """Create the index from scratch with the given chunks.

    Imports LEANN lazily so a user who installs Jarvis without the
    optional RAG deps still gets a clean ``./jarvis-cli --help`` (the
    error only surfaces when they actually run --ask / --search / --reindex).
    """
    try:
        from leann import LeannBuilder
    except ImportError as e:
        raise RagIndexError(
            "LEANN is not installed. Run `./scripts/setup.sh --recreate` "
            "to refresh the venv, or disable RAG with `[rag] enabled = false`."
        ) from e

    init_quiet_loggers()

    with quiet_leann():
        builder = LeannBuilder(
            backend_name="hnsw",
            embedding_model=rag_cfg.embedding_model,
            embedding_mode="sentence-transformers",
            # is_compact=False → append-only updates work.
            # is_recompute=False → stored embeddings → no ZMQ daemon at query time.
            is_compact=False,
            is_recompute=False,
            graph_degree=rag_cfg.graph_degree,
            complexity=rag_cfg.complexity,
        )
        for chunk in chunks:
            builder.add_text(
                chunk.text, metadata={"id": chunk.chunk_id, **chunk.metadata}
            )
    try:
        with quiet_leann():
            builder.build_index(str(paths.index_path))
    except Exception as e:
        raise RagIndexError(
            f"LEANN failed to build the index at {paths.index_path}: {e}"
        ) from e


def _append_chunks(
    paths: IndexPaths, chunks: list[Chunk], rag_cfg: Any
) -> tuple[int, int]:
    """Append chunks to an existing index; return (added, skipped) counts.

    LEANN ``update_index()`` is all-or-nothing per call: if any chunk
    has a duplicate ID it raises and rolls back. We pre-filter against
    the ``passages.jsonl`` file (which LEANN appends to atomically) to
    avoid the round-trip when a session is re-summarized.
    """
    try:
        from leann import LeannBuilder
    except ImportError as e:
        raise RagIndexError(
            "LEANN is not installed. Run `./scripts/setup.sh --recreate` "
            "to refresh the venv, or disable RAG with `[rag] enabled = false`."
        ) from e

    existing_ids = _existing_chunk_ids(paths)
    fresh = [c for c in chunks if c.chunk_id not in existing_ids]
    skipped = len(chunks) - len(fresh)
    if not fresh:
        return (0, skipped)

    init_quiet_loggers()

    with quiet_leann():
        builder = LeannBuilder(
            backend_name="hnsw",
            embedding_model=rag_cfg.embedding_model,
            embedding_mode="sentence-transformers",
            is_compact=False,
            is_recompute=False,
            graph_degree=rag_cfg.graph_degree,
            complexity=rag_cfg.complexity,
        )
        for chunk in fresh:
            builder.add_text(
                chunk.text, metadata={"id": chunk.chunk_id, **chunk.metadata}
            )
    try:
        with quiet_leann():
            builder.update_index(str(paths.index_path))
    except Exception as e:
        raise RagIndexError(
            f"LEANN failed to update the index at {paths.index_path}: {e}. "
            "Try `./jarvis-cli --reindex --rebuild` to recover."
        ) from e
    return (len(fresh), skipped)


def _existing_chunk_ids(paths: IndexPaths) -> set[str]:
    """Read ``<name>.leann.passages.jsonl`` and return the set of stored IDs.

    LEANN writes one JSON object per line. Historically the top-level
    ``id`` field carried the semantic chunk_id we used at
    ``add_text(..., metadata={"id": ...})`` time
    (e.g. ``"turn:session_20260519_100318:42"``), and that was enough.

    Newer LEANN releases assign their own numeric passage id at the
    top level (``"6558"``) and keep our metadata untouched underneath.
    The semantic id we pass in ``metadata["id"]`` is therefore
    overwritten in-place too. To dedup correctly across both formats
    we:

    1. Trust ``obj["id"]`` only when it actually *looks* semantic
       (contains a ``":"`` — all four chunk-id schemes do:
       ``summary:<sid>``, ``decision:<sid>:N``, ``action:<sid>:N``,
       ``turn:<sid>:N``).
    2. Otherwise reconstruct it from
       ``obj["metadata"]`` using ``type`` + ``session_id`` (+ the
       per-type counter that the chunker stores explicitly:
       ``decision_idx`` / ``action_idx`` / ``chunk_idx``).

    Falling back this way keeps incremental ``--reindex`` from
    re-embedding the same chunks on every run when the index was
    written by a newer LEANN version.

    If the file is missing or unreadable, return an empty set (safe —
    at worst we get a duplicate-ID error from LEANN that surfaces
    clearly).
    """
    passages = paths.base_dir / f"{paths.name}.leann.passages.jsonl"
    if not passages.exists():
        return set()
    out: set[str] = set()
    try:
        with passages.open("r", encoding="utf-8") as f:
            import json as _json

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
                raw_id = obj.get("id")
                if isinstance(raw_id, str) and ":" in raw_id:
                    out.add(raw_id)
                    continue
                meta = obj.get("metadata") or {}
                if not isinstance(meta, dict):
                    continue
                reconstructed = _semantic_chunk_id_from_metadata(meta)
                if reconstructed:
                    out.add(reconstructed)
    except OSError:
        return set()
    return out


def _semantic_chunk_id_from_metadata(meta: dict[str, Any]) -> str | None:
    """Rebuild the chunk_id the chunker originally assigned.

    Mirrors the four constructors in :mod:`jarvis.rag.chunker`:

    - ``type == "summary"``      → ``summary:<session_id>``
    - ``type == "decision"``     → ``decision:<session_id>:<decision_idx>``
    - ``type == "action_item"``  → ``action:<session_id>:<action_idx>``
    - ``type == "transcript"``   → ``turn:<session_id>:<chunk_idx>``

    Returns ``None`` if the metadata does not have enough information
    (older chunks, hand-written rows, etc.) — the caller treats that as
    "not in the index", which only causes a duplicate write at worst.
    """
    sid = meta.get("session_id")
    if not isinstance(sid, str) or not sid:
        return None
    t = meta.get("type")
    if t == "summary":
        return f"summary:{sid}"
    if t == "decision":
        idx = meta.get("decision_idx")
        if isinstance(idx, int):
            return f"decision:{sid}:{idx}"
    if t == "action_item":
        idx = meta.get("action_idx")
        if isinstance(idx, int):
            return f"action:{sid}:{idx}"
    if t == "transcript":
        idx = meta.get("chunk_idx")
        if isinstance(idx, int):
            return f"turn:{sid}:{idx}"
    return None


def indexed_session_ids(cfg: Config) -> set[str] | None:
    """Return the set of session IDs that have at least one chunk in the index.

    Used by ``--list-sessions`` to mark indexed sessions without invoking
    LEANN. We read ``passages.jsonl`` (the same file ``_existing_chunk_ids``
    parses) and extract the session_id from each row.

    Three paths to that session_id, in order of preference:

    1. ``obj["metadata"]["session_id"]`` — what the chunker always
       writes. **This is the only reliable source on newer LEANN
       versions** that renumber the top-level ``id`` and drop our
       semantic id from the top level.
    2. ``obj["session_id"]`` — legacy top-level field (old rows).
    3. Parse it out of a semantic top-level ``id`` like
       ``"summary:<sid>"`` / ``"turn:<sid>:N"`` (also legacy).

    Returns:
        - A set of session IDs when the index exists and is readable.
        - An empty set if the index exists but contains no parseable rows.
        - ``None`` when RAG is disabled or the index file is missing — the
          caller is expected to render this as "unknown" (so the user
          doesn't think their summarized sessions are missing from the
          index when it's just that the index doesn't exist yet).
    """
    if not cfg.rag.enabled:
        return None
    paths = index_paths(cfg)
    passages = paths.base_dir / f"{paths.name}.leann.passages.jsonl"
    if not passages.exists():
        return None
    out: set[str] = set()
    try:
        with passages.open("r", encoding="utf-8") as f:
            import json as _json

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
                sid: Any = None
                meta = obj.get("metadata")
                if isinstance(meta, dict):
                    sid = meta.get("session_id")
                if not sid:
                    sid = obj.get("session_id")
                if not sid:
                    raw_id = obj.get("id", "")
                    if isinstance(raw_id, str) and ":" in raw_id:
                        parts = raw_id.split(":", 2)
                        if len(parts) >= 2:
                            sid = parts[1]
                if isinstance(sid, str) and sid:
                    out.add(sid)
    except OSError:
        return None
    return out


def _discover_sessions(sessions_root: Path) -> list[tuple[str, Path]]:
    """Find every session under ``sessions_root``, both layouts.

    Returns a sorted list of ``(session_id, session_dir)`` tuples.
    Used by ``rebuild_index()`` to find all sessions to re-index.
    """
    out: list[tuple[str, Path]] = []
    if not sessions_root.exists():
        return out
    # Nested: <root>/<id>/<id>.json
    for child in sessions_root.iterdir():
        if not child.is_dir():
            continue
        json_path = child / f"{child.name}.json"
        if json_path.exists():
            out.append((child.name, child))
    # Legacy flat: <root>/<id>.json
    for json_path in sessions_root.glob("session_*.json"):
        sess_id = json_path.stem
        if any(sid == sess_id for sid, _ in out):
            continue  # already picked up via nested
        out.append((sess_id, sessions_root))
    return sorted(out, key=lambda t: t[0])
