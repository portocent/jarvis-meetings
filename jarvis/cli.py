"""Jarvis CLI entry point.

Flow:
  1. Parse args (all optional).
  2. (If interactive) ask for language with default `es`.
  3. Configure CUDA libs (no-op on macOS/Windows or without GPU).
  4. Detect audio devices + active window + source app.
  5. Start DualCapture (two ffmpeg). Live Transcriber is skipped when
     `--mode single` + `--diarize whisperx` (GPU stays idle until close).
  6. Wait for Ctrl+C, then WhisperX (or live drain + diarize) writes outputs.
"""

from __future__ import annotations

import argparse
import datetime
import platform
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from threading import Thread

from .bookmarks import BookmarkListener
from .capture import DualCapture
from .commands import (
    apply_llm_preset,
    handle_architecture,
    handle_ask,
    handle_export_architecture,
    handle_export_obsidian,
    handle_export_obsidian_all,
    handle_forget_voice,
    handle_label_speakers,
    handle_learn_voices,
    handle_list_people,
    handle_list_sessions,
    handle_list_voices,
    handle_llm_smoke,
    handle_migrate_sessions,
    handle_archive_audio,
    handle_restore_audio,
    handle_re_finalize,
    handle_recompute_people,
    handle_reindex,
    handle_reprocess_pyannote,
    handle_reprocess_whisperx,
    handle_run_skill,
    handle_search,
    handle_set_title,
    handle_summarize,
)
from .config import (
    Config,
    detect_gpu_info,
    resolve_cpu_threads,
    resolve_device,
    setup_cuda_libs,
)
from .configfile import (
    apply_config_data,
    default_config_path,
    load_config_file,
    save_audio_device_names,
    write_template,
)
from .detect import (
    AudioSources,
    detect_audio_sources,
    detect_source_app,
    get_active_window_title,
    is_virtual_monitor,
    list_audio_devices,
    list_avfoundation_devices,
    list_pactl_devices,
    probe_avfoundation_device,
    shorten_pactl_name,
)
from .diarize import make_diarizer
from .display import StatusDisplay
from .recording_state import (
    mark_processing,
    mark_recording_start,
    mark_recording_stop,
)
from .storage import SessionWriter, write_metrics
from .transcribe import Transcriber, stream_is_silent


