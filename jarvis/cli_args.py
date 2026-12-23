"""The jarvis-cli argument parser: one function per area, called in the order
the help shows them."""

from __future__ import annotations

import argparse


def _add_recording_args(p: argparse.ArgumentParser) -> None:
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
        "--record-only", action="store_true",
        help=(
            "Client mode: record only (no model, no diarization, no summary) "
            "into the client outbox ([client] outbox_dir), then hand the "
            "session to jarvis-server for processing. Needs no GPU/torch."
        ),
    )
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


def _add_device_args(p: argparse.ArgumentParser) -> None:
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


def _add_compute_args(p: argparse.ArgumentParser) -> None:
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


def _add_diarization_args(p: argparse.ArgumentParser) -> None:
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


def _add_session_repair_args(p: argparse.ArgumentParser) -> None:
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
            "appears in the H1 of the transcript and the Obsidian note. "
            "The value comes from `--title \"...\"`; if `--title` is omitted, "
            "Jarvis prompts on stdin (only when it's a TTY). Use "
            "`--title \"\"` to clear an existing title. Useful for sessions "
            "you recorded without a title at the start and want to label "
            "later."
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


def _add_export_args(p: argparse.ArgumentParser) -> None:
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


def _add_reprocess_args(p: argparse.ArgumentParser) -> None:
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


def _add_list_sessions_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--list-sessions", action="store_true",
        help=(
            "Standalone mode: list every session under sessions_dir with "
            "title, duration, speaker count, and a status grid showing "
            "whether each one is labeled (L) and summarized (S). Pairs "
            "naturally with --set-title to find untitled sessions, and with "
            "--label-speakers / --summarize for the rest of the workflow. "
            "Honors --since/--until (YYYY-MM-DD) to scope by date, --limit N "
            "to cap the rows, and the --unlabeled/--untitled/--unsummarized "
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
        "--with", dest="with_name", default="", metavar="NAME",
        help=(
            "Filter for --list-sessions: only show sessions where NAME is "
            "a participant. Aliases from `~/.config/jarvis/people.toml` are "
            "resolved, so `--with bob` matches a session labeled with "
            "either 'Bob' or 'Robert' if Robert is registered as an "
            "alias. Case-insensitive."
        ),
    )


def _add_people_args(p: argparse.ArgumentParser) -> None:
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


def _add_llm_args(p: argparse.ArgumentParser) -> None:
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
            "items, topics, hashes, or Obsidian notes. Use this to add "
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
        "--since", metavar="YYYY-MM-DD", default=None,
        help=(
            "Restrict --list-sessions / --export-obsidian-all to sessions "
            "on or after this ISO date. Combine with --until for a range."
        ),
    )
    p.add_argument(
        "--until", metavar="YYYY-MM-DD", default=None,
        help=(
            "Restrict --list-sessions / --export-obsidian-all to sessions "
            "on or before this ISO date."
        ),
    )
    p.add_argument(
        "--rebuild", action="store_true",
        help=(
            "When used with `--learn-voices`, wipes the "
            "voice store before re-embedding (needed after changing the "
            "embedding model). No effect on its own."
        ),
    )


def _add_config_args(p: argparse.ArgumentParser) -> None:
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


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="jarvis",
        description=(
            "Local meeting transcription with Whisper. "
            "Captures mic + system audio in parallel and tags each turn."
        ),
    )
    _add_recording_args(p)
    _add_device_args(p)
    _add_compute_args(p)
    _add_diarization_args(p)
    _add_session_repair_args(p)
    _add_export_args(p)
    _add_reprocess_args(p)
    _add_list_sessions_args(p)
    _add_people_args(p)
    _add_llm_args(p)
    _add_config_args(p)
    return p.parse_args(argv)
