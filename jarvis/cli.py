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
from .bookmarks import BookmarkListener
from .capture import DualCapture
from .recording_state import (
    mark_processing,
    mark_recording_start,
    mark_recording_stop,
)
from .diarize import make_diarizer
from .display import StatusDisplay
from .transcribe import Transcriber, stream_is_silent
from .storage import SessionWriter, write_metrics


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
        help="Combined with --migrate-sessions: shows what would be moved without touching disk.",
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
    """Override `cfg.llm.openai_compat` with the named preset.

    The preset is resolved from `cfg.llm.custom_presets` first (user TOML),
    then `BUILTIN_PRESETS`. Mutates `cfg` in place and tags the changed
    fields under `cfg.user_overrides` so other layers (live-snappy auto-tune,
    etc.) treat them as explicit.

    Raises `KeyError` if the preset name is unknown.
    """
    from .llm import resolve_preset

    preset = resolve_preset(preset_name, cfg.llm.custom_presets)
    cfg.llm.openai_compat.base_url = preset.base_url
    cfg.llm.openai_compat.api_key_env = preset.api_key_env
    cfg.llm.openai_compat.model = preset.model
    if preset.extra_headers:
        cfg.llm.openai_compat.extra_headers = dict(preset.extra_headers)
    for f in ("base_url", "api_key_env", "model", "extra_headers"):
        cfg.user_overrides.add(f"llm.openai_compat.{f}")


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
    cfg: "Config", sources: "AudioSources", enable_system: bool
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