def resolve_config(args: argparse.Namespace) -> tuple[Config, Path | None, list[str]]:
    cfg = Config()
    config_path = Path(args.config).expanduser() if getattr(args, "config", None) else None
    try:
        config_data, resolved = load_config_file(config_path)
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)
    file_warnings = apply_config_data(cfg, config_data)
    return cfg, resolved, file_warnings


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="jarvis",
        description=(
            "Local meeting transcription with Whisper. "
            "Captures mic + system audio in parallel and tags each turn."
        ),
    )
    p.add_argument(
        "--lang", choices=["es", "en", "auto"],
        help="Forced language or auto-detect restricted to es/en. Default: prompts (auto).",
    )
    p.add_argument(
        "--me", metavar="NAME", default="",
        help=(
            "Display name for the mic speaker (role 'you') in MD/TXT/SRT/"
            "Obsidian outputs. Overrides [speakers] me from the config for "
            "this run; a `you = \"...\"` key in <id>.speakers.toml wins over "
            "both when re-finalizing."
        ),
    )
    p.add_argument(
        "--mode", choices=["batch", "single"], default="batch",
        help=(
            "batch: live chunks split by silence (default). "
            "single: record only, then transcribe at close. Combined with "
            "--diarize whisperx, skips the live Whisper model entirely and "
            "lets WhisperX produce the transcript once (language comes from "
            "--lang / config, not live auto-detect)."
        ),
    )
    p.add_argument("--title", help="Meeting title (metadata).")
    p.add_argument(
        "--session-id-file",
        metavar="PATH",
        help=(
            "Write the session id to PATH as soon as it is assigned "
            "(atomic, best-effort). Lets launchers / external tools know "
            "exactly which session THIS process recorded, immune to "
            "back-to-back overlapping sessions."
        ),
    )
    p.add_argument(
        "--mic-source",
        help="Override the mic source. Linux: pactl name. macOS: avfoundation "
        "index (':0') or device NAME (e.g. 'MacBook Pro Microphone'). Windows: 'audio=...'.",
    )
    p.add_argument(
        "--monitor-source",
        help=(
            "Override the system monitor. Linux: sink name (we append '.monitor') "
            "or already a '<sink>.monitor'. macOS: virtual loopback NAME (e.g. "
            "'BlackHole 2ch') or index (':1'). Windows: 'audio=...'."
        ),
    )
    p.add_argument(
        "--list-sources", action="store_true",
        help="List available audio devices and exit.",
    )
    p.add_argument(
        "--pick-devices", action="store_true",
        help="Force the interactive device picker (mic + system audio) even "
        "if devices are already configured, with a 3s signal test. The "
        "choice is saved by name in config.toml.",
    )
    p.add_argument(
        "--setup-macos-audio", action="store_true",
        help="macOS: one-command audio setup — installs BlackHole if missing, "
        "creates the 'Jarvis Multi-Output' device (speakers + BlackHole), "
        "verifies it and saves the config. Then every session switches the "
        "system output automatically and restores it at the end.",
    )
    p.add_argument(
        "--no-mic", action="store_true",
        help="Do not capture microphone ('you'). Useful for tests where you only "
        "want to record system audio (e.g. testing diarization on "
        "a YouTube podcast without your voice polluting the 'others' side). "
        "Mutually exclusive with --no-system.",
    )
    p.add_argument(
        "--no-system", action="store_true",
        help="Do not capture system audio ('others'). Useful for pure dictation "
        "/ recorded monologue. Mutually exclusive with --no-mic.",
    )
    p.add_argument(
        "--device", choices=["auto", "cuda", "cpu"],
        help="Override the compute device. Default: auto (cuda if a GPU is present, else cpu).",
    )
    p.add_argument(
        "--cpu", action="store_true",
        help="Shortcut for --device cpu. Useful for MacBooks and PCs without GPU. "
        "If --cpu-threads is not passed, uses all available cores.",
    )
    p.add_argument(
        "--cpu-threads", type=int,
        help="Number of threads for CPU inference (Whisper + pyannote). "
        "0 or absent = autodetect (os.cpu_count()). Only applied when the "
        "effective device is CPU.",
    )
    p.add_argument(
        "--compute-type",
        help="Override faster-whisper compute_type (float16, int8_float16, int8, float32...).",
    )
    p.add_argument("--model", help="Override the model (large-v3, medium, small, base, tiny).")
    p.add_argument(
        "--whisper-backend", choices=["auto", "faster", "mlx"],
        help=(
            "Transcription engine. 'auto' (default) picks 'mlx' on macOS "
            "Apple Silicon when `mlx-whisper` is installed (runs on the M-series "
            "GPU via unified memory) and 'faster' (CTranslate2) everywhere else. "
            "'mlx' is macOS-only; on Linux/Windows it errors out."
        ),
    )
    p.add_argument(
        "--names",
        help=(
            "Proper nouns or key terms separated by comma (e.g. 'Jacobo, María, BIZSYS'). "
            "Injected into Whisper's initial_prompt to improve recognition "
            "of foreign-language names without polluting the domain."
        ),
    )
    p.add_argument(
        "--names-file",
        help="File with one name/term per line. Accumulated with --names.",
    )
    p.add_argument(
        "--diarize", choices=["noop", "pyannote", "whisperx"],
        help="Diarization backend at session close. Default: the one from the TOML "
        "config (diarize.backend) or 'noop' if not defined. "
        "'pyannote' requires `pip install pyannote.audio` + HF token. "
        "'whisperx' is a re-pass at close with word-level alignment + "
        "integrated diarization (better for overlap, ~1.5-2× audio duration "
        "on CPU; installed via the same `./scripts/setup.sh`).",
    )
    p.add_argument(
        "--num-speakers", type=int, default=None,
        help="Hint for the diarization backend (pyannote and whisperx): EXACT "
        "number of OTHER people on the 'others' side (you are auto-counted as "
        "1 on the mic side, so a 1:1 with a client = 1). Use ONLY if you know "
        "it for sure (recurring standup with known attendance). "
        "Default: auto-detect — the norm for meetings where you don't know "
        "the count until the end.",
    )
    p.add_argument(
        "--min-speakers", type=int, default=None,
        help="Hint for the diarization backend (pyannote and whisperx): LOWER "
        "bound on the number of speakers in 'others' (useful if you know "
        "there will be at least N). Default: no bound.",
    )
    p.add_argument(
        "--max-speakers", type=int, default=None,
        help="Hint for the diarization backend (pyannote and whisperx): UPPER "
        "bound on the number of speakers in 'others' (useful to cap the max "
        "team size, e.g. 8). Default: no bound. Improves accuracy without "
        "needing the exact number.",
    )
    p.add_argument(
        "--diarize-device", choices=["auto", "cuda", "cpu", "mps"],
        help="Device for pyannote (only if --diarize=pyannote). "
        "Default: auto (cuda if an NVIDIA GPU is present; cpu on Mac as a "
        "conservative choice). On Apple Silicon you can try 'mps' (experimental; "
        "see the torch+M4 bug caveat in the README). If it fails at runtime, "
        "Jarvis automatically falls back to CPU without aborting the session.",
    )
    p.add_argument(
        "--re-finalize", metavar="SESSION_ID",
        help=(
            "Standalone mode: regenerate MD/TXT/SRT for an existing session "
            "applying the mapping from `<session>.speakers.toml` (if you "
            "edited it). Does not re-transcribe or re-diarize."
        ),
    )
    p.add_argument(
        "--set-title", metavar="SESSION_ID",
        help=(
            "Standalone mode: set / update `metadata.meeting_title` for an "
            "existing SESSION_ID and regenerate MD/TXT/SRT so the title "
            "appears in the H1 of the transcript and in the RAG planner. "
            "The value comes from `--title \"...\"`; if `--title` is omitted, "
            "Jarvis prompts on stdin (only when it's a TTY). Use "
            "`--title \"\"` to clear an existing title. Useful for sessions "
            "you recorded without a title at the start and want to label "
            "later. Hint: run `--reindex` afterwards if you want the new "
            "title to flow into the RAG index too."
        ),
    )
    p.add_argument(
        "--recover-sessions", action="store_true",
        help=(
            "Standalone mode: find ghost sessions (recordings interrupted by "
            "a crash: master WAVs present but no session JSON). Lists them "
            "and, on a TTY, offers per-session actions: [t]ranscribe (rebuild "
            "the full session from the masters), [d]iscard, [s]kip. Honors "
            "--model / --whisper-backend / --cpu / --lang / --diarize."
        ),
    )
    p.add_argument(
        "--recover-transcribe", metavar="SESSION_ID",
        help="Standalone mode: rebuild one ghost session from its masters "
        "(transcribe + diarize + finalize). Non-interactive.",
    )
    p.add_argument(
        "--recover-discard", metavar="SESSION_ID",
        help="Standalone mode: delete one ghost session folder.",
    )
    p.add_argument(
        "--recover-discard-all", action="store_true",
        help="Standalone mode: delete every ghost session found. Use with care.",
    )
    p.add_argument(
        "--export-obsidian", metavar="SESSION_ID",
        help=(
            "Standalone mode: write a structured markdown note for the "
            "given session into your Obsidian vault. Reads "
            "`<session>.summary.md`, `<session>.decisions.json`, "
            "`<session>.action_items.json` and `<session>.speakers.toml`; "
            "renders YAML frontmatter, a summary callout, participants, "
            "decisions, action items in Obsidian-Tasks syntax, and the "
            "transcript embedded according to "
            "`[export.obsidian].transcript_mode` (default `collapsed`). "
            "Speaker names are canonicalized through "
            "`~/.config/jarvis/people.toml` so the same person shows up "
            "as a single node in Obsidian's graph view. Per-person stub "
            "notes are created under `<vault>/<subfolder>/People/` the "
            "first time each name is seen; existing person notes are "
            "left untouched so you can hand-curate them. The vault "
            "defaults to `[export.obsidian].vault_path` "
            "(~/obsidian_vault) — override per call with `--vault PATH`. "
            "Source files in `~/Jarvis_Logs` are never modified."
        ),
    )
    p.add_argument(
        "--vault", metavar="PATH",
        help=(
            "Override `[export.obsidian].vault_path` for this run. "
            "Useful with `--export-obsidian` to write to a scratch vault "
            "for testing. Accepts `~` and resolves to an absolute path."
        ),
    )
    p.add_argument(
        "--export-obsidian-all", action="store_true",
        help=(
            "Standalone mode: export every session under `paths.sessions_dir` "
            "to your Obsidian vault in a single batch (shares one filesystem "
            "scan, one people-catalog read, and one vault setup across the "
            "whole run). Honors `--since YYYY-MM-DD` / `--until YYYY-MM-DD` "
            "to scope by date and `--limit N` to cap the count (the same "
            "filters `--list-sessions` uses). Pair with `--vault PATH` to "
            "write to a scratch vault. Per-session failures are logged at "
            "the end and don't stop the rest of the batch."
        ),
    )
    p.add_argument(
        "--export-architecture", metavar="SESSION_ID",
        help=(
            "Standalone mode: write ONLY a standalone architecture note for "
            "SESSION_ID into `<vault>/<subfolder>/Architecture/`. The note "
            "links back to the meeting note via a wikilink and NEVER creates "
            "or rewrites the meeting / people / daily / topic notes, so it is "
            "safe to use alongside an already-organized vault (no duplication "
            "or reorganization). Skipped (no file) when the session has no "
            "architecture content — generate it first with `--architecture`."
        ),
    )
    p.add_argument(
        "--export-architecture-all", action="store_true",
        help=(
            "Standalone mode: run --export-architecture for every session "
            "under `paths.sessions_dir`. Honors `--since` / `--until` / "
            "`--limit` and `--vault PATH`. Sessions without architecture "
            "content are skipped. Only writes standalone Architecture notes; "
            "existing meeting notes are left untouched."
        ),
    )
    p.add_argument(
        "--reprocess-whisperx", metavar="SESSION_ID",
        help=(
            "Standalone mode: re-transcribe `<session>.mic.wav` + "
            "`<session>.others.wav` with WhisperX (word-level alignment + "
            "integrated diarization), merge them by timestamp and regenerate "
            "all outputs (.md/.txt/.srt/.json/.metrics.json). "
            "Useful if the original session ran without --diarize whisperx or "
            "if diarization failed and you want to retry it with "
            "better quality without losing the WAVs. "
            "Use --num-speakers/--min-speakers/--max-speakers hints to "
            "guide pyannote over the `others.wav`."
        ),
    )
    p.add_argument(
        "--reprocess-pyannote", metavar="SESSION_ID",
        help=(
            "Standalone mode: reload segments from `<session>.json`, run the "
            "pyannote diarizer on `<session>.others.wav` only (no re-transcription), "
            "and regenerate MD/TXT/SRT/JSON/.metrics.json — same as live "
            "`--diarize pyannote` at session close. Requires HF_TOKEN and "
            "`others.wav`. Use --num-speakers/--min-speakers/--max-speakers as hints. "
            "Mutually exclusive with --reprocess-whisperx."
        ),
    )
    p.add_argument(
        "--label-speakers", metavar="SESSION_ID",
        help=(
            "Interactive mode: opens a `rich` TUI that lists the "
            "detected SPEAKER_XX, lets you play representative "
            "fragments (via ffplay) and assign real names that are "
            "saved to `<session>.speakers.toml`. On exit it offers to run "
            "--re-finalize automatically to regenerate MD/TXT/SRT with "
            "the names."
        ),
    )
    p.add_argument(
        "--migrate-sessions", action="store_true",
        help=(
            "Standalone mode: migrate sessions from the flat legacy layout "
            "(sessions_dir/<id>.*) to the current nested layout "
            "(sessions_dir/<id>/<id>.*). Idempotent; already-migrated "
            "sessions are ignored. As of 2026-05-19 new sessions are "
            "saved nested by default."
        ),
    )
    p.add_argument(
        "--archive-audio", action="store_true",
        help=(
            "Standalone mode: move WAVs of sessions older than "
            "`audio_archive_after_days` to `audio_archive_dir` as Opus "
            "(YYYY-MM/<id>/), and delete month folders older than "
            "`audio_archive_keep_months`. Combine with --dry-run to preview. "
            "Also runs automatically at session close when the dir is set."
        ),
    )
    p.add_argument(
        "--restore-audio", metavar="SESSION_ID",
        help="Standalone mode: decode an archived session's Opus back to WAV in its folder.",
    )
    p.add_argument(
        "--list-sessions", action="store_true",
        help=(
            "Standalone mode: list every session under sessions_dir with "
            "title, duration, speaker count, and a status grid showing "
            "whether each one is labeled (L), summarized (S) and indexed "
            "into the RAG (I). Pairs naturally with --set-title to find "
            "untitled sessions, and with --label-speakers / --summarize / "
            "--reindex for the rest of the workflow. Honors --since/--until "
            "(YYYY-MM-DD) to scope by date, --limit N to cap the rows, "
            "and the --unlabeled/--untitled/--unsummarized/--unindexed "
            "filters to focus on pending work. Add --json to emit a "
            "machine-readable array for scripting."
        ),
    )
    p.add_argument(
        "--all", action="store_true",
        help=(
            "Modifier for --list-sessions: show every session regardless "
            "of --limit. Equivalent to `--limit 0`. Other commands ignore it."
        ),
    )
    p.add_argument(
        "--limit", type=int, default=30,
        help=(
            "Cap the number of rows in --list-sessions (most recent first). "
            "Default: 30. Use 0 or --all for no cap."
        ),
    )
    p.add_argument(
        "--unlabeled", action="store_true",
        help=(
            "Filter for --list-sessions: only show sessions whose speakers "
            "have not been assigned real names yet (`.speakers.toml` is "
            "missing or empty). Useful to find what is still pending."
        ),
    )
    p.add_argument(
        "--untitled", action="store_true",
        help=(
            "Filter for --list-sessions: only show sessions whose "
            "`metadata.meeting_title` is empty. Pairs with --set-title."
        ),
    )
    p.add_argument(
        "--unsummarized", action="store_true",
        help=(
            "Filter for --list-sessions: only show sessions without a "
            "`<id>.summary.md` (post-session LLM summary not yet run)."
        ),
    )
    p.add_argument(
        "--unindexed", action="store_true",
        help=(
            "Filter for --list-sessions: only show sessions NOT present in "
            "the RAG index. If the RAG index does not exist yet, every "
            "session is reported as unindexed."
        ),
    )
    p.add_argument(
        "--with", dest="with_name", default="", metavar="NAME",
        help=(
            "Filter for --list-sessions: only show sessions where NAME is "
            "a participant. Aliases from `~/.config/jarvis/people.toml` are "
            "resolved, so `--with bob` matches a session labeled with "
            "either 'Bob' or 'Robert' if Robert is registered as an "
            "alias. Case-insensitive."
        ),
    )
    p.add_argument(
        "--list-people", action="store_true",
        help=(
            "Standalone mode: print the cross-session people catalog "
            "(`~/.config/jarvis/people.toml` by default) as a table — "
            "slug, canonical name, aliases, sample_count and first_seen. "
            "Pairs with --json to emit a machine-readable array. Useful "
            "to audit who is registered before running `--with NAME`."
        ),
    )
    p.add_argument(
        "--recompute-people", action="store_true",
        help=(
            "Standalone mode: zero out `sample_count`/`first_seen`/"
            "`last_seen` for every entry in people.toml, then recompute "
            "them by scanning every `<id>.speakers.toml` under "
            "sessions_dir. Idempotent — safe to run any time you suspect "
            "drift (after bulk imports, mass relabeling, or hand-edits). "
            "Does NOT add new people; only refreshes counters of entries "
            "already in the catalog."
        ),
    )
    p.add_argument(
        "--learn-voices", action="store_true",
        help=(
            "Standalone mode (§3.9 Block B): build/update the voice "
            "fingerprint store (`~/.config/jarvis/voices/`) from sessions you "
            "ALREADY labeled. Scans every session with a `<id>.speakers.toml` "
            "+ `<id>.others.wav`, embeds each named SPEAKER_XX and folds it "
            "into that person's centroid. After this, new sessions auto-match "
            "known voices. Combine with --rebuild to wipe and re-embed (needed "
            "after changing the embedding model)."
        ),
    )
    p.add_argument(
        "--list-voices", action="store_true",
        help=(
            "Standalone mode: print the enrolled voice fingerprints "
            "(person, samples, model). Pairs with --json."
        ),
    )
    p.add_argument(
        "--forget-voice", metavar="NAME",
        help=(
            "Standalone mode: remove a person's voice enrollment (the "
            "`<slug>.npy` + manifest entry + clears Person.voice_id). "
            "Accepts a canonical name, alias, or slug."
        ),
    )
    p.add_argument(
        "--voiceid", choices=["on", "off"], default=None,
        help=(
            "Per-run override for automatic voice recognition at session "
            "close. 'on' forces it even if [diarize.voiceid].enabled = false; "
            "'off' disables it for this run. Default: follow the config."
        ),
    )
    p.add_argument(
        "--json", action="store_true",
        help=(
            "Emit machine-readable JSON instead of the human table. "
            "Currently applies to --list-sessions."
        ),
    )
    p.add_argument(
        "--dry-run", action="store_true",
        help="Combined with --migrate-sessions / --archive-audio: shows what would be moved without touching disk.",
    )
    p.add_argument(
        "--llm-smoke", metavar="PROMPT", nargs="?", const="Say 'hello world' and nothing else.",
        help=(
            "Standalone mode: send a short PROMPT to the LLM configured under "
            "[llm] (default: 'Say hello world'), print the response with "
            "token/cost stats, and exit. Useful to verify your provider "
            "(OpenRouter / OpenAI / Ollama / vLLM / LM Studio / ...) is "
            "wired correctly. Does NOT touch audio."
        ),
    )
    p.add_argument(
        "--summarize", metavar="SESSION_ID",
        help=(
            "Standalone mode: run the post-session summarize pipeline (§5.18) "
            "on SESSION_ID, then exit. Honors the idempotency hash: skips if "
            "the transcript hasn't changed. Use --re-summarize to force."
        ),
    )
    p.add_argument(
        "--re-summarize", metavar="SESSION_ID",
        help=(
            "Like --summarize but ignores the idempotency hash and re-runs "
            "even if the transcript hasn't changed. Useful after editing the "
            "system prompt, switching models, or improving the transcript "
            "with --re-finalize."
        ),
    )
    p.add_argument(
        "--architecture", metavar="SESSION_ID",
        help=(
            "Standalone mode: generate or regenerate only "
            "`<session>.architecture.md` and `<session>.architecture.json` "
            "for SESSION_ID. Reads the existing transcript/summary artifacts "
            "as context but does not rewrite summaries, decisions, action "
            "items, topics, hashes, RAG, or Obsidian notes. Use this to add "
            "or refresh architecture artifacts: --summarize won't regenerate "
            "them for an already-summarized session (its hash matches and the "
            "run is skipped)."
        ),
    )
    p.add_argument(
        "--architecture-all", action="store_true",
        help=(
            "Standalone mode: run --architecture for every session under "
            "`paths.sessions_dir`. Useful to backfill architecture artifacts "
            "for older sessions without modifying existing summaries or exports. "
            "Sessions that already have `<session>.architecture.json` are "
            "skipped (no LLM call); pass --force to regenerate them."
        ),
    )
    p.add_argument(
        "--no-summarize", action="store_true",
        help=(
            "Skip the auto-trigger of the summarize pipeline at session "
            "close, regardless of `[summarize] auto` in config. Useful for "
            "throwaway test recordings when auto is enabled globally."
        ),
    )
    p.add_argument(
        "--auto-summarize", action="store_true",
        help=(
            "Force the summarize pipeline to run at the end of THIS "
            "recording session, even when `[summarize] auto = false` "
            "(the default). Useful for monologues / quick recordings "
            "where you don't need speaker labeling. Wins over --no-summarize."
        ),
    )
    p.add_argument(
        "--llm-preset", metavar="NAME",
        help=(
            "Apply a named LLM preset (overrides [llm.openai_compat] for "
            "this run). Examples: 'openrouter-claude', 'gemini-flash', "
            "'openai-mini', 'ollama'. See `--list-llm-presets` for the full "
            "catalogue, or define your own under [llm.presets.<name>] in "
            "~/.config/jarvis/config.toml."
        ),
    )
    p.add_argument(
        "--list-llm-presets", action="store_true",
        help=(
            "List all LLM presets (built-in + custom from your TOML) and exit."
        ),
    )
    p.add_argument(
        "--list-skills", action="store_true",
        help="List all LLM skills/prompts (built-in + ~/.config/jarvis/skills) and exit.",
    )
    p.add_argument(
        "--run-skill", nargs=2, metavar=("SKILL", "SESSION_ID"),
        help="Run an arbitrary Markdown skill by name on a session transcript and exit.",
    )
    p.add_argument(
        "--ask", metavar="QUESTION",
        help=(
            "RAG mode (§5.19): answer QUESTION using semantic search across "
            "ALL of your past meetings. Pipeline: LEANN retrieves top-K "
            "chunks → configured LLM composes an answer with inline source "
            "citations → prints to stdout. Honors --llm-preset to switch "
            "model on a per-call basis. Exits 1 on RAG/LLM failures."
        ),
    )
    p.add_argument(
        "--search", metavar="QUERY",
        help=(
            "RAG debug mode (§5.19): run a semantic search across indexed "
            "sessions and print the top-K matches verbatim, WITHOUT calling "
            "any LLM. Useful to validate retrieval before paying for an "
            "answer, or to script downstream tooling."
        ),
    )
    p.add_argument(
        "--k", type=int, default=None,
        help=(
            "Override the number of chunks retrieved by --ask / --search. "
            "Defaults to `[rag] top_k` from config (typically 12)."
        ),
    )
    p.add_argument(
        "--since", metavar="YYYY-MM-DD", default=None,
        help=(
            "Restrict --ask / --search to chunks from sessions on or after "
            "this ISO date. Useful for `--ask 'what did we decide today?' "
            "--since $(date +%%Y-%%m-%%d)`. Combine with --until for a range."
        ),
    )
    p.add_argument(
        "--until", metavar="YYYY-MM-DD", default=None,
        help=(
            "Restrict --ask / --search to chunks from sessions on or before "
            "this ISO date."
        ),
    )
    p.add_argument(
        "--session", metavar="SESSION_ID", default=None,
        dest="ask_session",
        help=(
            "Restrict --ask / --search to a single session. The most "
            "aggressive filter — use to drill into one meeting."
        ),
    )
    p.add_argument(
        "--type", choices=["summary", "decision", "action_item", "transcript"],
        default=None, dest="chunk_type",
        help=(
            "Restrict --ask / --search to one chunk type. Massively boosts "
            "precision for queries like `--ask 'list action items' "
            "--type action_item` (skips noisy transcript turns)."
        ),
    )
    p.add_argument(
        "--speaker", "--person", metavar="NAME", default=None, dest="person",
        help=(
            "Restrict --ask / --search to chunks where NAME appears as a "
            "speaker (in transcripts), assignee (in action items), or "
            "owner (in decisions). Matched case-insensitively, with a "
            "substring fallback against the chunk body. Use the canonical "
            "name (e.g. `--speaker 'Alice Smith'`); when --ask runs with "
            "the LLM planner enabled it can normalize short names "
            "automatically. Combine with --since for time-bounded queries "
            "like `--ask 'what did Bob commit to' --speaker Bob --since "
            "$(date -d '7 days ago' +%%F)`."
        ),
    )
    p.add_argument(
        "--wide", action="store_true", dest="wide",
        help=(
            "Wide mode (§5.19): skip chunked retrieval entirely and "
            "feed the LLM the FULL transcript(s) of the session(s) "
            "matching the active filters (most recent first). Use for "
            "generic questions like `--ask 'resumime todo lo de hoy' "
            "--wide --since $(date +%%F)` where the planner can't pick "
            "good chunks. Cost: more input tokens (~5k-20k per session "
            "transcript). Honors `[rag] wide_max_sessions` / "
            "`wide_max_chars` to cap the budget. Independently of this, "
            "Jarvis auto-falls-back to wide when chunked retrieval "
            "returns nothing — see `[rag] wide_fallback`."
        ),
    )
    p.add_argument(
        "--no-plan", action="store_true", dest="no_plan",
        help=(
            "Disable the LLM query planner (§5.19) for this --ask call. "
            "By default the planner reads your question and auto-applies "
            "filters like `type=decision` or `since=today`, so you can ask "
            "`--ask 'qué decidimos hoy?'` without --type or --since. "
            "Pass --no-plan to force the literal question + only the "
            "filters you specified on the CLI (deterministic, ~150 ms "
            "faster, no extra LLM call)."
        ),
    )
    p.add_argument(
        "--show-plan", action="store_true", dest="show_plan",
        help=(
            "Print the planner's resolved plan (rewritten query, applied "
            "filters, reasoning) above the answer. Useful for debugging "
            "'why did the planner ignore my question's date?' situations."
        ),
    )
    p.add_argument(
        "--reindex", action="store_true",
        help=(
            "Rebuild the RAG index (§5.19) from every session under "
            "`paths.sessions_dir`. By default does an incremental rebuild: "
            "skips chunks already present. Combine with `--rebuild` to nuke "
            "the index and re-embed from scratch (slow, useful after "
            "changing the embedding model)."
        ),
    )
    p.add_argument(
        "--rebuild", action="store_true",
        help=(
            "When used with `--reindex`, deletes the existing index files "
            "before rebuilding. When used with `--learn-voices`, wipes the "
            "voice store before re-embedding (needed after changing the "
            "embedding model). No effect on its own."
        ),
    )
    p.add_argument(
        "--config",
        help=(
            "Path to a config TOML file. Default: ~/.config/jarvis/config.toml "
            "if it exists (not required)."
        ),
    )
    p.add_argument(
        "--init-config", action="store_true",
        help="Create a commented template at the config path and exit.",
    )
    p.add_argument(
        "--force", action="store_true",
        help=(
            "Force overwrite/regeneration. With --init-config: overwrite an "
            "existing config. With --architecture-all: regenerate sessions "
            "that already have architecture artifacts instead of skipping them."
        ),
    )
    p.add_argument(
        "--no-confirm", action="store_true",
        help="Do not prompt interactively (use defaults or flags).",
    )
    return p.parse_args()


