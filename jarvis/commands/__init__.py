"""Modular command handlers for Jarvis CLI."""

from .ai import (
    apply_llm_preset,
    handle_architecture,
    handle_ask,
    handle_llm_smoke,
    handle_reindex,
    handle_run_skill,
    handle_search,
    handle_summarize,
)
from .diarize import (
    handle_label_speakers,
    handle_reprocess_pyannote,
    handle_reprocess_whisperx,
)
from .obsidian import (
    handle_export_architecture,
    handle_export_obsidian,
    handle_export_obsidian_all,
)
from .people import (
    handle_list_people,
    handle_recompute_people,
)
from .sessions import (
    handle_archive_audio,
    handle_restore_audio,
    handle_list_sessions,
    handle_migrate_sessions,
    handle_re_finalize,
    handle_set_title,
    print_sessions_table,
)
from .voiceid import (
    handle_forget_voice,
    handle_learn_voices,
    handle_list_voices,
)

__all__ = [
    "apply_llm_preset",
    "handle_archive_audio",
    "handle_restore_audio",
    "handle_architecture",
    "handle_ask",
    "handle_export_architecture",
    "handle_export_obsidian",
    "handle_export_obsidian_all",
    "handle_forget_voice",
    "handle_label_speakers",
    "handle_learn_voices",
    "handle_list_people",
    "handle_list_sessions",
    "handle_list_voices",
    "handle_llm_smoke",
    "handle_migrate_sessions",
    "handle_re_finalize",
    "handle_recompute_people",
    "handle_reindex",
    "handle_reprocess_pyannote",
    "handle_reprocess_whisperx",
    "handle_run_skill",
    "handle_search",
    "handle_set_title",
    "handle_summarize",
    "print_sessions_table",
]