def _run_recovery(cfg: "Config", args: argparse.Namespace) -> None:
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
) -> "object | None":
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

    cfg = Config()

    # --migrate-sessions: moves flat legacy sessions into their subfolders.
    # Only needs the config to resolve sessions_dir.
    if args.migrate_sessions:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        from .storage import migrate_session_to_nested

        sessions_root = cfg.paths.sessions_dir
        if not sessions_root.exists():
            print(f"❌ {sessions_root} does not exist; nothing to migrate.")
            sys.exit(1)

        # Detect legacy sessions: `<id>.json` files (NOT `.metrics.json`
        # nor other sub-types) directly under root, where `<id>` matches
        # `session_YYYYMMDD_HHMMSS`.
        import re
        ID_RE = re.compile(r"^session_\d{8}_\d{6}$")
        legacy_ids: list[str] = []
        for p in sorted(sessions_root.glob("session_*.json")):
            if not p.is_file():
                continue
            if ID_RE.match(p.stem):
                legacy_ids.append(p.stem)

        if not legacy_ids:
            print(f"✓ No legacy sessions in {sessions_root}.")
            print("  New sessions are already saved in sub-folders.")
            sys.exit(0)

        label = "DRY-RUN: " if args.dry_run else ""
        print(f"{label}Migrating {len(legacy_ids)} legacy session(s) → nested:")
        total_moved = 0
        for sid in legacy_ids:
            try:
                nested, moved = migrate_session_to_nested(
                    sessions_root, sid, dry_run=args.dry_run,
                )
            except Exception as e:
                print(f"   ⚠️  {sid}: {e}")
                continue
            verb = "would move" if args.dry_run else "moved"
            print(f"   • {sid}/  → {len(moved)} file(s) {verb}")
            total_moved += len(moved)
        suffix = " (dry-run; nothing changed)" if args.dry_run else ""
        print(f"\n✅ Done: {total_moved} file(s) migrated{suffix}.")
        sys.exit(0)

    # --list-sessions: enumerate every session with its derived status
    # (titled / labeled / summarized / indexed). Companion to --set-title:
    # use it to find what's still pending and rename / label / summarize
    # selectively. Honors --since/--until, --limit/--all, the four
    # un*-prefixed filters, and --json for scripting.
    if args.list_sessions:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)

        from .storage import list_sessions

        # RAG status is best-effort: we lazy-import so users without LEANN
        # can still list sessions. None = unknown (rag disabled or no index
        # yet), which is rendered as a dim "?" in the table.
        indexed_ids: set[str] | None
        try:
            from .rag import indexed_session_ids

            indexed_ids = indexed_session_ids(cfg)
        except ImportError:
            indexed_ids = None
        except Exception as e:  # noqa: BLE001 — index reading must not crash listing
            print(f"⚠️  Could not read RAG index ({e}); skipping I status.")
            indexed_ids = None

        people_path = cfg.paths.resolve_people_file()
        entries = list_sessions(
            cfg.paths.sessions_dir,
            indexed_ids=indexed_ids,
            since=(args.since or ""),
            until=(args.until or ""),
            people_path=people_path,
        )

        # Filters: each --un* flag is additive (AND), matching the
        # "show only what's still pending on dimension X" mental model.
        if args.unlabeled:
            entries = [e for e in entries if not e.labeled]
        if args.untitled:
            entries = [e for e in entries if not e.meeting_title]
        if args.unsummarized:
            entries = [e for e in entries if not e.summarized]
        if args.unindexed:
            # `indexed is None` (unknown) is treated as "not indexed" here
            # so the filter does something useful when the index doesn't
            # exist yet (otherwise it would print zero rows and confuse).
            entries = [e for e in entries if not e.indexed]

        # --with NAME: filter to sessions that include a given person.
        # Resolve the input through the catalog so `--with bob` works even
        # when the actual catalog canonical is "Robert" (or vice-versa).
        if args.with_name:
            from .people import load_people, resolve_canonical
            people_cat = load_people(people_path)
            target_canonical, _ = resolve_canonical(args.with_name.strip(), people_cat)
            target_lower = target_canonical.lower()
            entries = [
                e for e in entries
                if any(p.lower() == target_lower for p in e.participants)
            ]

        total = len(entries)

        limit = 0 if args.all else max(0, int(args.limit or 0))
        if limit and total > limit:
            entries = entries[:limit]

        if args.json:
            import json as _json

            payload = [
                {
                    "session_id": e.session_id,
                    "session_dir": str(e.session_dir),
                    "started_at": e.started_at,
                    "date": e.date,
                    "duration_s": round(e.duration_s, 2),
                    "meeting_title": e.meeting_title,
                    "language": e.language,
                    "diarize_backend": e.diarize_backend,
                    "source_app": e.source_app,
                    "n_segments": e.n_segments,
                    "n_speakers": e.n_speakers,
                    "labeled": e.labeled,
                    "summarized": e.summarized,
                    "indexed": e.indexed,
                    "has_wavs": e.has_wavs,
                    "participants": e.participants,
                }
                for e in entries
            ]
            print(_json.dumps(payload, ensure_ascii=False, indent=2))
            sys.exit(0)

        _print_sessions_table(entries, total=total, limit=limit, indexed_known=indexed_ids is not None)
        sys.exit(0)

    # --list-people: read-only dump of the cross-session people catalog.
    # No mutations, no prompts — meant to be greppable / pipeable so users
    # can quickly check who they have registered before running things
    # like `--with NAME` or before manually editing people.toml.
    if args.list_people:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)

        from .people import load_people

        people_path = cfg.paths.resolve_people_file()
        people = load_people(people_path)

        if args.json:
            import json as _json

            payload = [
                {
                    "slug": p.slug,
                    "canonical": p.canonical,
                    "aliases": p.aliases,
                    "voice_id": p.voice_id,
                    "sample_count": p.sample_count,
                    "first_seen": p.first_seen,
                    "sessions": p.sessions,
                    "role": p.role,
                }
                for p in sorted(
                    people.values(),
                    key=lambda x: (-int(x.sample_count or 0), x.canonical.lower()),
                )
            ]
            print(_json.dumps(payload, ensure_ascii=False, indent=2))
            sys.exit(0)

        if not people:
            print(f"(no entries in {people_path})")
            print(
                "Tip: run `./jarvis-cli --label-speakers <id>` and accept the "
                "prompt to add people to the catalog."
            )
            sys.exit(0)

        ordered = sorted(
            people.values(),
            key=lambda p: (-int(p.sample_count or 0), p.canonical.lower()),
        )
        slug_w = max(len("Slug"), max(len(p.slug) for p in ordered))
        canon_w = max(len("Canonical"), max(len(p.canonical) for p in ordered))
        canon_w = min(canon_w, 30)
        alias_w = max(
            len("Aliases"),
            max(len(", ".join(p.aliases)) for p in ordered),
        )
        alias_w = min(alias_w, 40)

        header = (
            f"{'Slug':<{slug_w}}  {'Canonical':<{canon_w}}  "
            f"{'Sessions':>8}  {'First seen':<10}  {'Voice':<5}  "
            f"{'Aliases':<{alias_w}}"
        )
        print(f"Catalog: {people_path}")
        print(header)
        print("-" * len(header))
        for p in ordered:
            canon = p.canonical if len(p.canonical) <= canon_w else p.canonical[: canon_w - 1] + "…"
            aliases = ", ".join(p.aliases) if p.aliases else "—"
            if len(aliases) > alias_w:
                aliases = aliases[: alias_w - 1] + "…"
            voice = "yes" if p.voice_id else "—"
            print(
                f"{p.slug:<{slug_w}}  {canon:<{canon_w}}  "
                f"{int(p.sample_count or 0):>8}  "
                f"{p.first_seen or '—':<10}  {voice:<5}  "
                f"{aliases:<{alias_w}}"
            )
        print()
        print(f"{len(ordered)} person(s) registered.")
        sys.exit(0)

    # --recompute-people: refresh sample_count + first_seen + last_seen on
    # every catalog entry from the per-session TOMLs. Idempotent; the
    # canonical source of truth for "how many sessions has Bob been in?"
    # is the union of all `<id>.speakers.toml` files, so we re-derive
    # rather than trust whatever counters drifted in memory.
    if args.recompute_people:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)

        from .people import load_people, save_people, recompute_counts_from_sessions

        people_path = cfg.paths.resolve_people_file()
        people = load_people(people_path)
        if not people:
            print(f"(no entries in {people_path}; nothing to recompute)")
            print(
                "Tip: run `./jarvis-cli --label-speakers <id>` first to seed "
                "the catalog with at least one person."
            )
            sys.exit(0)

        before = {p.slug: (p.sample_count, p.first_seen, p.last_seen) for p in people.values()}
        recompute_counts_from_sessions(people, cfg.paths.sessions_dir)
        save_people(people, people_path)

        changed = 0
        for p in sorted(people.values(), key=lambda x: -int(x.sample_count or 0)):
            old_sc, old_fs, old_ls = before.get(p.slug, (0, "", ""))
            new_sc = int(p.sample_count or 0)
            if (new_sc, p.first_seen, p.last_seen) != (old_sc, old_fs, old_ls):
                changed += 1
                delta = new_sc - old_sc
                delta_str = f"{delta:+d}" if delta != 0 else " · "
                print(
                    f"  {p.slug:<20} {p.canonical:<25} samples={new_sc:>4} "
                    f"({delta_str})  last_seen={p.last_seen or '—'}"
                )
        print()
        print(
            f"Recomputed {len(people)} entries from "
            f"{cfg.paths.sessions_dir} — {changed} changed, "
            f"{len(people) - changed} unchanged."
        )
        print(f"Saved to {people_path}.")
        sys.exit(0)

    # --learn-voices: build/update the voice fingerprint store from sessions
    # that already have a speakers.toml mapping + others.wav. This is the
    # "learn from existing data" path of §3.9 Block B.
    if args.learn_voices:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)

        from .people import load_people, save_people
        from .voiceid import VoiceStoreModelMismatch, learn_from_sessions

        people_path = cfg.paths.resolve_people_file()
        people = load_people(people_path)
        if not people:
            print(f"(no entries in {people_path}; nothing to learn from)")
            print(
                "Tip: label at least one session first with "
                "`./jarvis-cli --label-speakers <id>` so there are names to "
                "attach voices to."
            )
            sys.exit(0)

        print(
            f"🎙️  Learning voice fingerprints from sessions under "
            f"{cfg.paths.sessions_dir}"
            + (" (rebuild)" if args.rebuild else "")
            + " ..."
        )
        try:
            store, stats = learn_from_sessions(
                cfg, rebuild=args.rebuild, people=people
            )
        except VoiceStoreModelMismatch as e:
            print(f"❌ {e}")
            sys.exit(2)
        store.save()
        # Persist the `voice_id` bookkeeping set on the people catalog.
        save_people(people, people_path)
        print()
        print(
            f"Scanned {stats.sessions_scanned} session(s); used "
            f"{stats.sessions_used}. Enrolled {stats.people_enrolled} "
            f"person(s) from {stats.embeddings_added} voice sample(s)."
        )
        skipped = (
            stats.skipped_no_mapping
            + stats.skipped_no_wav
            + stats.skipped_no_match
        )
        if skipped:
            print(
                f"Skipped: {stats.skipped_no_mapping} without a speakers.toml, "
                f"{stats.skipped_no_wav} without usable audio, "
                f"{stats.skipped_no_match} name(s) not in the catalog."
            )
        print(f"Voice store: {store.dir}")
        sys.exit(0)

    # --list-voices: read-only dump of the enrolled voice fingerprints.
    if args.list_voices:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)

        from .people import load_people
        from .voiceid import VoiceStore, _store_dir

        store = VoiceStore(_store_dir(cfg)).load()
        people = load_people(cfg.paths.resolve_people_file())

        if args.json:
            import json as _json

            payload = {
                "store_dir": str(store.dir),
                "model": store.model,
                "dim": store.dim,
                "people": [
                    {
                        "slug": slug,
                        "canonical": (
                            people[slug].canonical if slug in people else slug
                        ),
                        "n_samples": e.n_samples,
                        "first_enrolled": e.first_enrolled,
                        "updated": e.updated,
                    }
                    for slug, e in store.entries.items()
                ],
            }
            print(_json.dumps(payload, ensure_ascii=False, indent=2))
            sys.exit(0)

        if store.is_empty():
            print(f"(no voice fingerprints in {store.dir})")
            print(
                "Tip: run `./jarvis-cli --learn-voices` to enroll from labeled "
                "sessions, or label new sessions with `--label-speakers`."
            )
            sys.exit(0)

        print(f"Voice store: {store.dir}")
        print(f"Embedding model: {store.model or '?'} (dim {store.dim or '?'})")
        ordered = sorted(
            store.entries.values(), key=lambda e: -e.n_samples
        )
        name_w = max(
            len("Person"),
            max(
                len(people[e.slug].canonical if e.slug in people else e.slug)
                for e in ordered
            ),
        )
        header = (
            f"{'Person':<{name_w}}  {'Samples':>7}  "
            f"{'First':<10}  {'Updated':<10}"
        )
        print(header)
        print("-" * len(header))
        for e in ordered:
            name = people[e.slug].canonical if e.slug in people else e.slug
            print(
                f"{name:<{name_w}}  {e.n_samples:>7}  "
                f"{e.first_enrolled or '—':<10}  {e.updated or '—':<10}"
            )
        print()
        print(f"{len(ordered)} voice(s) enrolled.")
        sys.exit(0)

    # --forget-voice: drop a person's voice enrollment.
    if args.forget_voice:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)

        from .people import load_people, resolve_canonical, save_people
        from .voiceid import VoiceStore, _store_dir

        store = VoiceStore(_store_dir(cfg)).load()
        people_path = cfg.paths.resolve_people_file()
        people = load_people(people_path)

        # Resolve the target slug: try a catalog name/alias first, then a
        # literal slug already present in the store.
        _, person = resolve_canonical(args.forget_voice, people)
        target_slug = None
        if person is not None and person.slug in store.entries:
            target_slug = person.slug
        elif args.forget_voice in store.entries:
            target_slug = args.forget_voice
        if target_slug is None:
            print(
                f"❌ No voice enrollment found for '{args.forget_voice}'. "
                f"See `./jarvis-cli --list-voices`."
            )
            sys.exit(1)

        store.forget(target_slug)
        store.save()
        # Clear the bookkeeping bridge on the catalog if present.
        if target_slug in people and people[target_slug].voice_id:
            people[target_slug].voice_id = ""
            save_people(people, people_path)
        print(f"✓ Removed voice enrollment for '{target_slug}'.")
        sys.exit(0)

    # --re-finalize runs before loading audio/model: it only needs the
    # config to resolve sessions_dir.
    if args.re_finalize:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        from .storage import re_finalize_session

        try:
            outputs = re_finalize_session(
                cfg.paths.sessions_dir,
                args.re_finalize,
                people_path=cfg.paths.resolve_people_file(),
                me_name=cfg.speakers.me,
            )
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        print(f"📦 Session {args.re_finalize} regenerated:")
        for kind, path in outputs.items():
            print(f"   • {kind}: {path}")
        sys.exit(0)

    # --recover-*: ghost sessions (crash-interrupted recordings).
    if (
        args.recover_sessions
        or args.recover_transcribe
        or args.recover_discard
        or args.recover_discard_all
    ):
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        _apply_args(cfg, args)
        _run_recovery(cfg, args)
        sys.exit(0)

    # --export-obsidian <id> [--vault PATH]: write a self-contained
    # markdown note into an Obsidian vault, with `[[wikilinks]]` for every
    # participant and YAML frontmatter / decisions / action items / a
    # collapsed transcript. Read-only on `~/Jarvis_Logs`. See
    # `jarvis/export_obsidian.py` for the full layout.
    if args.export_obsidian:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        from .export_obsidian import (
            ObsidianExportError,
            export_session_to_obsidian,
        )
        try:
            result = export_session_to_obsidian(
                cfg,
                args.export_obsidian,
                vault_override=args.vault,
                people_path=cfg.paths.resolve_people_file(),
            )
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        except ObsidianExportError as e:
            print(f"❌ Obsidian export: {e}")
            sys.exit(2)
        print(f"✓ Exported {result.session_id} to Obsidian vault:")
        print(f"   {result.vault_root}")
        print(f"   • meeting: {result.meeting_path}")
        if result.people_created:
            print(f"   • People notes created ({len(result.people_created)}):")
            for p in result.people_created:
                print(f"      ✨ {p.name}")
        if result.people_refreshed:
            print(
                f"   • People notes refreshed "
                f"({len(result.people_refreshed)}): "
                + ", ".join(p.name for p in result.people_refreshed)
            )
        if result.daily_created:
            for p in result.daily_created:
                print(f"   • Daily note created: ✨ {p.name}")
        if result.daily_refreshed:
            for p in result.daily_refreshed:
                print(f"   • Daily note refreshed: ↻ {p.name}")
        if result.topics_created:
            print(f"   • Topic notes created ({len(result.topics_created)}):")
            for p in result.topics_created:
                print(f"      ✨ {p.name}")
        if result.topics_refreshed:
            print(
                f"   • Topic notes refreshed "
                f"({len(result.topics_refreshed)}): "
                + ", ".join(p.name for p in result.topics_refreshed)
            )
        print(
            "   Open the vault in Obsidian to see the meeting note, "
            "participants graph, and (when you enable the plugin) action "
            "items aggregated by the Tasks plugin."
        )
        sys.exit(0)

    # --export-obsidian-all: batch export every session (or a date-
    # filtered slice) into the vault. Shares one filesystem walk and
    # one people-catalog load across the entire run. Failures are
    # collected and reported at the end without aborting the batch.
    if args.export_obsidian_all:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        from .export_obsidian import (
            ObsidianExportError,
            export_sessions_to_obsidian,
        )
        from .storage import list_sessions

        people_path = cfg.paths.resolve_people_file()
        entries = list_sessions(
            cfg.paths.sessions_dir,
            since=args.since or "",
            until=args.until or "",
            people_path=people_path,
        )
        if args.limit and args.limit > 0:
            entries = entries[: args.limit]
        session_ids = [e.session_id for e in entries]
        if not session_ids:
            scope = []
            if args.since:
                scope.append(f"--since {args.since}")
            if args.until:
                scope.append(f"--until {args.until}")
            scope_str = (" with " + ", ".join(scope)) if scope else ""
            print(f"⚠️  No sessions to export{scope_str}.")
            sys.exit(0)

        # Stream a one-line progress per session so the user sees
        # something happening on long batches. The callable runs
        # inside the batch driver after each session is processed.
        def _progress(idx, total, sid, result, error):
            if error is not None:
                print(f"   [{idx:>3}/{total}] ✗ {sid}  ({error})")
            else:
                print(f"   [{idx:>3}/{total}] ✓ {sid}")

        print(
            f"📚 Exporting {len(session_ids)} session(s) to Obsidian "
            f"vault..."
        )
        try:
            batch = export_sessions_to_obsidian(
                cfg,
                session_ids,
                vault_override=args.vault,
                people_path=people_path,
                on_session=_progress,
            )
        except ObsidianExportError as e:
            print(f"❌ Obsidian export: {e}")
            sys.exit(2)

        print()
        print(
            f"✓ Batch export to {batch.vault_root}: "
            f"{batch.sessions_exported}/{batch.sessions_total} session(s) "
            f"exported"
            + (f", {batch.sessions_failed} failed" if batch.sessions_failed else "")
            + "."
        )
        print(
            f"   • Meeting notes written: {batch.meetings_written}\n"
            f"   • People notes created:  {batch.people_created_total} "
            f"(refreshed: {batch.people_refreshed_total})\n"
            f"   • Daily notes created:   {batch.daily_created_total} "
            f"(refreshed: {batch.daily_refreshed_total})\n"
            f"   • Topic notes created:   {batch.topics_created_total} "
            f"(refreshed: {batch.topics_refreshed_total})"
        )
        if batch.failures:
            print()
            print("   Failures (run individually with `--export-obsidian <id>` to debug):")
            for sid, err in batch.failures:
                print(f"      ✗ {sid}: {err}")
        sys.exit(0 if not batch.failures else 3)

    # --export-architecture / --export-architecture-all: write standalone
    # architecture notes that link back to the meeting note. Additive and
    # non-destructive: never touches meeting/people/daily/topic notes, so it
    # is safe alongside a hand-organized vault.
    if args.export_architecture or args.export_architecture_all:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)

        from .export_obsidian import (
            ObsidianExportError,
            export_architecture_to_obsidian,
        )

        def _run_export_architecture(session_id: str) -> str:
            try:
                result = export_architecture_to_obsidian(
                    cfg, session_id, vault_override=args.vault
                )
            except FileNotFoundError as e:
                print(f"❌ {session_id}: {e}")
                return "failed"
            except ObsidianExportError as e:
                print(f"❌ {session_id}: Architecture export: {e}")
                return "failed"
            if result.skipped:
                return "skipped"
            print(f"   ✓ {session_id} → {result.path}")
            return "ok"

        if args.export_architecture:
            status = _run_export_architecture(args.export_architecture)
            if status == "skipped":
                print(
                    f"↷ {args.export_architecture}: no architecture content "
                    f"(generate it with --architecture). Nothing written."
                )
            sys.exit(0 if status in {"ok", "skipped"} else 3)

        from .storage import list_sessions

        people_path = cfg.paths.resolve_people_file()
        entries = list_sessions(
            cfg.paths.sessions_dir,
            since=args.since or "",
            until=args.until or "",
            people_path=people_path,
        )
        if args.limit and args.limit > 0:
            entries = entries[: args.limit]
        if not entries:
            print(f"⚠️  No sessions found under {cfg.paths.sessions_dir}")
            sys.exit(0)

        print(
            f"🏛️  Exporting standalone architecture notes for "
            f"{len(entries)} session(s)..."
        )
        ok_count = 0
        skipped_count = 0
        fail_count = 0
        for entry in entries:
            status = _run_export_architecture(entry.session_id)
            if status == "ok":
                ok_count += 1
            elif status == "skipped":
                skipped_count += 1
            else:
                fail_count += 1
        print(
            f"✓ Architecture export complete: {ok_count} written, "
            f"{skipped_count} skipped (no arch content), {fail_count} failed."
        )
        sys.exit(0 if fail_count == 0 else 3)

    # --set-title <id> [--title "..."]: rename an existing session by editing
    # `metadata.meeting_title` in the JSON and regenerating the derived
    # outputs (MD/TXT/SRT) via re_finalize_session(). Designed for the
    # workflow "I never label meetings at the start; I rename them at the
    # end (or days later) when I know what they were about".
    if args.set_title:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        import json as _json

        from .storage import re_finalize_session, resolve_session_dir

        session_id = args.set_title
        try:
            session_dir = resolve_session_dir(
                cfg.paths.sessions_dir, session_id, must_exist=True
            )
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)

        # Source of the new title: --title wins; otherwise prompt on stdin.
        # `--title ""` is treated as "clear the title" (intentional).
        if args.title is not None:
            new_title = args.title.strip()
        else:
            if not sys.stdin.isatty():
                print(
                    "❌ --set-title needs a title. Pass `--title \"...\"` "
                    "(or `--title \"\"` to clear), or run from a terminal so "
                    "Jarvis can prompt you."
                )
                sys.exit(2)
            print(f"📝 Setting title for {session_id}")
            print("   (Enter to clear an existing title, Ctrl+C to cancel)")
            try:
                new_title = input("   Title: ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n(cancelled)")
                sys.exit(0)

        json_path = session_dir / f"{session_id}.json"
        try:
            with open(json_path, encoding="utf-8") as f:
                data = _json.load(f)
        except (OSError, _json.JSONDecodeError) as e:
            print(f"❌ Could not read {json_path}: {e}")
            sys.exit(1)

        md = data.setdefault("metadata", {})
        if not isinstance(md, dict):
            md = {}
            data["metadata"] = md
        old_title = str(md.get("meeting_title", ""))
        md["meeting_title"] = new_title

        try:
            with open(json_path, "w", encoding="utf-8") as f:
                _json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError as e:
            print(f"❌ Could not write {json_path}: {e}")
            sys.exit(1)

        try:
            outputs = re_finalize_session(
                cfg.paths.sessions_dir,
                session_id,
                people_path=cfg.paths.resolve_people_file(),
                me_name=cfg.speakers.me,
            )
        except FileNotFoundError as e:
            print(f"❌ Re-finalize: {e}")
            sys.exit(1)

        action = "cleared" if not new_title else f'set to "{new_title}"'
        print(f"✓ {session_id}: title {action}.")
        if old_title and old_title != new_title:
            print(f'  (was: "{old_title}")')
        print("  Regenerated:")
        for kind, path in outputs.items():
            print(f"   • {kind}: {path}")
        print(
            "  Hint: run `./jarvis-cli --reindex` to propagate the new "
            "title into the RAG index."
        )
        sys.exit(0)

    # --architecture / --architecture-all: architecture-only backfill.
    # Writes only <session>.architecture.md + .architecture.json. It reads
    # existing summary artifacts as context but does NOT rewrite summary,
    # decisions, action items, topics, metrics/hash, RAG, or Obsidian notes.
    if args.architecture or args.architecture_all:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        if args.llm_preset:
            try:
                _apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)

        from .llm import (
            LLMAuthError,
            LLMConfigError,
            LLMError,
            LLMRateLimitError,
            LLMTransportError,
        )
        from .pipelines.summarize import (
            SummarizeError,
            summarize_architecture_session,
        )
        from .storage import resolve_session_dir

        def _has_architecture(session_id: str) -> bool:
            try:
                sdir = resolve_session_dir(cfg.paths.sessions_dir, session_id)
            except Exception:
                return False
            return (sdir / f"{session_id}.architecture.json").exists()

        def _run_architecture(session_id: str) -> str:
            try:
                result = summarize_architecture_session(cfg, session_id)
                return "skipped" if result.skipped else "ok"
            except FileNotFoundError as e:
                print(f"❌ {session_id}: {e}")
            except SummarizeError as e:
                print(f"❌ {session_id}: Architecture: {e}")
            except LLMAuthError as e:
                print(f"❌ Auth: {e}")
                raise
            except LLMConfigError as e:
                print(f"❌ Config: {e}")
                raise
            except LLMRateLimitError as e:
                print(f"⚠️  {session_id}: Rate limited: {e}")
            except LLMTransportError as e:
                print(f"⚠️  {session_id}: Transport: {e}")
            except LLMError as e:
                print(f"❌ {session_id}: LLM error: {e}")
            return "failed"

        if args.architecture:
            try:
                status = _run_architecture(args.architecture)
            except (LLMAuthError, LLMConfigError):
                sys.exit(2)
            sys.exit(0 if status in {"ok", "skipped"} else 3)

        from .storage import list_sessions

        entries = list_sessions(
            cfg.paths.sessions_dir,
            people_path=cfg.paths.resolve_people_file(),
        )
        if not entries:
            print(f"⚠️  No sessions found under {cfg.paths.sessions_dir}")
            sys.exit(0)

        ok_count = 0
        skipped_count = 0
        exists_count = 0
        fail_count = 0
        try:
            for entry in entries:
                # Skip sessions that already have architecture artifacts so
                # re-running the backfill doesn't re-spend tokens. Pass
                # --force to regenerate them.
                if not args.force and _has_architecture(entry.session_id):
                    exists_count += 1
                    print(
                        f"   ⏭️  {entry.session_id}: architecture already "
                        f"exists (use --force to regenerate)"
                    )
                    continue
                status = _run_architecture(entry.session_id)
                if status == "ok":
                    ok_count += 1
                elif status == "skipped":
                    skipped_count += 1
                else:
                    fail_count += 1
        except (LLMAuthError, LLMConfigError):
            sys.exit(2)
        print(
            f"✓ Architecture backfill complete: {ok_count} succeeded, "
            f"{exists_count} already present, {skipped_count} skipped "
            f"(no arch content), {fail_count} failed."
        )
        sys.exit(0 if fail_count == 0 else 3)

    # --summarize / --re-summarize: standalone post-session pipeline (§5.18).
    # Reads <session>.md + <session>.json, sends them through the configured
    # LLM, writes back <session>.summary.md + .decisions.json + .action_items.json
    # + .summary.metrics.json + .summary.hash. --re-summarize bypasses the
    # idempotency hash.
    if args.summarize or args.re_summarize:
        session_id = args.summarize or args.re_summarize
        force = bool(args.re_summarize)
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        if args.llm_preset:
            try:
                _apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        from .llm import (
            LLMAuthError,
            LLMConfigError,
            LLMError,
            LLMRateLimitError,
            LLMTransportError,
        )
        from .pipelines.summarize import SummarizeError, summarize_session

        try:
            summarize_session(cfg, session_id, force=force)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        except SummarizeError as e:
            print(f"❌ Summarize: {e}")
            sys.exit(3)
        except LLMAuthError as e:
            print(f"❌ Auth: {e}")
            sys.exit(2)
        except LLMConfigError as e:
            print(f"❌ Config: {e}")
            sys.exit(2)
        except LLMRateLimitError as e:
            print(f"⚠️  Rate limited: {e}")
            sys.exit(3)
        except LLMTransportError as e:
            print(f"⚠️  Transport: {e}")
            sys.exit(3)
        except LLMError as e:
            print(f"❌ LLM error: {e}")
            sys.exit(3)
        sys.exit(0)

    # --reindex / --reindex --rebuild: cross-session RAG index (§5.19).
    # Standalone: scans every session under cfg.paths.sessions_dir and
    # builds or refreshes ~/Jarvis_Logs/rag/<name>.leann. With --rebuild
    # it wipes the index files first (needed after changing the embedding
    # model, since stored vectors are dimension-specific).
    if args.reindex:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        from .rag import RagDisabledError, RagIndexError, index_stats, rebuild_index

        if not args.rebuild:
            # Incremental "scan everything but reuse what's already indexed":
            # bootstrap the index if missing, otherwise loop add_session()
            # over every session — duplicates are skipped silently.
            from .rag import add_session
            from .storage import resolve_session_dir

            sessions_root = cfg.paths.sessions_dir
            if not sessions_root.exists():
                print(f"❌ No sessions directory at {sessions_root}")
                sys.exit(1)
            try:
                from .rag.index import _discover_sessions

                discovered = _discover_sessions(sessions_root)
            except Exception as e:
                print(f"❌ Could not enumerate sessions: {e}")
                sys.exit(3)
            if not discovered:
                print(f"⚠️  No sessions found under {sessions_root}")
                sys.exit(0)
            total_added = 0
            total_skipped = 0
            bootstrapped = False
            for sess_id, sess_dir in discovered:
                try:
                    stats = add_session(cfg, sess_dir, sess_id)
                except RagDisabledError as e:
                    print(f"❌ {e}")
                    sys.exit(2)
                except RagIndexError as e:
                    print(f"❌ RAG: {e}")
                    sys.exit(3)
                total_added += stats.get("added", 0)
                total_skipped += stats.get("skipped", 0)
                bootstrapped = bootstrapped or stats.get("bootstrapped", False)
            stats_info = index_stats(cfg)
            print(
                f"✓ Incremental reindex: {len(discovered)} session(s) scanned, "
                f"{total_added} chunk(s) added, {total_skipped} skipped "
                f"(already present)."
            )
            print(
                f"   • index: {stats_info.get('index_path')} "
                f"({stats_info.get('size_mb', '?')} MB)"
            )
            sys.exit(0)

        # --reindex --rebuild: wipe + full re-embed.
        sessions_root = cfg.paths.sessions_dir
        if not sessions_root.exists():
            print(f"❌ No sessions directory at {sessions_root}")
            sys.exit(1)
        print(
            f"🔨 Rebuilding RAG index from scratch (this will re-embed every session)..."
        )
        try:
            result = rebuild_index(cfg, sessions_root)
        except RagDisabledError as e:
            print(f"❌ {e}")
            sys.exit(2)
        except RagIndexError as e:
            print(f"❌ RAG: {e}")
            sys.exit(3)
        print(
            f"✓ Rebuild complete: {result['sessions']} session(s) indexed, "
            f"{result['chunks']} chunk(s) embedded."
        )
        print(f"   • index: {result['index_path']}")
        if result["deleted"]:
            print(f"   • removed {len(result['deleted'])} stale file(s).")
        sys.exit(0)

    # --search: semantic retrieval debug, no LLM in the loop.
    if args.search is not None:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        from .pipelines.ask import _build_metadata_filters
        from .rag import RagDisabledError, RagIndexError, search
        from .rag._quiet import init_quiet_loggers

        init_quiet_loggers()
        filters = _build_metadata_filters(
            since=args.since,
            until=args.until,
            session_id=args.ask_session,
            chunk_type=args.chunk_type,
            person=args.person,
            extra=None,
        )
        try:
            results = search(cfg, args.search, top_k=args.k, metadata_filters=filters)
        except RagDisabledError as e:
            print(f"❌ {e}")
            sys.exit(2)
        except RagIndexError as e:
            print(f"❌ RAG: {e}")
            sys.exit(3)
        if not results:
            print(
                f"(no results for {args.search!r}. "
                f"Run `./jarvis-cli --reindex` first if the index is empty.)"
            )
            sys.exit(0)
        print(f"🔎 Top {len(results)} match(es) for: {args.search!r}\n")
        for i, r in enumerate(results, start=1):
            md = r.metadata
            header_bits = [f"#{i}", f"score={r.score:.3f}"]
            if md.get("type"):
                header_bits.append(f"type={md['type']}")
            if md.get("session_id"):
                header_bits.append(md["session_id"])
            if md.get("date"):
                header_bits.append(md["date"])
            if md.get("speaker"):
                header_bits.append(f"speaker={md['speaker']}")
            print("  [" + " | ".join(header_bits) + "]")
            # Indent body 4 spaces so the eye separates results.
            for line in r.text.splitlines():
                print(f"    {line}")
            print()
        sys.exit(0)

    # --ask: full RAG pipeline (retrieval + LLM) — the day-to-day flag.
    if args.ask is not None:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        if args.llm_preset:
            try:
                _apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        from .pipelines.ask import AskError, ask
        from .rag._quiet import init_quiet_loggers

        init_quiet_loggers()
        # --no-plan wins over config; otherwise None lets ask() use cfg.rag.auto_plan.
        plan_override: bool | None = False if args.no_plan else None
        try:
            result = ask(
                cfg,
                args.ask,
                top_k=args.k,
                since=args.since,
                until=args.until,
                session_id=args.ask_session,
                chunk_type=args.chunk_type,
                person=args.person,
                auto_plan=plan_override,
                wide=args.wide or None,
            )
        except AskError as e:
            print(f"❌ {e}")
            sys.exit(3)
        # When --show-plan is on, print the planner's decision BEFORE
        # the answer so the user can see what filters were applied and
        # why. Helpful while the planner heuristics are still maturing.
        if args.show_plan and result.metrics.used_planner:
            print("🧭 Planner:")
            if result.metrics.planner_reasoning:
                print(f"   reasoning: {result.metrics.planner_reasoning}")
            # The applied filters live in the retrieved chunks' metadata,
            # but it's easier to surface them through the metric we
            # already track: just say whether a fallback kicked in.
            if result.metrics.fallback_triggered:
                print(
                    "   note: filtered search returned 0 chunks, "
                    "retried unfiltered"
                )
            print()
        # Wide-mode banner. We always show this when wide kicked in so
        # the user understands why they're seeing more tokens billed —
        # especially in the auto-fallback case, where they didn't ask
        # for wide explicitly.
        if result.metrics.wide_mode:
            verb = (
                "forced via --wide"
                if result.metrics.wide_mode == "forced"
                else "auto-fallback (no chunks matched)"
            )
            trunc = " (truncated)" if result.metrics.wide_truncated else ""
            print(
                f"📜 Wide mode {verb}: loaded "
                f"{result.metrics.wide_sessions_loaded}/"
                f"{result.metrics.wide_sessions_considered} session(s), "
                f"{result.metrics.wide_total_chars:,} chars{trunc}."
            )
            print()
        print(result.answer)
        if result.sources:
            print()
            print(f"📚 Sources ({len(result.sources)}):")
            for sid in result.sources:
                print(f"   • {sid}")
        m = result.metrics
        print()
        plan_bit = (
            f"  planner={m.planner_ms:.0f} ms"
            if m.used_planner
            else ""
        )
        fallback_bit = "  (fallback)" if m.fallback_triggered else ""
        print(
            f"⏱️ {plan_bit}  retrieval={m.retrieval_ms:.0f} ms  "
            f"llm={m.llm_ms:.0f} ms  total={m.total_ms:.0f} ms  "
            f"chunks={m.retrieved_chunks}{fallback_bit}  "
            f"tokens=({m.llm_input_tokens} in / {m.llm_output_tokens} out)"
            + (f"  cost=${m.llm_cost_usd:.4f}" if m.llm_cost_usd else "")
        )
        sys.exit(0)

    # --label-speakers: interactive TUI for assigning names to SPEAKER_XX
    # by listening to fragments. Only needs the config to resolve sessions_dir.
    if args.label_speakers:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        from .label_speakers import label_speakers_cli

        label_speakers_cli(
            cfg.paths.sessions_dir,
            args.label_speakers,
            people_path=cfg.paths.resolve_people_file(),
            cfg=cfg,
        )
        sys.exit(0)

    # --llm-smoke: round-trip a short prompt against the configured LLM and
    # exit. No audio, no Whisper. Useful to verify the provider wiring
    # (base_url + api_key + model). Implements §5.17 acceptance.
    if args.llm_smoke is not None:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        if args.llm_preset:
            try:
                _apply_llm_preset(cfg, args.llm_preset)
            except KeyError as e:
                # KeyError wraps its message in quotes and escapes \n.
                # Use args[0] to get the raw, multi-line text.
                print(f"❌ {e.args[0] if e.args else e}")
                sys.exit(2)
        from .llm import (
            LLMAuthError,
            LLMConfigError,
            LLMError,
            LLMRateLimitError,
            LLMTransportError,
            make_client,
        )

        try:
            client = make_client(cfg)
        except LLMAuthError as e:
            print(f"❌ Auth: {e}")
            sys.exit(2)
        except LLMConfigError as e:
            print(f"❌ Config: {e}")
            sys.exit(2)

        # Provider-agnostic banner: pull display values from the sub-config
        # that corresponds to the active provider.
        sub_cfg = getattr(cfg.llm, cfg.llm.provider, None)
        display_model = getattr(sub_cfg, "model", "?") if sub_cfg else "?"
        display_url = getattr(sub_cfg, "base_url", None) if sub_cfg else None
        display_audit = getattr(sub_cfg, "audit_log", "") if sub_cfg else ""

        prompt = args.llm_smoke
        print(f"🧠 LLM smoke test")
        print(f"   provider: {cfg.llm.provider}")
        print(f"   model:    {display_model}")
        if display_url:
            print(f"   url:      {display_url}")
        print(f"   audit:    {display_audit or '(disabled)'}")
        print(f"   prompt:   {prompt!r}")
        print()
        try:
            response = client.complete(
                prompt,
                system="You are concise. Reply with at most one short sentence.",
                max_tokens=128,
            )
        except LLMRateLimitError as e:
            print(f"⚠️  Rate limited: {e}")
            sys.exit(3)
        except LLMTransportError as e:
            print(f"⚠️  Transport: {e}")
            sys.exit(3)
        except LLMError as e:
            print(f"❌ LLM error: {e}")
            sys.exit(3)

        print(f"📝 Response:\n   {response.text.strip()}")
        print()
        print("📊 Stats:")
        print(f"   tokens:    {response.input_tokens} in  /  {response.output_tokens} out")
        if response.cache_read_tokens or response.cache_creation_tokens:
            print(
                f"   cache:     {response.cache_read_tokens} read / "
                f"{response.cache_creation_tokens} write"
            )
        print(f"   latency:   {response.latency_ms:.0f} ms")
        if response.cost_usd is not None:
            print(f"   cost:      ${response.cost_usd:.6f} USD")
        print(f"   stop:      {response.stop_reason or '(unknown)'}")
        print(f"   actual model: {response.model}")
        sys.exit(0)

    # --reprocess-whisperx / --reprocess-pyannote: offline session tools.
    if args.reprocess_whisperx and args.reprocess_pyannote:
        print("❌ Use only one of --reprocess-whisperx or --reprocess-pyannote.")
        sys.exit(2)

    if args.reprocess_pyannote:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        _apply_args(cfg, args)
        cuda_paths = setup_cuda_libs()
        if cuda_paths:
            print(f"🔧 CUDA libs added to LD_LIBRARY_PATH ({len(cuda_paths)} paths).")

        from .reprocess import reprocess_session_with_pyannote

        try:
            reprocess_session_with_pyannote(
                cfg=cfg,
                session_id=args.reprocess_pyannote,
                printer=print,
            )
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        except RuntimeError as e:
            print(f"❌ {e}")
            sys.exit(1)
        sys.exit(0)

    # --reprocess-whisperx: re-transcribes both WAVs from scratch and
    # regenerates all outputs. Applies the same speaker hint flags as
    # the live flow (--max-speakers, --num-speakers, --min-speakers).
    if args.reprocess_whisperx:
        config_path = Path(args.config).expanduser() if args.config else None
        try:
            config_data, _ = load_config_file(config_path)
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        apply_config_data(cfg, config_data)
        # Apply CLI args BEFORE reprocess: --max-speakers / --cpu / etc.
        # are relevant for the reprocess.
        _apply_args(cfg, args)
        cuda_paths = setup_cuda_libs()
        if cuda_paths:
            print(f"🔧 CUDA libs added to LD_LIBRARY_PATH ({len(cuda_paths)} paths).")

        from .reprocess import reprocess_session_with_whisperx

        try:
            reprocess_session_with_whisperx(
                cfg=cfg,
                session_id=args.reprocess_whisperx,
                lang_override=args.lang,  # None if --lang was not passed
                printer=print,
            )
        except FileNotFoundError as e:
            print(f"❌ {e}")
            sys.exit(1)
        sys.exit(0)

    # Priority: defaults < TOML file < CLI flags.
    config_path = Path(args.config).expanduser() if args.config else None
    try:
        config_data, resolved = load_config_file(config_path)
    except FileNotFoundError as e:
        print(f"❌ {e}")
        sys.exit(1)
    file_warnings = apply_config_data(cfg, config_data)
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
    )

    state = {"running": True}

    def handler(signum, frame):
        if not state["running"]:
            print("\n⚠️  Forced exit.")
            sys.exit(1)
        print("\n⏹️  Stopping recording...")
        state["running"] = False

    signal.signal(signal.SIGINT, handler)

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
            printer(f"   1) Label speakers (interactive, recommended):")
            printer(f"        ./jarvis-cli --label-speakers {session_id}")
            printer(f"   2) Regenerate transcript with real names:")
            printer(f"        ./jarvis-cli --re-finalize {session_id}")
            printer(f"   3) Run AI summary (decisions + action items):")
            printer(f"        ./jarvis-cli --summarize {session_id}")
            printer(f"   4) Ask cross-meeting questions (after step 3):")
            printer(f"        ./jarvis-cli --ask 'qué decidimos hoy?'")
            printer(f"        # The LLM planner auto-filters by date/type;")
            printer(f"        # add --show-plan to see what it decided, or")
            printer(f"        # --no-plan to disable and pass --type/--since manually.")
            printer(f"   (To auto-run the summary at session close, set "
                    f"`[summarize] auto = true` in ~/.config/jarvis/config.toml)")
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
        mark_recording_stop()
        print("✅ Jarvis offline.")