def _apply_llm_preset(cfg: Config, preset_name: str) -> None:
    apply_llm_preset(cfg, preset_name)


def _ask_language(default: str) -> str:
    try:
        raw = input(f"Language (es/en/auto) [{default}]: ").strip().lower()
    except EOFError:
        return default
    return raw if raw in ("es", "en", "auto") else default


def _ask_proper_nouns(cfg: Config) -> None:
    """Optionally ask for proper nouns / terms to improve ASR."""
    try:
        raw = input(
            "Proper nouns / terms (comma-separated, optional): "
        ).strip()
    except EOFError:
        return
    if not raw:
        return
    names = _split_names(raw)
    if names:
        cfg.whisper.proper_nouns = names


# Official defaults that auto-tune is willing to overwrite WHEN the
# user did NOT override them. If we change the dataclass defaults in
# the future, update this list as well so the preset keeps making
# sense.
_WHISPERX_AUTOTUNE_TRIGGERS = {
    "whisper.model_size": "large-v3",
    "audio.min_silence_ms": 700,
    "audio.max_chunk_ms": 30000,
}


def _skip_live_whisper(args: argparse.Namespace, cfg: Config) -> bool:
    """True when live Whisper would only be throwaway work for WhisperX.

    `--mode single` records master WAVs without VAD chunks. `--diarize whisperx`
    then re-transcribes those WAVs at close and *replaces* every live segment.
    Loading faster-whisper during the session (or for a one-shot pass over the
    masters) only burns VRAM; language for WhisperX comes from `--lang` / config.
    """
    return args.mode == "single" and cfg.diarize.backend == "whisperx"


def _apply_whisperx_autotune(
    cfg: Config, printer, *, skip_live: bool = False
) -> None:
    """Apply the `live snappy` preset when backend=whisperx AND the user did not override.

    Rationale: with WhisperX the final `.md` is regenerated at close
    using `large-v3` over the full WAV, so the LIVE pipeline only needs
    to be "good enough" for on-screen feedback. We drop to `medium` +
    aggressive VAD for 3× responsiveness without affecting the quality
    of the final output.

    When ``skip_live`` is set (``--mode single`` + WhisperX), the live
    model never loads, so we skip the medium/VAD drops and only ensure
    the close re-pass stays on large-v3.

    Respects any user override (config.toml or CLI flags):
    if you passed `--model large-v3` with `--diarize whisperx`, it is
    left untouched.
    """
    if cfg.diarize.backend != "whisperx":
        return

    ov = cfg.user_overrides
    applied: list[str] = []

    if not skip_live:
        if ("whisper.model_size" not in ov
                and cfg.whisper.model_size == _WHISPERX_AUTOTUNE_TRIGGERS["whisper.model_size"]):
            cfg.whisper.model_size = "medium"
            applied.append("whisper.model_size: large-v3 → medium")

        if ("audio.min_silence_ms" not in ov
                and cfg.audio.min_silence_ms == _WHISPERX_AUTOTUNE_TRIGGERS["audio.min_silence_ms"]):
            cfg.audio.min_silence_ms = 400
            applied.append("audio.min_silence_ms: 700 → 400")

        if ("audio.max_chunk_ms" not in ov
                and cfg.audio.max_chunk_ms == _WHISPERX_AUTOTUNE_TRIGGERS["audio.max_chunk_ms"]):
            cfg.audio.max_chunk_ms = 10000
            applied.append("audio.max_chunk_ms: 30000 → 10000")

    # Make sure the re-pass uses large-v3 even if live dropped to medium.
    # If `whisperx.model = "auto"` (default), it inherits
    # `whisper.model_size`, which we just dropped to medium → force
    # explicit large-v3 to preserve re-pass quality, which is precisely
    # the preset's rationale.
    if ("diarize.whisperx.model" not in ov
            and cfg.diarize.whisperx.model in ("auto", "")):
        cfg.diarize.whisperx.model = "large-v3"
        applied.append("diarize.whisperx.model: auto → large-v3 (full-quality re-pass)")

    if applied:
        if skip_live:
            printer("⚡ WhisperX: no live model; close re-pass uses large-v3.")
        else:
            printer("⚡ WhisperX auto-tune: 'live snappy' preset (re-pass at close restores quality).")
        for a in applied:
            printer(f"   • {a}")
        printer(
            "   To disable it, set explicit values in ~/.config/jarvis/config.toml "
            "or via CLI flag."
        )


