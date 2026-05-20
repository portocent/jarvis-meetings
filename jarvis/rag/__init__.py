"""Cross-session RAG (§5.19).

Provides a thin wrapper around LEANN to index every session's
`transcript.md` + `summary.md` + structured outputs (decisions /
action items) into a single semantic index, and query it back from the
CLI (`--ask`, `--search`).

Design highlights (see ``jarvis.config.RagConfig`` for full rationale):

- **No daemon left running.** ``use_daemon=False`` on the searcher,
  ``is_recompute=False`` on the index → query opens, runs, closes.
- **Incremental.** HNSW with ``is_compact=False`` supports append-only
  updates via ``LeannBuilder.update_index()``. A new session adds ~10
  chunks (~2-5 s) instead of rebuilding from scratch.
- **Multilingual.** ``intfloat/multilingual-e5-large`` handles Spanish
  + English + 100+ languages locally (no API calls).
- **Future-compatible with Goose / MCP.** The same index can be exposed
  via ``leann mcp serve <name>`` when §5.21 lands.
"""

from __future__ import annotations

from .chunker import Chunk, chunk_session
from .index import (
    RagDisabledError,
    RagIndexError,
    add_session,
    index_paths,
    index_stats,
    indexed_session_ids,
    rebuild_index,
)
from .search import format_chunks_for_prompt, search
from .transcripts import (
    FullTranscript,
    WideLoadResult,
    format_transcripts_for_prompt,
    load_full_transcripts,
)

__all__ = [
    "Chunk",
    "FullTranscript",
    "RagDisabledError",
    "RagIndexError",
    "WideLoadResult",
    "add_session",
    "chunk_session",
    "format_chunks_for_prompt",
    "format_transcripts_for_prompt",
    "index_paths",
    "index_stats",
    "indexed_session_ids",
    "load_full_transcripts",
    "rebuild_index",
    "search",
]