def _make_master_chunk(path, speaker: str, timestamp: str):
    # Compatibility shim: the real implementation moved to transcribe.py so
    # session recovery can reuse it.
    from .transcribe import make_master_chunk

    return make_master_chunk(path, speaker, timestamp)


def _print_sessions_table(
    entries: list,
    *,
    total: int,
    limit: int,
    indexed_known: bool,
) -> None:
    """Render `list_sessions()` rows as a compact ANSI-friendly table.

    Column layout (no external deps, just `print`):
      session_id  date+time  duration  speakers  L S I  title

    `L`/`S`/`I` use ✓ / ✗ for known status and a dim `?` for "unknown"
    (only possible for I when the RAG index does not exist yet).
    """
    from .storage import format_hms, SessionListEntry  # type: ignore[no-redef]  # noqa: F401

    if not entries:
        print("(no sessions match the current filters)")
        return

    def _fmt_participants(names: list[str], max_show: int = 2) -> str:
        """Render the people list as `Bob, Alice +1` (compact, fixed-ish)."""
        if not names:
            return "—"
        head = ", ".join(names[:max_show])
        extra = len(names) - max_show
        if extra > 0:
            return f"{head} +{extra}"
        return head

    # Pre-compute column widths from the rows we'll actually print so the
    # table doesn't waste space on padding for sessions we filtered out.
    id_w = max(len("ID"), max(len(e.session_id) for e in entries))
    title_w = max(
        len("Title"),
        max(len(e.meeting_title) if e.meeting_title else len("(untitled)") for e in entries),
    )
    title_w = min(title_w, 40)  # cap so the People column has room

    participants_strs = [_fmt_participants(e.participants) for e in entries]
    people_w = max(len("People"), max(len(s) for s in participants_strs))
    people_w = min(people_w, 30)

    header = (
        f"{'ID':<{id_w}}  {'Started':<16}  {'Dur':>8}  "
        f"{'Spk':>3}  L S I  {'Title':<{title_w}}  {'People':<{people_w}}"
    )
    print(header)
    print("-" * len(header))

    def _check(b: bool | None) -> str:
        if b is True:
            return "✓"
        if b is False:
            return "✗"
        return "?"  # unknown

    for e, ppl in zip(entries, participants_strs):
        started = e.started_at[:16].replace("T", " ") if e.started_at else (e.date or "")
        dur = format_hms(e.duration_s) if e.duration_s else "—"
        title = e.meeting_title or "(untitled)"
        if len(title) > title_w:
            title = title[: title_w - 1] + "…"
        if len(ppl) > people_w:
            ppl = ppl[: people_w - 1] + "…"
        line = (
            f"{e.session_id:<{id_w}}  {started:<16}  {dur:>8}  "
            f"{e.n_speakers:>3}  {_check(e.labeled)} {_check(e.summarized)} "
            f"{_check(e.indexed)}  {title:<{title_w}}  {ppl:<{people_w}}"
        )
        print(line)

    # Summary line + legend.
    shown = len(entries)
    untitled = sum(1 for e in entries if not e.meeting_title)
    unlabeled = sum(1 for e in entries if not e.labeled)
    unsummarized = sum(1 for e in entries if not e.summarized)
    unindexed = sum(1 for e in entries if not e.indexed)

    print()
    truncated = f" of {total} total (use --all to see all)" if limit and total > shown else ""
    print(f"{shown} session(s){truncated}.")
    pending_bits: list[str] = []
    if untitled:
        pending_bits.append(f"{untitled} untitled")
    if unlabeled:
        pending_bits.append(f"{unlabeled} unlabeled")
    if unsummarized:
        pending_bits.append(f"{unsummarized} unsummarized")
    if unindexed:
        pending_bits.append(f"{unindexed} unindexed")
    if pending_bits:
        print(f"Pending: {', '.join(pending_bits)}.")
    print(
        "Legend: L=labeled  S=summarized  I=indexed in RAG  "
        + ("(? = no RAG index yet)" if not indexed_known else "")
    )
    print()
    print("Tips:")
    print("  • Rename an untitled session:  ./jarvis-cli --set-title <id> --title \"...\"")
    print("  • Label speakers:              ./jarvis-cli --label-speakers <id>")
    print("  • Summarize (after labeling):  ./jarvis-cli --summarize <id>")
    print("  • Add unindexed to RAG:        ./jarvis-cli --reindex")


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