def _apply_args(cfg: Config, args: argparse.Namespace) -> None:
    ov = cfg.user_overrides
    if args.lang:
        cfg.whisper.language = args.lang
        ov.add("whisper.language")
    if args.me:
        cfg.speakers.me = args.me
        ov.add("speakers.me")
    if args.device:
        cfg.whisper.device = args.device
        ov.add("whisper.device")
    # `--cpu` is a shortcut: it only prevails if the user did not pass an
    # explicit --device. We also propagate it to pyannote to emulate the
    # "no-GPU" experience of a Mac/laptop without NVIDIA (unless the user
    # sets an explicit --diarize-device to something else, in which case
    # that wins).
    if args.cpu and not args.device:
        cfg.whisper.device = "cpu"
        ov.add("whisper.device")
        if not args.diarize_device:
            cfg.diarize.pyannote.device = "cpu"
            ov.add("diarize.pyannote.device")
        # WhisperX (faster-whisper + wav2vec2 + pyannote) uses A LOT of VRAM
        # with large-v3 + batch_size=8 (~6-8 GB). If the user explicitly
        # asked for CPU everywhere, respect it and don't accidentally fall
        # back to CUDA.
        if cfg.diarize.whisperx.device == "auto":
            cfg.diarize.whisperx.device = "cpu"
            ov.add("diarize.whisperx.device")
    if args.compute_type:
        cfg.whisper.compute_type = args.compute_type
        ov.add("whisper.compute_type")
    if args.cpu_threads is not None:
        if args.cpu_threads < 0:
            print("❌ --cpu-threads must be >= 0.")
            sys.exit(2)
        cfg.whisper.cpu_threads = args.cpu_threads
        ov.add("whisper.cpu_threads")
        # Also propagate to pyannote for consistency: if the user asks for
        # N threads on CPU, they'll want it for both Whisper and diarization.
        cfg.diarize.pyannote.cpu_threads = args.cpu_threads
        ov.add("diarize.pyannote.cpu_threads")
    if args.model:
        cfg.whisper.model_size = args.model
        ov.add("whisper.model_size")
    if getattr(args, "whisper_backend", None):
        cfg.whisper.backend = args.whisper_backend
        ov.add("whisper.backend")
    if args.diarize:
        cfg.diarize.backend = args.diarize
        ov.add("diarize.backend")
    if args.num_speakers is not None and args.num_speakers > 0:
        cfg.diarize.pyannote.num_speakers = args.num_speakers
        ov.add("diarize.pyannote.num_speakers")
    if args.min_speakers is not None and args.min_speakers > 0:
        cfg.diarize.pyannote.min_speakers = args.min_speakers
        ov.add("diarize.pyannote.min_speakers")
    if args.max_speakers is not None and args.max_speakers > 0:
        cfg.diarize.pyannote.max_speakers = args.max_speakers
        ov.add("diarize.pyannote.max_speakers")
    if args.diarize_device:
        cfg.diarize.pyannote.device = args.diarize_device
        ov.add("diarize.pyannote.device")

    names: list[str] = list(cfg.whisper.proper_nouns)
    if args.names:
        names.extend(_split_names(args.names))
    if args.names_file:
        try:
            with open(args.names_file, encoding="utf-8") as f:
                for line in f:
                    cleaned = line.strip()
                    if cleaned and not cleaned.startswith("#"):
                        names.append(cleaned)
        except OSError as e:
            print(f"⚠️  Could not read {args.names_file}: {e}")
    # Deduplicate preserving order.
    seen: set[str] = set()
    deduped: list[str] = []
    for n in names:
        if n not in seen:
            seen.add(n)
            deduped.append(n)
    cfg.whisper.proper_nouns = deduped


def _split_names(raw: str) -> list[str]:
    """Accept ',' or ';' as separators and strip whitespace."""
    parts: list[str] = []
    for chunk in raw.replace(";", ",").split(","):
        cleaned = chunk.strip()
        if cleaned:
            parts.append(cleaned)
    return parts


def _print_sources(
    sources: AudioSources, enable_mic: bool = True, enable_system: bool = True
) -> None:
    if enable_mic:
        print(f"🎤 Mic:     {sources.mic_device_name}  [{sources.mic_format}]")
    else:
        print("🎤 Mic:     (disabled: --no-mic)")
    if enable_system:
        print(f"🔊 System:  {sources.monitor_device_name}  [{sources.monitor_format}]")
    else:
        print("🔊 System:  (disabled: --no-system)")


def _print_device_banner(cfg: Config) -> None:
    """Print an info line with the effective device and why it was chosen.

    Call this AFTER `setup_cuda_libs()` so that GPU detection can find
    the CUDA libs. The reason helps the user understand when "auto"
    fell back to CPU (no GPU) vs when they explicitly forced something.

    Whisper-backend aware: when `cfg.whisper.backend` resolves to ``mlx``
    we show the MLX/MPS line up front so users don't get the misleading
    ``cpu · int8`` banner before the ``Loading [mlx-whisper] (mps, ...)``
    line that follows from the Transcriber. We also surface the pyannote
    device so it's obvious whether ALL of the pipeline is on the GPU.
    """
    from .whisper_backends.base import _autodetect_backend

    backend_choice = (cfg.whisper.backend or "auto").strip().lower()
    if backend_choice == "auto":
        backend_choice = _autodetect_backend()

    if backend_choice == "mlx":
        # MLX runs on the Apple Silicon GPU via unified memory. Precision
        # is encoded in the model repo; cpu_threads doesn't apply.
        diar_dev = cfg.diarize.pyannote.device
        if diar_dev == "auto":
            diar_dev = "mps" if cfg.diarize.backend == "pyannote" else "cpu"
        print(
            f"⚙️  Device:  mlx-whisper on mps (Apple Silicon GPU) · "
            f"pyannote on {diar_dev}"
        )
        return

    device, ctype = resolve_device(cfg.whisper)
    requested = cfg.whisper.device  # "auto" | "cuda" | "cpu"

    if device == "cuda":
        gpu_name, vram_mb = detect_gpu_info()
        gpu_desc = gpu_name or "NVIDIA GPU"
        vram_desc = f", {vram_mb // 1024} GB" if vram_mb else ""
        reason = "auto-detected" if requested == "auto" else "forced by --device cuda"
        print(f"⚙️  Device:  cuda · {gpu_desc}{vram_desc} · compute={ctype} ({reason})")
    else:
        threads = resolve_cpu_threads(cfg.whisper)
        if requested == "auto":
            reason = "no NVIDIA GPU available"
        elif requested == "cpu":
            reason = "forced by --cpu / --device cpu"
        else:
            reason = f"resolved from '{requested}'"
        print(f"⚙️  Device:  cpu · {threads} threads · compute={ctype} ({reason})")


def _pick_from(label: str, options: list[str], default: str) -> str | None:
    """Numbered picker for a device. Returns the selected name, or None
    if the user chose the default."""
    if not options:
        print(f"⚠️  No {label}s available.")
        return None
    print(f"\n{label}:")
    for i, opt in enumerate(options, 1):
        mark = "  ← default" if opt == default else ""
        print(f"  [{i}] {shorten_pactl_name(opt)}{mark}")
    while True:
        try:
            raw = input(
                f"{label} [Enter=default, number, or substring]: "
            ).strip()
        except EOFError:
            return None
        if not raw:
            return None
        if raw.isdigit():
            idx = int(raw) - 1
            if 0 <= idx < len(options):
                return options[idx]
            # macOS specs are 0-based device indexes (":N  Name"): when the
            # digit is out of the 1-based menu range, try it as a device index.
            spec = f":{raw}  "
            matches = [o for o in options if o.startswith(spec)]
            if len(matches) == 1:
                return matches[0]
            print(f"  number out of range (1..{len(options)}).")
            continue
        # substring
        needle = raw.lower()
        matches = [o for o in options if needle in o.lower()]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            print("  no matches, try something else.")
            continue
        print("  ambiguous, multiple matches:")
        for m in matches:
            print(f"    {shorten_pactl_name(m)}")
        print("  be more specific or use the number.")


def _interactive_pick_devices(args: argparse.Namespace, cfg=None) -> None:
    """Interactive device selection before a live recording.

    Linux: shows pactl defaults and asks whether to change them.
    macOS: same idea with avfoundation devices, plus a 3s signal test and
    persistence by NAME into config.toml ([audio] mic_device_name /
    monitor_device_name) so the choice survives avfoundation index shifts.

    Skips the side disabled by --no-mic / --no-system. Forced entirely by
    --pick-devices (which also bypasses --no-confirm).
    """
    if args.pick_devices:
        pass  # explicit request: run even with --no-confirm
    elif args.no_confirm:
        return
    if platform.system() == "Linux":
        _interactive_pick_devices_linux(args)
    elif platform.system() == "Darwin":
        _interactive_pick_devices_macos(args, cfg)


def _interactive_pick_devices_linux(args: argparse.Namespace) -> None:
    """If the platform supports it and flags are missing, show defaults and ask
    whether to change them. Modifies args.mic_source / args.monitor_source if
    the user picks something other than the default. Skips the side disabled
    by flags."""
    if platform.system() != "Linux":
        return
    try:
        mics, sinks, default_mic, default_sink = list_pactl_devices()
    except Exception:
        return

    ask_mic = not args.mic_source and not args.no_mic
    ask_mon = not args.monitor_source and not args.no_system
    if not ask_mic and not ask_mon:
        return

    print()
    if ask_mic:
        print(f"🎤 Mic default:   {shorten_pactl_name(default_mic) or '(none)'}")
    if ask_mon:
        print(f"🔊 Sink default:  {shorten_pactl_name(default_sink) or '(none)'}")

    try:
        raw = input("Change devices? [y/N]: ").strip().lower()
    except EOFError:
        return
    if raw not in ("s", "si", "sí", "y", "yes"):
        return

    if ask_mic:
        choice = _pick_from("Mic", mics, default_mic)
        if choice and choice != default_mic:
            args.mic_source = choice
    if ask_mon:
        choice = _pick_from("Sink (for monitor)", sinks, default_sink)
        if choice and choice != default_sink:
            args.monitor_source = choice

    # Persist by NAME (same mechanism as macOS) so the choice survives
    # reboots and new hardware shifting auto-detection.
    if args.mic_source or args.monitor_source:
        try:
            from .configfile import save_audio_device_names as _save

            path = _save(
                mic=args.mic_source or None,
                monitor=args.monitor_source or None,
            )
            saved = []
            if args.mic_source:
                saved.append(f"mic={args.mic_source!r}")
            if args.monitor_source:
                saved.append(f"monitor={args.monitor_source!r}")
            print(f"💾 Saved to {path}: {', '.join(saved)}")
        except OSError as e:
            print(f"⚠️  Could not save the device choice: {e}")


_SILENCE_RMS_F32 = 0.001  # RMS threshold for the 3s device probe


def _make_output_switcher(
    cfg: Config, sources: AudioSources, enable_system: bool
):
    """Build the macOS output switcher for a recording session.

    Only active on macOS, with the system stream enabled, when the monitor
    is a virtual loopback and [audio] auto_switch_output is on. Returns a
    no-op switcher otherwise (start() is then always False).
    """
    from .detect import is_virtual_monitor
    from .macos_audio import SessionOutputSwitcher

    enabled = (
        platform.system() == "Darwin"
        and enable_system
        and cfg.audio.auto_switch_output
        and bool(sources.monitor_device_name)
        and is_virtual_monitor(sources.monitor_device_name)
    )
    return SessionOutputSwitcher(enabled=enabled, printer=print)


def _run_recovery(cfg: Config, args: argparse.Namespace) -> None:
    """Implement --recover-sessions / --recover-transcribe / --recover-discard.

    Ghost sessions = master WAVs on disk but no session JSON (a crash killed
    Jarvis mid-recording). Rebuilding = transcribe masters with the current
    backend config + diarize + finalize, then the session is a normal one.
    """
    from .recovery import discard_session, find_ghost_sessions, retranscribe_session

    ghosts = find_ghost_sessions(cfg.paths.sessions_dir)

    def _fmt(g: dict) -> str:
        streams = ", ".join(sorted(g["masters"]))
        when = datetime.datetime.fromtimestamp(g["mtime"]).strftime("%Y-%m-%d %H:%M")
        return f"{g['session_id']}  {g['size_mb']:.1f} MB  [{streams}]  last touched {when}"

    def _by_id(sid: str) -> dict | None:
        return next((g for g in ghosts if g["session_id"] == sid), None)

    if args.recover_discard_all:
        if not ghosts:
            print("✅ No ghost sessions found.")
            return
        for g in ghosts:
            discard_session(g["session_dir"])
            print(f"🗑️  Discarded {g['session_id']}")
        print(f"✅ {len(ghosts)} ghost session(s) discarded.")
        return

    if args.recover_discard:
        g = _by_id(args.recover_discard)
        if g is None:
            print(f"❌ '{args.recover_discard}' is not a ghost session. Run --recover-sessions to list them.")
            sys.exit(1)
        discard_session(g["session_dir"])
        print(f"🗑️  Discarded {g['session_id']}")
        return

    if args.recover_transcribe:
        g = _by_id(args.recover_transcribe)
        if g is None:
            print(f"❌ '{args.recover_transcribe}' is not a ghost session. Run --recover-sessions to list them.")
            sys.exit(1)
        try:
            outputs = retranscribe_session(
                g["session_dir"], cfg, print,
                voiceid_arg=getattr(args, "voiceid", None),
            )
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        print(f"✅ Session {g['session_id']} recovered:")
        for kind, path in outputs.items():
            print(f"   • {kind}: {path}")
        return

    # Plain listing (+ interactive prompts on a TTY).
    if not ghosts:
        print("✅ No ghost sessions found.")
        return
    print(f"👻 {len(ghosts)} ghost session(s) (WAVs present, no transcript JSON):\n")
    for g in ghosts:
        print(f"  { _fmt(g) }")
    print(
        "\nActions: --recover-transcribe <id> · --recover-discard <id> · "
        "--recover-discard-all"
    )
    if sys.stdin.isatty() and not args.no_confirm:
        for g in ghosts:
            try:
                ans = input(
                    f"\n{g['session_id']} — [t]ranscribe / [d]iscard / [s]kip? "
                ).strip().lower()
            except (EOFError, KeyboardInterrupt):
                print()
                return
            if ans in ("t", "transcribe"):
                outputs = retranscribe_session(
                    g["session_dir"], cfg, print,
                    voiceid_arg=getattr(args, "voiceid", None),
                )
                print(f"✅ Session {g['session_id']} recovered:")
                for kind, path in outputs.items():
                    print(f"   • {kind}: {path}")
            elif ans in ("d", "discard"):
                discard_session(g["session_dir"])
                print(f"🗑️  Discarded {g['session_id']}")
            else:
                print("Skipped.")


def _run_macos_audio_setup() -> None:
    """One-command macOS audio setup (`--setup-macos-audio`).

    Replaces the old manual flow (brew install BlackHole → Audio MIDI
    Setup → create Multi-Output Device → route the system output):

      1. Install BlackHole 2ch via brew if no loopback is present.
      2. Compile the Swift audio helper on demand (swiftc, one time).
      3. Create the idempotent 'Jarvis Multi-Output' device (speakers +
         BlackHole).
      4. Switch the system output to it, probe BlackHole for 3s, restore.
      5. Save `monitor_device_name` in config.toml; offer the mic picker
         if no mic is saved yet.
    """
    if platform.system() != "Darwin":
        print("❌ --setup-macos-audio only applies to macOS.")
        sys.exit(2)

    from .config import Config
    from .macos_audio import (
        MacosAudioError,
        SessionOutputSwitcher,
        create_jarvis_multioutput,
        ensure_helper,
    )

    cfg = Config()
    data, _ = load_config_file(None)
    apply_config_data(cfg, data)

    # 1. BlackHole (or any virtual loopback) present?
    audio_devs = [d for d in list_avfoundation_devices(force=True) if d.kind == "audio"]
    loopbacks = [d for d in audio_devs if is_virtual_monitor(d.name)]
    if not loopbacks:
        print("📦 Installing BlackHole 2ch via Homebrew…")
        if not shutil.which("brew"):
            print("❌ Homebrew not found. Install it from https://brew.sh and re-run.")
            sys.exit(1)
        rc = subprocess.call(["brew", "install", "blackhole-2ch"])
        if rc != 0:
            print("❌ brew install blackhole-2ch failed. Install it manually and re-run.")
            sys.exit(1)
        print("  ✓ BlackHole installed (a reboot/login is sometimes needed).")
    else:
        print(f"✓ Loopback detected: {loopbacks[0].name}")

    # 2. Helper.
    try:
        ensure_helper()
    except MacosAudioError as e:
        print(f"❌ {e}")
        sys.exit(1)

    # 3. Multi-Output Device.
    try:
        mod = create_jarvis_multioutput()
    except MacosAudioError as e:
        print(f"❌ {e}")
        sys.exit(1)
    print(f"✓ Multi-Output Device ready: '{mod['name']}'")

    # 4. Switch → probe → restore.
    audio_devs = [d for d in list_avfoundation_devices(force=True) if d.kind == "audio"]
    loopbacks = [d for d in audio_devs if is_virtual_monitor(d.name)]
    if loopbacks:
        spec = f":{loopbacks[0].index}"
        switcher = SessionOutputSwitcher(enabled=True, printer=print)
        switcher.start()
        try:
            print("  🔎 Probing BlackHole for 3s (play something if you can)…")
            rms = probe_avfoundation_device(spec, seconds=3.0)
        finally:
            switcher.stop()
        if rms < 0:
            print("  ⚠️  Could not probe BlackHole via avfoundation (still fine: "
                  "ffmpeg will open it during a real session).")
        elif rms < _SILENCE_RMS_F32:
            print("  ⚠️  Silence — expected if nothing was playing during the probe.")
        else:
            print(f"  ✅ BlackHole carries signal (RMS {rms:.3f}).")

    # 5. Persist.
    if loopbacks:
        path = save_audio_device_names(monitor=loopbacks[0].name)
        print(f"💾 Saved monitor_device_name = {loopbacks[0].name!r} in {path}")

    if not cfg.audio.mic_device_name:
        print("\n🎤 No mic configured yet — pick one now (saved for future runs):")
        mic_args = argparse.Namespace(
            pick_devices=True, no_confirm=False, mic_source=None,
            monitor_source=None, no_mic=True, no_system=False,
        )
        _interactive_pick_devices_macos(mic_args, cfg)

    print("\n✅ macOS audio is set up. From now on, plain ./jarvis-cli sessions")
    print("   switch the system output to the Multi-Output Device automatically")
    print("   and restore it at the end. Verify anytime with tools/doctor.py.")


def _pick_av_device(
    label: str, devices: list, current_spec: str | None
) -> object | None:
    """Numbered picker over AVDevice audio entries. Returns the chosen
    AVDevice or None (keep default / EOF)."""
    opts = [f":{d.index}  {d.name}" for d in devices]
    default = current_spec if current_spec in opts else opts[0]
    choice = _pick_from(label, opts, default)
    if choice is None:
        return None
    return devices[opts.index(choice)]


def _probe_and_confirm(label: str, dev, allow_silence: bool) -> bool:
    """3s capture test. Returns True when the choice can be accepted."""
    print(f"  🔎 Testing {label} (:{dev.index} {dev.name}) for 3s — speak / play audio now…")
    rms = probe_avfoundation_device(f":{dev.index}", seconds=3.0)
    if rms < 0:
        print(
            "  ❌ ffmpeg could not open the device. Check System Settings → "
            "Privacy & Security → Microphone for your terminal app."
        )
        return False
    if rms < _SILENCE_RMS_F32:
        if allow_silence:
            print(
                f"  ⚠️  Silence (RMS {rms:.4f}) — expected if nothing is playing "
                "through the loopback right now."
            )
            return True
        try:
            raw = input("  ⚠️  No signal. Keep this device anyway? [y/N]: ").strip().lower()
        except EOFError:
            return False
        return raw in ("s", "si", "sí", "y", "yes")
    print(f"  ✅ Signal detected (RMS {rms:.3f}).")
    return True


def _interactive_pick_devices_macos(args: argparse.Namespace, cfg=None) -> None:
    """macOS device picker: list avfoundation audio devices, optionally pick
    mic + loopback, verify with a 3s probe, and persist the choice by NAME."""
    devices = [d for d in list_avfoundation_devices(force=args.pick_devices)
               if d.kind == "audio"]
    if not devices:
        print(
            "⚠️  Could not list avfoundation devices (is ffmpeg installed?). "
            "Continuing with auto-detection."
        )
        return

    mics = [d for d in devices if not is_virtual_monitor(d.name)]
    monitors = [d for d in devices if is_virtual_monitor(d.name)]

    forced = args.pick_devices
    saved_mic = (cfg.audio.mic_device_name if cfg else "") or ""
    saved_mon = (cfg.audio.monitor_device_name if cfg else "") or ""
    ask_mic = bool(mics) and not args.no_mic and (
        forced or (not args.mic_source and not saved_mic)
    )
    ask_mon = bool(monitors) and not args.no_system and (
        forced or (not args.monitor_source and not saved_mon)
    )
    if not ask_mic and not ask_mon:
        return

    print()
    if forced:
        cur_mic = args.mic_source or saved_mic or "(auto :0)"
        cur_mon = args.monitor_source or saved_mon or "(not configured)"
        print(f"🎤 Mic current:     {cur_mic}")
        print(f"🔊 System current:  {cur_mon}")

    if not forced:
        try:
            raw = input("Change devices? [y/N]: ").strip().lower()
        except EOFError:
            return
        if raw not in ("s", "si", "sí", "y", "yes"):
            return

    if not monitors and ask_mon:
        print(
            "⚠️  No virtual loopback detected for system audio. Install: "
            "brew install blackhole-2ch"
        )

    chosen_mic = chosen_mon = None
    if ask_mic:
        while True:
            pick = _pick_av_device("Mic", mics, None)
            if pick is None:
                break
            if _probe_and_confirm("mic", pick, allow_silence=False):
                chosen_mic = pick
                break
    if ask_mon:
        while True:
            pick = _pick_av_device("System audio (loopback)", monitors, None)
            if pick is None:
                break
            if _probe_and_confirm("system audio", pick, allow_silence=True):
                chosen_mon = pick
                break

    if chosen_mic is not None:
        args.mic_source = f":{chosen_mic.index}"
    if chosen_mon is not None:
        args.monitor_source = f":{chosen_mon.index}"

    # Persist by NAME so the choice survives avfoundation index shifts.
    if chosen_mic is not None or chosen_mon is not None:
        try:
            path = save_audio_device_names(
                mic=chosen_mic.name if chosen_mic else None,
                monitor=chosen_mon.name if chosen_mon else None,
            )
            parts = []
            if chosen_mic:
                parts.append(f"mic={chosen_mic.name!r}")
            if chosen_mon:
                parts.append(f"monitor={chosen_mon.name!r}")
            print(f"💾 Saved to {path}: {', '.join(parts)}")
        except OSError as e:
            print(f"⚠️  Could not save the device choice: {e}")


def main() -> None:
    # Some of jarvis' heavy imports (sounddevice/portaudio's audio backend
    # init, torch/cudnn loading CUDA symbols, the global hotkey listener)
    # tend to flip stdin's iflag/lflag and leave the TTY without ICRNL —
    # symptom on exit: `Enter` shows up as `^M` and the prompt looks broken
    # until the user runs `stty sane`/`reset`. We snapshot the TTY state
    # here and restore it via atexit so the user's terminal is always
    # returned to whatever they had before invoking the CLI. Works for
    # normal exits, sys.exit(), and uncaught exceptions; the no-TTY case
    # (pipes, CI, redirects) is a safe no-op inside the helpers.
    import atexit

    from .label_speakers import _ensure_cooked_tty, _restore_tty

    _tty_state = _ensure_cooked_tty()
    if _tty_state is not None:
        atexit.register(_restore_tty, _tty_state)

    args = parse_args()

    if args.no_mic and args.no_system:
        print("❌ --no-mic and --no-system are mutually exclusive.")
        sys.exit(2)

    # --list-sources is served before any initialization.
    if args.list_sources:
        print(list_audio_devices())
        sys.exit(0)

    # --setup-macos-audio: self-contained one-command setup, exits after.
    if args.setup_macos_audio:
        _run_macos_audio_setup()
        sys.exit(0)

    # --list-llm-presets: print every preset (built-in + custom from TOML)
    # and exit. Honors --config so custom presets show up too.
    if args.list_llm_presets:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        cfg = Config()
        apply_config_data(cfg, config_data)
        from .llm import list_presets

        rows = list_presets(cfg.llm.custom_presets)
        max_name = max(len(n) for n, _, _ in rows)
        max_src = max(len(s) for _, _, s in rows)
        print(f"📋 LLM presets ({len(rows)} total, "
              f"{sum(1 for _,_,s in rows if s=='custom')} custom):")
        print()
        for name, preset, source in rows:
            print(f"  {name:<{max_name}}  [{source:<{max_src}}]  → {preset.model}")
            print(f"  {' ' * max_name}   {' ' * (max_src+2)}    {preset.description}")
            print(f"  {' ' * max_name}   {' ' * (max_src+2)}    url: {preset.base_url}")
            print(f"  {' ' * max_name}   {' ' * (max_src+2)}    key: ${preset.api_key_env}")
            print()
        print("Use:  ./jarvis-cli --llm-preset <name> --llm-smoke")
        print("Custom presets live under [llm.presets.<name>] in ~/.config/jarvis/config.toml.")
        sys.exit(0)

    # --list-skills: print every available skill (built-in + ~/.config/jarvis/skills)
    if args.list_skills:
        from .skills import list_skills

        skills = list_skills()
        print(f"🎯 Jarvis Skills ({len(skills)} total):")
        print()
        for s in skills:
            origin = "custom" if s.is_custom else "built-in"
            params = f" [{', '.join(s.parameters)}]" if s.parameters else ""
            print(f"  • {s.name:<18} [{origin}] v{s.version}{params}")
            if s.description:
                print(f"    {s.description}")
            if s.path:
                print(f"    source: {s.path}")
            print()
        print("Override or create new skills under ~/.config/jarvis/skills/<name>.md.")
        sys.exit(0)

    # --init-config also exits without touching audio or the model.
    if args.init_config:
        target = Path(args.config).expanduser() if args.config else default_config_path()
        try:
            written = write_template(target, overwrite=args.force)
        except FileExistsError as e:
            print(f"❌ {e}")
            sys.exit(1)
        print(f"✅ Config template created at {written}")
        sys.exit(0)

    cfg, resolved, file_warnings = resolve_config(args)

    if args.migrate_sessions:
        handle_migrate_sessions(cfg, dry_run=args.dry_run)

    if args.archive_audio:
        handle_archive_audio(cfg, dry_run=args.dry_run)

    if args.restore_audio:
        handle_restore_audio(cfg, args.restore_audio)

    if args.list_sessions:
        handle_list_sessions(cfg, args)

    if args.list_people:
        handle_list_people(cfg, args)

    if args.recompute_people:
        handle_recompute_people(cfg)

    if args.learn_voices:
        handle_learn_voices(cfg, args)

    if args.list_voices:
        handle_list_voices(cfg, args)

    if args.forget_voice:
        handle_forget_voice(cfg, args.forget_voice)

    if args.re_finalize:
        handle_re_finalize(cfg, args.re_finalize)

    if (
        args.recover_sessions
        or args.recover_transcribe
        or args.recover_discard
        or args.recover_discard_all
    ):
        _apply_args(cfg, args)
        _run_recovery(cfg, args)
        sys.exit(0)

    if args.export_obsidian:
        handle_export_obsidian(cfg, args)

    if args.export_obsidian_all:
        handle_export_obsidian_all(cfg, args)

    if args.export_architecture or args.export_architecture_all:
        handle_export_architecture(cfg, args)

    if args.set_title:
        handle_set_title(cfg, args)

    if args.architecture or args.architecture_all:
        if args.llm_preset:
            try:
                apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        handle_architecture(cfg, args)

    if args.summarize or args.re_summarize:
        if args.llm_preset:
            try:
                apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        handle_summarize(cfg, args)

    if args.run_skill:
        skill_name, session_id = args.run_skill
        if args.llm_preset:
            try:
                apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        handle_run_skill(cfg, skill_name, session_id)

    if args.reindex:
        handle_reindex(cfg, args)

    if args.search is not None:
        handle_search(cfg, args)

    if args.ask is not None:
        if args.llm_preset:
            try:
                apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        handle_ask(cfg, args)

    if args.label_speakers:
        handle_label_speakers(cfg, args)

    if args.llm_smoke is not None:
        if args.llm_preset:
            try:
                apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        handle_llm_smoke(cfg, args)

    if args.reprocess_whisperx and args.reprocess_pyannote:
        print("❌ Use only one of --reprocess-whisperx or --reprocess-pyannote.")
        sys.exit(2)

    if args.reprocess_pyannote:
        _apply_args(cfg, args)
        handle_reprocess_pyannote(cfg, args)

    if args.reprocess_whisperx:
        _apply_args(cfg, args)
        handle_reprocess_whisperx(cfg, args)

    if resolved is not None:
        print(f"📄 Config: {resolved}")
    for w in file_warnings:
        print(f"⚠️  Config: {w}")

    _apply_args(cfg, args)

    skip_live = _skip_live_whisper(args, cfg)

    # Auto-tune for WhisperX: if backend=whisperx AND the user did not
    # override live params → drop to the medium model + aggressive VAD for
    # responsiveness, backed by a large-v3 re-pass at close. Runs AFTER
    # apply_config_data + _apply_args so we know all overrides. Skipped
    # live drops when skip_live (single + whisperx): no live model loads.
    _apply_whisperx_autotune(cfg, print, skip_live=skip_live)

    if not args.no_confirm and not args.lang:
        cfg.whisper.language = _ask_language(cfg.whisper.language)

    # Only prompt for names if NOTHING defined them: no file, no CLI, no args.
    if (
        not args.no_confirm
        and not args.names
        and not args.names_file
        and not cfg.whisper.proper_nouns
    ):
        _ask_proper_nouns(cfg)

    if not args.no_confirm or args.pick_devices:
        _interactive_pick_devices(args, cfg)

    cuda_paths = setup_cuda_libs()
    if cuda_paths:
        print(f"🔧 CUDA libs added to LD_LIBRARY_PATH ({len(cuda_paths)} paths).")

    # Precedence: CLI flag / picker choice > TOML saved name > env > default.
    mic_override = args.mic_source or cfg.audio.mic_device_name or None
    monitor_override = args.monitor_source or cfg.audio.monitor_device_name or None

    try:
        sources = detect_audio_sources(
            mic_override=mic_override,
            monitor_override=monitor_override,
        )
    except RuntimeError as e:
        print(f"❌ {e}")
        sys.exit(1)
    _print_sources(
        sources,
        enable_mic=not args.no_mic,
        enable_system=not args.no_system,
    )
    _print_device_banner(cfg)

    cfg.paths.ensure()
    session_id = datetime.datetime.now().strftime("session_%Y%m%d_%H%M%S")

    # StatusDisplay is initialized with a getter that watches the live
    # writer/transcriber through a closure.
    state_stats = {
        "started_monotonic": time.monotonic(),
        "writer": None,
        "transcriber": None,
        "capture": None,
        "mode": args.mode,
    }

    def _status_line() -> str:
        elapsed = time.monotonic() - state_stats["started_monotonic"]
        writer = state_stats["writer"]
        transcriber = state_stats["transcriber"]
        cap = state_stats["capture"]
        s = writer.stats() if writer else {"total": 0, "you": 0, "others": 0, "low_conf": 0}
        q = transcriber.queue.qsize() if transcriber else 0
        h = int(elapsed // 3600)
        m = int((elapsed % 3600) // 60)
        sec = int(elapsed % 60)
        levels = ""
        if cap is not None:
            try:
                health = cap.audio_health()
                parts = []
                if getattr(cap, "enable_mic", True):
                    parts.append(f"mic={int(health['mic']['recent_rms']):>4d}")
                if getattr(cap, "enable_system", True):
                    parts.append(f"mon={int(health['monitor']['recent_rms']):>4d}")
                if parts:
                    levels = " │ lvl " + " ".join(parts)
            except Exception:
                pass
        return (
            f"\033[2m🔴 {h:02d}:{m:02d}:{sec:02d}\033[0m │ "
            f"q={q} │ segs={s['total']} (you={s['you']}, others={s['others']}) │ "
            f"low-conf={s['low_conf']}{levels}"
        )

    display = StatusDisplay(get_status=_status_line, interval_s=1.0)
    printer = display.println

    # Each session lives in its own folder: sessions_dir/<id>/. We create
    # it before instantiating writer/capture so both write inside.
    session_dir = cfg.paths.ensure_session(session_id)

    # Publish the session id for external callers (launchers pass
    # --session-id-file). Atomic + best-effort: a failure here must never
    # abort a recording. Written immediately (before capture starts) so the
    # id is available even if a later setup step fails.
    if args.session_id_file:
        try:
            _sid_file = Path(args.session_id_file)
            _sid_file.parent.mkdir(parents=True, exist_ok=True)
            _sid_tmp = _sid_file.with_suffix(_sid_file.suffix + ".tmp")
            _sid_tmp.write_text(session_id, encoding="utf-8")
            _sid_tmp.replace(_sid_file)
        except OSError:
            pass

    writer = SessionWriter(
        session_dir, session_id, cfg.paths.log_dir, printer=printer,
        me_name=cfg.speakers.me,
    )
    transcriber = None
    if not skip_live:
        transcriber = Transcriber(cfg.whisper, writer.add_segment, printer=printer)
    state_stats["writer"] = writer
    state_stats["transcriber"] = transcriber

    window_title = get_active_window_title()
    device_preview, ctype_preview = resolve_device(cfg.whisper)
    writer.set_metadata(
        started_at=datetime.datetime.now().isoformat(timespec="seconds"),
        language=cfg.whisper.language,
        model=cfg.whisper.model_size,
        platform=f"{platform.system()} {platform.release()}",
        source_app=detect_source_app(window_title),
        window_title=window_title,
        meeting_title=args.title or "",
        mic_device=sources.mic_device_name,
        monitor_device=sources.monitor_device_name,
        device=device_preview,
        compute_type=ctype_preview,
        mode=args.mode,
        proper_nouns=list(cfg.whisper.proper_nouns),
    )

    enable_mic = not args.no_mic
    enable_system = not args.no_system
    dead_stream: dict = {}

    def _on_dead_stream(label: str, info: dict) -> None:
        """The monitor is writing exact zeros while the mic is loud.

        The whole meeting is still being recorded, so this warns rather than
        aborts — the mic half is salvageable and the cause is often fixable
        mid-call (wrong output device, dead loopback).
        """
        dead_stream.update(info)
        dev = info.get("monitor_device", "")
        msg = (
            f"No system audio for {info.get('monitor_zero_s', 0):.0f}s while "
            f"you were speaking. The meeting is still recording your mic, but "
            f"nobody else will be transcribed."
        )
        printer(f"⚠️  {msg}")
        if dev:
            printer(f"   monitored: {dev}")
        _notify(
            "Jarvis — no system audio",
            msg + (" — is the call routed to this device?" if dev else ""),
        )

    capture = DualCapture(
        sources=sources,
        audio_cfg=cfg.audio,
        session_dir=session_dir,
        session_id=session_id,
        temp_dir=cfg.paths.temp_dir,
        on_chunk=transcriber.submit if transcriber is not None else (lambda _chunk: None),
        chunking=(args.mode == "batch" and not skip_live),
        enable_mic=enable_mic,
        enable_system=enable_system,
        on_dead_stream=_on_dead_stream if enable_system else None,
    )

    state = {"running": True}

    def handler(signum, frame):
        if not state["running"]:
            print("\n⚠️  Forced exit.")
            sys.exit(1)
        print("\n⏹️  Stopping recording...")
        state["running"] = False

    signal.signal(signal.SIGINT, handler)
    # Closing the terminal (SIGHUP) or `kill` (SIGTERM) must also stop
    # ffmpeg and finalize the session, not leave it recording.
    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGHUP, handler)

    if transcriber is not None:
        transcriber.start()
    state_stats["started_monotonic"] = time.monotonic()
    output_switcher = _make_output_switcher(cfg, sources, enable_system)
    try:
        output_switcher.start()
        capture.start()
    except FileNotFoundError:
        output_switcher.stop()
        print("❌ ffmpeg not found in PATH. Install it and retry.")
        if transcriber is not None:
            transcriber.shutdown(timeout=5)
        sys.exit(1)
    except RuntimeError as e:
        output_switcher.stop()
        print(f"❌ {e}")
        if transcriber is not None:
            transcriber.shutdown(timeout=5)
        sys.exit(1)

    state_stats["capture"] = capture
    writer.set_metadata(system_output_switched=output_switcher.active)
    mark_recording_start(session_id, mode=args.mode)
    if skip_live:
        print("🎚️  Mode:   SINGLE (record only; WhisperX transcribes at close)")
    else:
        print(f"🎚️  Mode:   {args.mode.upper()}")
    print(f"🌐 Language: {cfg.whisper.language}")
    # Only when pre-set via --title: it also means the closing title prompt
    # is suppressed, so showing it here is the one chance to catch a wrong one.
    if args.title:
        print(f"📝 Title:    {args.title}")
    streams = []
    if enable_mic:
        streams.append("mic (you)")
    if enable_system:
        streams.append("system (others)")
    print(f"🎛️  Streams: {' + '.join(streams)}")
    if cfg.whisper.proper_nouns:
        preview = ", ".join(cfg.whisper.proper_nouns[:8])
        more = "" if len(cfg.whisper.proper_nouns) <= 8 else f" (+{len(cfg.whisper.proper_nouns) - 8})"
        print(f"🏷️  Names:  {preview}{more}")
    print("🔴 Recording... (Ctrl+C to stop)")
    display.start()

    def _on_bookmark(label: str) -> None:
        offset = time.monotonic() - state_stats["started_monotonic"]
        writer.add_bookmark(label=label, offset_s=offset)

    bookmarks_listener = BookmarkListener(
        on_bookmark=_on_bookmark, printer=printer
    )
    bookmarks_listener.start()

    # Stream health-check: at 3 s, only INFO (streams may legitimately be
    # silent if the call hasn't started). At 60 s, lazy check: if the mic
    # has captured a real signal but the monitor is still silent, THAT is
    # a "wrong sink" signal. The discrepancy heuristic only applies if
    # BOTH streams are active.
    def _audio_health_threads() -> None:
        time.sleep(3.0)
        if not state["running"]:
            return
        h = capture.audio_health()
        parts = []
        if enable_mic:
            parts.append(f"mic peak={int(h['mic']['peak_rms'])}")
        if enable_system:
            parts.append(f"monitor peak={int(h['monitor']['peak_rms'])}")
        printer(
            f"🎚️  Streams connected at 3s: {' '.join(parts)} "
            f"(levels change; check the status bar for the live value)."
        )

        if not (enable_mic and enable_system):
            return  # No possible discrepancy if one side is disabled.

        # Lazy warning: wait a total of 60 s and check for real discrepancy.
        warned = False
        deadline = time.monotonic() + 57.0  # 3 + 57 = 60 from start
        while time.monotonic() < deadline and state["running"]:
            time.sleep(2.0)
            h = capture.audio_health()
            mic_active = h["mic"]["active_s"]
            mon_active = h["monitor"]["active_s"]
            # We only warn if the mic shows real signal (≥ 5 s accumulated)
            # and the monitor is still nearly dead (< 0.5 s accumulated).
            if not warned and mic_active >= 5.0 and mon_active < 0.5:
                warned = True
                printer(
                    f"⚠️  Mic has activity ({mic_active:.1f}s) but monitor is still "
                    f"silent ({mon_active:.1f}s). If you expected to hear the other "
                    f"side of the call through this PC, the monitor is probably "
                    f"pointed at the wrong sink. Use --list-sources / --monitor-source."
                )
                # Don't return: keep watching in case it starts later.

    Thread(target=_audio_health_threads, daemon=True, name="audio-health").start()

    try:
        while state["running"] and capture.is_alive():
            time.sleep(0.5)
    finally:
        # Capture is done; switch the Waybar indicator to "processing" while
        # we transcribe/diarize, then clear it at the very end of this block.
        mark_processing()
        bookmarks_listener.stop()
        display.stop()
        capture.stop()
        # Restore the user's original system output BEFORE the (potentially
        # long) diarization/summarize post-processing.
        output_switcher.stop()
        duration = time.monotonic() - state_stats["started_monotonic"]

        # Single mode without WhisperX: transcribe the masters now.
        # With WhisperX, skip this pass — the diarizer re-transcribes both
        # WAVs and replaces every segment, so a live model would only waste GPU.
        if transcriber is not None:
            if args.mode == "single":
                ts = datetime.datetime.now().strftime("%H:%M:%S")
                for speaker, path in capture.masters.items():
                    if not (path.exists() and path.stat().st_size > 44):
                        continue
                    # Hallucination guard: a fully silent stream makes small
                    # models emit confident nonsense in bursts. Skip it.
                    if stream_is_silent(path, silence_rms=cfg.audio.silence_rms):
                        printer(f"⏭️  {speaker} master is silent — skipped (hallucination guard)")
                        continue
                    printer(f"💾 Transcribing master ({speaker}): {path.name}")
                    transcriber.submit(_make_master_chunk(path, speaker, ts))

            if not transcriber.queue.empty():
                printer(f"⏳ Processing {transcriber.queue.qsize()} remaining fragment(s)...")
            transcriber.wait_drain()
            transcriber.shutdown()

        writer.set_metadata(
            ended_at=datetime.datetime.now().isoformat(timespec="seconds"),
            duration_s=duration,
            device=transcriber.device if transcriber is not None else device_preview,
            compute_type=(
                transcriber.compute_type if transcriber is not None else ctype_preview
            ),
            diarize_backend=cfg.diarize.backend,
        )

        # Diarization hook: mutates `writer.segments` by adding speaker_id and
        # populates writer.speakers. Today NoopDiarizer does nothing.
        #
        # For backend=whisperx: re-transcribes BOTH WAVs (mic + others) with
        # WhisperX and completely replaces writer.segments. The live streaming
        # was only visual feedback during recording; the final output is
        # always produced by WhisperX. This unifies behavior with
        # `--reprocess-whisperx` (produces equivalent output).
        #
        # For backend=pyannote: keeps the segments from the live pipeline and
        # only replaces the `others` with pyannote diarization (legacy
        # behavior: pyannote does not re-transcribe, only assigns speaker_id).
        try:
            diarizer = make_diarizer(
                cfg.diarize.backend,
                pyannote_cfg=cfg.diarize.pyannote,
                whisperx_cfg=cfg.diarize.whisperx,
                whisper_cfg=cfg.whisper,
            )
            others_path = capture.masters.get("others")
            mic_path = capture.masters.get("you")
            has_audio = (others_path is not None and others_path.exists()) or (
                mic_path is not None and mic_path.exists()
            )
            if diarizer.enabled and has_audio:
                # Free the live model's VRAM BEFORE the diarizer loads its
                # own. Critical for WhisperX on CUDA: live large-v3 (~3 GB) +
                # WhisperX large-v3 (~6 GB) + pyannote (~1 GB) does not fit
                # on a 4070 (12 GB) if we don't unload first.
                if transcriber is not None and cfg.diarize.backend in ("whisperx", "pyannote"):
                    freed = transcriber.unload()
                    if freed.get("freed_mb", 0) > 50:
                        printer(
                            f"🧹 Live Whisper model unloaded "
                            f"({freed['freed_mb']:.0f} MB of VRAM freed)."
                        )

                if cfg.diarize.backend == "whisperx":
                    # Language: majority of the live corpus if we transcribed
                    # during the session; otherwise --lang / config (jarvis-record
                    # always passes --lang en). `auto` with no live segments → en.
                    lang_counts = Counter(s.lang for s in writer.segments if s.lang)
                    if lang_counts:
                        lang, _ = lang_counts.most_common(1)[0]
                    else:
                        lang = cfg.whisper.language or "en"
                    if lang == "auto":
                        lang = "en"
                    printer(
                        f"🗣️  WhisperX: reprocessing the full session "
                        f"(mic + others) with lang='{lang}'..."
                    )
                    from .reprocess import run_whisperx_on_session_wavs

                    result = run_whisperx_on_session_wavs(
                        diarizer=diarizer,  # type: ignore[arg-type]
                        mic_wav=mic_path,
                        others_wav=others_path,
                        lang=lang,
                        printer=printer,
                    )
                    if result is not None:
                        new_segments, new_profiles = result
                        # Replace EVERYTHING: live was only visual feedback;
                        # the final output is produced by WhisperX over the WAVs.
                        writer.segments = new_segments
                        writer.set_speakers(new_profiles)
                        # Write speakers.toml template (does not overwrite if it exists).
                        from .diarize import write_speakers_template
                        write_speakers_template(
                            session_dir, session_id, new_profiles,
                        )
                        named = sum(1 for s in new_profiles if s.name)
                        if named:
                            printer(
                                f"✓ WhisperX complete: {len(new_profiles)} speaker(s), "
                                f"{named} named from speakers.toml."
                            )
                        else:
                            printer(
                                f"✓ WhisperX complete: {len(new_profiles)} speaker(s) "
                                f"detected. Template `<session>.speakers.toml` "
                                f"created so you can assign names. Run:\n"
                                f"    ./jarvis-cli --label-speakers {session_id}   "
                                f"(interactive, recommended)\n"
                                f"  or edit the .toml by hand and run:\n"
                                f"    ./jarvis-cli --re-finalize {session_id}"
                            )
                    else:
                        printer(
                            "⚠️  WhisperX failed on both WAVs; preserving segments "
                            "from the live pipeline as fallback."
                        )
                else:
                    # Pyannote backend (or any other legacy): only diarizes
                    # `others`, keeps the live segments as the text source.
                    printer(f"🗣️  Diarizing with backend '{cfg.diarize.backend}'...")
                    speakers = diarizer.diarize(
                        audio_path=others_path,
                        segments=writer.segments,
                        speaker_role="others",
                    )
                    writer.set_speakers(speakers)
                    named = sum(1 for s in speakers if s.name)
                    if named:
                        printer(
                            f"✓ Diarization complete: {len(speakers)} speaker(s) "
                            f"detected, {named} named from speakers.toml."
                        )
                    else:
                        printer(
                            f"✓ Diarization complete: {len(speakers)} speaker(s) "
                            f"detected. Template `<session>.speakers.toml` "
                            f"created so you can assign names. Run:\n"
                            f"    ./jarvis-cli --label-speakers {session_id}   "
                            f"(interactive, recommended)\n"
                            f"  or edit the .toml by hand and run:\n"
                            f"    ./jarvis-cli --re-finalize {session_id}"
                        )

                # Voice fingerprinting (§3.9 Block B): match the just-detected
                # SPEAKER_XX against the cross-session voice store and pre-fill
                # `<id>.speakers.toml`. Backend/device agnostic: it embeds the
                # `others.wav` produced by whichever diarizer (pyannote/whisperx)
                # just ran. No-op until the store has at least one enrolled
                # person. Per-run override via `--voiceid on|off`.
                voiceid_on = cfg.diarize.voiceid.enabled
                if getattr(args, "voiceid", None) == "on":
                    voiceid_on = True
                elif getattr(args, "voiceid", None) == "off":
                    voiceid_on = False
                if voiceid_on and writer.speakers:
                    try:
                        from .voiceid import auto_match_session

                        auto_match_session(
                            cfg,
                            session_dir,
                            session_id,
                            writer.speakers,
                            segments=writer.segments,
                            printer=printer,
                        )
                    except Exception as e:
                        printer(f"⚠️  Voice fingerprinting skipped: {e}")
        except Exception as e:
            printer(f"⚠️  Diarization failed (continuing without it): {e}")

        # Optional end-of-session title prompt (opt-in via `[ui]
        # prompt_title_at_close = true` in the TOML). The recording / display
        # threads are already stopped by this point, so stdin is free and the
        # status bar won't fight with `input()`. We only ask when:
        #   - the user enabled the feature in config,
        #   - they didn't already pass `--title "..."` (CLI wins),
        #   - stdin is a real TTY (skip on cron / piped / hotkey-launched runs),
        # and we wrap input() in try/except so KeyboardInterrupt or EOF at the
        # prompt doesn't abort the session — outputs would still be written.
        if (
            cfg.ui.prompt_title_at_close
            and not (writer.metadata.get("meeting_title") or "").strip()
            and sys.stdin.isatty()
        ):
            # Belt-and-suspenders: even though capture/WhisperX subprocesses
            # now run with `stdin=DEVNULL`, anything else that touches the TTY
            # during the session (a misbehaving lib, a child spawned via a
            # hotkey, etc.) can leave it in raw mode. Symptom would be exactly
            # the bug we're guarding against: at this prompt, typed chars
            # don't echo and Enter doesn't submit. So we (1) re-enable
            # ICANON/ECHO/ICRNL, (2) flush any stale bytes that may have been
            # buffered while the TTY was non-canonical, and (3) swap the
            # recording's SIGINT handler for the default one so Ctrl+C here
            # raises KeyboardInterrupt cleanly (caught below) instead of
            # taking the "Forced exit" path that aborts the session — outputs
            # still get written after we leave this block.
            from .label_speakers import _ensure_cooked_tty
            _ensure_cooked_tty()
            try:
                import termios
                termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
            except Exception:
                pass
            prev_sigint = signal.signal(signal.SIGINT, signal.default_int_handler)
            try:
                printer("")
                printer("📝 What was this meeting about? (Enter to skip)")
                try:
                    title_input = input("   Title: ").strip()
                except (EOFError, KeyboardInterrupt):
                    title_input = ""
                    printer("")  # newline after a possible ^C
                if title_input:
                    writer.set_metadata(meeting_title=title_input)
                    printer(f'   → saved as "{title_input}"')
            finally:
                signal.signal(signal.SIGINT, prev_sigint)

        outputs = writer.finalize()

        # Quality metrics (independent of finalize() so we don't break
        # the flow if the writer fails; these need capture+transcriber
        # already stopped, which is why they go here and not in SessionWriter).
        try:
            metrics_path = write_metrics(
                path=session_dir / f"{session_id}.metrics.json",
                segments=writer.segments,
                capture_metrics=capture.metrics(),
                transcriber_metrics=(
                    transcriber.metrics() if transcriber is not None else {}
                ),
                session_id=session_id,
                duration_s=duration,
                whisperx_timings=getattr(diarizer, "timings", None),
                master_wavs=dict(capture.masters),
                audio_cfg=cfg.audio,
                dead_stream=dead_stream or None,
            )
            outputs["metrics"] = metrics_path
        except Exception as e:
            printer(f"⚠️  Could not write metrics.json: {e}")

        if outputs:
            print("📦 Session saved:")
            for kind, path in outputs.items():
                print(f"   • {kind}: {path}")
        # Masters
        for speaker, path in capture.masters.items():
            if path.exists():
                print(f"   • wav.{speaker}: {path}")

        _maybe_notify(outputs.get("md"))

        # Auto-trigger §5.18 post-session summarize pipeline, inline.
        # Default OFF; opt in either GLOBALLY (`[summarize] auto = true`)
        # or PER-RUN (`--auto-summarize`). The recommended flow is manual:
        # label speakers → re-finalize → summarize, so the LLM sees real
        # names instead of SPEAKER_XX. --auto-summarize wins over
        # --no-summarize (explicit per-run wins over global opt-out).
        will_auto_summarize = (
            args.auto_summarize
            or (cfg.summarize.auto and not args.no_summarize)
        )
        if not will_auto_summarize:
            printer("")
            printer("➡️  Next steps (manual):")
            printer("   1) Label speakers (interactive, recommended):")
            printer(f"        ./jarvis-cli --label-speakers {session_id}")
            printer("   2) Regenerate transcript with real names:")
            printer(f"        ./jarvis-cli --re-finalize {session_id}")
            printer("   3) Run AI summary (decisions + action items):")
            printer(f"        ./jarvis-cli --summarize {session_id}")
            printer("   4) Ask cross-meeting questions (after step 3):")
            printer("        ./jarvis-cli --ask 'qué decidimos hoy?'")
            printer("        # The LLM planner auto-filters by date/type;")
            printer("        # add --show-plan to see what it decided, or")
            printer("        # --no-plan to disable and pass --type/--since manually.")
            printer("   (To auto-run the summary at session close, set "
                    "`[summarize] auto = true` in ~/.config/jarvis/config.toml)")
        if will_auto_summarize:
            try:
                from .llm import (
                    LLMAuthError,
                    LLMConfigError,
                    LLMError,
                    LLMRateLimitError,
                    LLMTransportError,
                )
                from .pipelines.summarize import (
                    SummarizeError,
                    summarize_session,
                )

                if args.llm_preset:
                    try:
                        _apply_llm_preset(cfg, args.llm_preset)
                    except KeyError as e:
                        printer(f"⚠️  LLM preset: {e.args[0] if e.args else e}")
                summarize_session(cfg, session_id, printer=printer)
            except FileNotFoundError as e:
                printer(f"⚠️  Skip summarize: {e}")
            except SummarizeError as e:
                printer(f"⚠️  Skip summarize: {e}")
            except LLMAuthError as e:
                printer(
                    f"⚠️  Skip summarize (no LLM credentials): {e}\n"
                    f"   Run later with: ./jarvis-cli --summarize {session_id}"
                )
            except LLMConfigError as e:
                printer(f"⚠️  Skip summarize (config): {e}")
            except (LLMRateLimitError, LLMTransportError) as e:
                printer(
                    f"⚠️  Skip summarize (provider): {e}\n"
                    f"   Re-run later with: ./jarvis-cli --summarize {session_id}"
                )
            except LLMError as e:
                printer(f"⚠️  Skip summarize: {e}")
        if cfg.paths.audio_archive_dir is not None:
            try:
                from .commands.sessions import archive_session_audio

                res = archive_session_audio(cfg)
                if res["archived"] or res["failed"]:
                    printer(f"🗄  Audio archived: {len(res['archived'])} old session(s), "
                            f"{len(res['failed'])} failed (WAVs kept).")
            except Exception as e:  # noqa: BLE001 - archiving must never break a session close
                printer(f"⚠️  Audio archive skipped: {e}")
        mark_recording_stop()
        print("✅ Jarvis offline.")


def _make_master_chunk(path, speaker: str, timestamp: str):
    # Compatibility shim: the real implementation moved to transcribe.py so
    # session recovery can reuse it.
    from .transcribe import make_master_chunk

    return make_master_chunk(path, speaker, timestamp)


def _notify(title: str, msg: str) -> None:
    """Desktop notification, best effort. Never raises."""
    import shutil
    import subprocess

    if shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", "-a", "Jarvis", title, msg],
                check=False, timeout=2,
            )
        except Exception:
            pass


def _maybe_notify(md_path) -> None:
    """Send a desktop notification if a suitable tool is available."""
    import shutil
    import subprocess

    if not md_path:
        return
    msg = f"Transcription ready: {md_path}"
    title = "Jarvis"
    if shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", "-a", "Jarvis", title, msg], check=False, timeout=2
            )
            return
        except Exception:
            pass
    if shutil.which("terminal-notifier"):  # typical on macOS
        try:
            subprocess.run(
                ["terminal-notifier", "-title", title, "-message", msg],
                check=False, timeout=2,
            )
            return
        except Exception:
            pass
    if platform.system() == "Darwin":
        try:
            subprocess.run(
                ["osascript", "-e", f'display notification "{msg}" with title "{title}"'],
                check=False, timeout=2,
            )
        except Exception:
            pass


if __name__ == "__main__":
    main()
