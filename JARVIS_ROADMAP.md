# Jarvis — Roadmap

Living list of proposed improvements to the local transcription pipeline
before connecting it to Claude for meeting reports, summaries, and Q&A.

Tick each checkbox as the item is implemented.

---

## 0. Foundation already implemented in `python -m jarvis` (`./jarvis-cli`)

Status of the improvements applied in previous iterations on top of the
original script.

### Stability and startup

- [x] CUDA `LD_LIBRARY_PATH` configured **before** importing `faster-whisper`
- [x] `pyaudio` removed (it was unused)
- [x] Clean `Ctrl+C` handling via `signal.SIGINT` + custom handler
- [x] `ffmpeg` launched with `start_new_session=True` (Python controls its lifecycle)
- [x] Staged shutdown of `ffmpeg`: `SIGINT (5s) → SIGTERM (3s) → SIGKILL`
- [x] `pactl` with explicit error handling (no bare `except:`)

### Audio capture

- [x] `amix` with `duration=longest` and `normalize=0` (does not cut when audio pauses)
- [x] Independent gains (`MIC_GAIN`, `SYSTEM_GAIN`)
- [x] Per-input preprocessing in `ffmpeg`: `highpass=80 → afftdn → dynaudnorm`
- [x] Master `.wav` recording always on disk (backup + source for the single-pass)
- [x] RMS check **before** writing the chunk

### Chunking

- [x] Silence-based chunking (custom VAD in Python, not fixed time windows)
- [x] 300 ms pre-roll so the attack of words is not clipped
- [x] Close on sustained silence (≥ 700 ms)
- [x] Hard cap of 30 s (`MAX_CHUNK_MS`) to stay within the Whisper window

### Transcription

- [x] `large-v3` model on CUDA with `compute_type="float16"`
- [x] Language prompt at startup: `es` / `en` / `auto`, default `es`
- [x] `auto` mode restricts detection to `{es, en}` (does not confuse with pt/it/ca)
- [x] `temperature=[0.0, 0.2, 0.4, 0.6]` with automatic fallback
- [x] `condition_on_previous_text=False` (cuts off hallucination chains)
- [x] Permissive thresholds for accents: `log_prob_threshold=-1.5`,
      `compression_ratio_threshold=2.6`, `no_speech_threshold=0.6`
- [x] Filtering by `no_speech_prob` / `avg_logprob`, not by string length
- [x] Rolling context (last sentences as `initial_prompt`)
- [x] Open-ended glossary removed (replaced with surgical `proper_nouns`)
- [x] List of proper nouns / terms configurable via CLI (`--names`,
      `--names-file`), interactive prompt or TOML — injected into
      `initial_prompt` to recognize names from another language without
      contaminating the domain (e.g. "Jacobo" inside an English conversation)
- [x] Post-Whisper anti-hallucination filter with a blacklist of subtitle
      signatures ("Subtitles by …", "Thanks for watching", "Gracias por ver",
      "♪", "[Music]", …) — overridable from TOML
- [x] Real per-segment timestamps (chunk offset + `seg.start/end`)

### Outputs

- [x] Daily log `~/Jarvis_Logs/jarvis_log_YYYY-MM-DD.txt`
- [x] Per session in `~/Jarvis_Logs/sessions/`:
  - [x] `session_*.mic.wav` (microphone master)
  - [x] `session_*.others.wav` (system master)
  - [x] `session_*.txt` (text with timestamps + speaker)
  - [x] `session_*.json` (segments with `lang`, `speaker`, metrics, metadata)
  - [x] `session_*.srt`
  - [x] `session_*.md` (structured for downstream LLM use)

### Portability

- [x] Linux + PipeWire/PulseAudio (default automatic)
- [x] macOS (avfoundation) — requires `JARVIS_MONITOR` (BlackHole)
- [x] Windows (dshow) — requires `JARVIS_MIC`/`JARVIS_MONITOR`
- [x] CUDA libs auto-detection via `site.getsitepackages()` (not Python-version-hardcoded)
- [x] Compute device auto-detection (`cuda/float16` if GPU present, `cpu/int8` otherwise)
- [x] Override via `--device` / `--compute-type` / `--model`

### Robustness

- [x] Post-Popen health check on both ffmpeg processes (detects invalid sink/source within 800 ms)
- [x] Useful error message with stderr from the failing ffmpeg
- [x] Guaranteed cleanup of transcriber if capture fails at startup

### Per-speaker stats (in `.md`)

- [x] Table with `segments | words | talk_time | talk_% | words/min` per speaker
- [x] Useful so Claude can answer "who dominated the meeting?"

---

## 1. Without this, Claude will see a wall of text

### 1.1 Speaker separation ("you" vs "the others")

- [x] Two parallel `ffmpeg` pipelines: one for `monitor`, one for `mic`
- [x] Independent silence-based chunker for each pipeline
- [x] Field `speaker: "you" | "others"` in each JSON segment
- [x] Final TXT/MD with turns interleaved by timestamp

### 1.2 Output schema designed for LLMs

- [x] Additional `session_*.md` output with clear structure for Claude
- [x] Header with metadata (duration, app, language, participants, parameters)
- [x] Body with turns `[hh:mm:ss - hh:mm:ss] (speaker) text`
- [x] Final "Quality flags" section (low-conf segments, chunks at the cap, etc.)

### 1.3 Enriched session metadata

- [x] `started_at`, `ended_at`, `duration_s`
- [x] `source_app` detected (Zoom/Meet/Teams/Slack) via `hyprctl`/`swaymsg`/`xdotool`
- [x] `meeting_title` (active window at startup)
- [x] `device_mic`, `device_monitor` (real pactl names)
- [x] Model version + Whisper parameters used
- [x] `proper_nouns` active in the session (audit / context for the LLM)
- [x] Statistics: `n_segments`, `n_low_confidence`, `bookmarks`
- [x] `silence_ratio` (implemented in §4.14 — tracking in `capture.py::_StreamCapture`)
- [x] `hallucinations_dropped` exported (implemented in §4.14 — with
      `hallucinations_by_pattern` breakdown in `Transcriber`)

---

## 2. To make it truly usable day to day

### 2.4 CLI args and non-interactive mode

- [x] `argparse` with flags: `--lang`, `--mode`, `--title`, `--no-confirm`
- [x] Additional flags: `--device`, `--compute-type`, `--model`
- [x] Keep interactive flow as default if no args provided
- [x] Useful help text (`--help`)

### 2.5 Live bookmarks

- [x] FIFO at `/tmp/jarvis.fifo` for labeled bookmarks
- [x] `SIGUSR1` signal for bookmarks without label
- [x] WM keyboard shortcut that writes to the FIFO (documented in the README
      "Bookmarks during the session" section for Hyprland / sway / i3)
- [x] Field `bookmarks: [{ts, label, offset_s}]` in JSON and MD

### 2.6 Robustness against device changes

- [ ] Watcher with `pactl subscribe` that detects default sink/source changes
- [ ] Automatic `ffmpeg` restart on mid-session change
- [ ] Reconnection if `ffmpeg` dies before Ctrl+C

### 2.7 External configuration

- [x] `~/.config/jarvis/config.toml` with XDG / APPDATA discovery
- [x] TOML loader with type-checked merge over defaults and readable warnings
- [x] Model, default language, beam, thresholds, gains, VAD, paths
- [x] `proper_nouns` and `hallucination_blacklist` in TOML
- [x] Configurable log path (`[paths]`)
- [x] `--init-config` to create a commented template, with `--force` for overwrite
- [x] `--config PATH` to use an alternative file
- [x] Explicit priority: defaults < TOML < CLI flags
- ~~`[claude]` block prepared for credentials/endpoints~~ **obsolete**:
  Goose handles Claude credentials for the conversational agent. The
  post-session pipeline uses the `[llm]` + `[llm.claude]` block defined
  in §5.17.

---

## 3. Architecture so Claude integrates cleanly tomorrow

### 3.8 Split into modules

- [x] `capture.py` — ffmpeg + VAD + chunking
- [x] `transcribe.py` — `WhisperModel` + worker + filters (hallucinations)
- [x] `storage.py` — WAV master, JSON, TXT, SRT, MD
- [x] `detect.py` — source app, window title, devices (cross-platform)
- [x] `cli.py` — interactive entry point + args
- [x] `configfile.py` — TOML loader with merge over defaults
- [x] `diarize.py` — interface + `NoopDiarizer` (pyannote scaffolding)
- [x] `display.py` — ANSI status line with off-TTY degradation
- [x] `bookmarks.py` — `SIGUSR1` + labeled FIFO
- ~~`pipelines/claude.py` — prepared for the next step~~ **obsolete**:
  replaced by `jarvis/pipelines/summarize.py` (§5.18), which invokes the
  `LLMClient` (§5.17) in single-shot mode. The interactive integration with
  Claude for the conversational agent lives in Goose, not here.
- [x] `config.py` — dataclasses for every parameter
- [x] Load config from `~/.config/jarvis/config.toml` (override of defaults)

### 3.9 Diarization with `pyannote-audio` (multiple external voices)

**Scaffolding ready** (without real pyannote). Split into two blocks with
different priority after the dependency analysis with §5.18:

**Block A — Basic Pyannote backend (Phase B.1, pre-AI pipeline)** — **✅ COMPLETED 2026-05-19 (code + validation on real meetings)**

High priority: blocks `summary.md` / `decisions.json` /
`action_items.json` from being emitted with real `owner` instead of null or
generic `SPEAKER_03`.

- [x] `speaker_id: str | None` field in `TranscribedSegment`
- [x] `speakers: list[SpeakerProfile]` list in JSON output
- [x] MD groups transcript by `speaker_id or speaker` (Carlos vs
      SPEAKER_00 vs others)
- [x] `Per speaker` table shows `speaker` and `role` separately
- [x] `Diarizer` interface + `NoopDiarizer` by default
- [x] CLI flag `--diarize {noop,pyannote}`
- [x] Hook in `cli.py` that calls the diarizer before `finalize()`
- [x] Create `jarvis/diarize_pyannote.py` with `PyannoteDiarizer`
      implementing the existing interface (lazy import of `pyannote.audio`
      so the dep is not mandatory)
- [x] Offline processing of the `*.others.wav` WAV at session close,
      before finalize
- [x] Assignment of `speaker_id: "SPEAKER_00", "SPEAKER_01", ...` by
      maximum temporal overlap; auto-detection of the number of speakers
      with an optional override via `--num-speakers N`
- [x] `[diarize.pyannote]` block in config (pipeline, hf_token_env,
      device, num/min/max_speakers) + template in `--init-config`
- [x] Semi-manual mapping: `<session>.speakers.toml` editable
      post-session; auto-creation of a template with per-SPEAKER_XX stats
      when diarization completes
- [x] Interactive TUI `--label-speakers <session_id>` with `rich` + `ffplay`:
      lists detected SPEAKER_XX, plays top-N fragments by duration
      (slice of the WAV without temp files), allows assigning names via `name <X>`.
      Saves to `.speakers.toml` on every change (durable against Ctrl+C) and
      offers automatic re-finalize on exit. Reduces labeling time ~10× vs
      editing by hand when the user cannot recognize voices from text alone
  - [x] **Interruptible playback**: `ffplay` launched via non-blocking `Popen`
        with stdin polling via `select.select` every 200 ms. Enter during
        playback ends the fragment and returns to the prompt
  - [x] **TTY robustness** (fix for `^M` in input): `termios` + `tty` to
        force cooked mode on entering the TUI and restore it on exit.
        Defends against sounddevice/portaudio/torch leaving the terminal in
        raw mode after imports. Additional `_sanitize()` as a safety net to
        strip control chars from input
  - [x] **Visual progress feedback**: checkmarks `✓` for assigned speakers /
        `·` for pending, conditional green styling of assigned rows,
        `7/8 named` counter in the title with dynamic coloring
        (gray/yellow/green), summary in the footer
  - [x] **Auto-detection of the correct WAV per speaker**: role `you` → mic.wav,
        role `others` (SPEAKER_XX) → others.wav. Explicit warning if the WAV
        needed is missing (session without mic or without system)
  - [x] **Safe TOML round-trip**: `read_speakers_toml` + `write_speakers_toml`
        with quote escaping, preservation of stats comments, does not overwrite
        already-edited names
- [x] **Per-session layout: one folder per meeting** (2026-05-19). Each
      session lives in `sessions_dir/<id>/`, grouping all its files
      (`.wav` / `.json` / `.md` / `.txt` / `.srt` / `.metrics.json` /
      `.speakers.toml` / `.bak`). Improves ergonomics (zipping/sharing/deleting
      a meeting = one operation) and keeps `ls sessions/` readable. Helper
      `resolve_session_dir()` supports the legacy flat layout so previous
      sessions are not broken; `--migrate-sessions` command (with `--dry-run`)
      moves them when the user wants to unify
- [x] `jarvis --re-finalize <session_id>` command that regenerates
      MD/TXT/SRT applying the edited mapping; the JSON keeps the raw
      IDs as source of truth
- [x] Documentation of HF setup + `speakers.toml` flow in the README,
      with expected performance sections
- [x] `--no-mic` / `--no-system` flags for isolated diarization tests
      (capture only the system output without the mic adding a "phantom
      speaker") — implemented in `DualCapture` with a mutual-exclusion
      guard
- [x] CPU-only mode with explicit threading (`--cpu`, `--cpu-threads N`,
      `cpu_threads` in `[whisper]` and `[diarize.pyannote]`): propagates the
      same core ceiling to CTranslate2 and torch so the pipeline can run
      on MacBooks and PCs without a GPU without rewriting anything
- [x] (Done by the user, 2026-05-19) Accept terms of
      `pyannote/speaker-diarization-3.1`, `pyannote/segmentation-3.0`,
      and `pyannote/speaker-diarization-community-1` on HF + export
      `HF_TOKEN`. `pyannote.audio` ships pre-installed via `setup.sh`
      since the venv unification (§4.17)
- [x] (Done by the user, 2026-05-19) Smoke test on 2 real meetings with
      `--label-speakers` mapping → the final MD has useful per-speaker
      attribution. Reference: `session_20260519_100318` (9 speakers
      detected over 57 min of audio, WhisperX re-pass at ~33× realtime
      on the RTX 4070). Block A — Pyannote backend is officially closed

**Block B — Automatic voice fingerprinting (Phase E, post-MVP)** — **✅ COMPLETED 2026-05-29 (code + self-tests)**

Removes the manual step of naming `SPEAKER_XX` every session: once a person
has been labeled a few times, their voice is recognized automatically in new
sessions. Implemented as a **post-diarization layer in `jarvis/voiceid.py`**,
independent of the diarization backend (pyannote on CUDA/CPU or WhisperX via
subprocess) and of the device — it embeds the `<id>.others.wav` that every
backend produces, on CPU by default to avoid VRAM contention (and because
MPS is flaky on Mac).

- [x] Extract speaker embeddings with `pyannote/embedding` for each
      cluster identified in the session (`VoiceEmbedder`, lazy + guarded;
      duration-weighted centroid over the longest crops per speaker)
- [x] `~/.config/jarvis/voices/` store with centroid embeddings per person
      (`voices.json` manifest + one `<slug>.npy` per person) and configurable
      cosine matching threshold (`[diarize.voiceid]`). Includes a
      model-consistency guard (`model` + `dim` in the manifest) so centroids
      from different embedding models are never mixed
- [x] Incremental learning: confirming `SPEAKER_00 → María` in
      `--label-speakers` folds that session's embedding into María's centroid
      (running mean of unit vectors) and sets `Person.voice_id`. The bulk
      `--learn-voices` command does the same across every already-labeled
      session ("learn from existing data")
- [x] Auto-mapping in subsequent sessions: cosine `>= 0.80` auto-writes the
      name into `<id>.speakers.toml` (annotated `auto (voiceid 0.83) -
      verify`); `>= 0.70` is surfaced as a prioritized suggestion in
      `--label-speakers` (via a `<id>.voiceid.json` sidecar). The JSON keeps
      raw `SPEAKER_XX` as the source of truth — nothing destructive.
      Auto-recognition activates by itself once the store is non-empty; knob
      `[diarize.voiceid].enabled` + per-run `--voiceid on|off`. Wired into the
      live close (both backends) and the offline `--reprocess-*` flows
- [x] CLI: `--learn-voices [--rebuild]`, `--list-voices [--json]`,
      `--forget-voice <name|slug>`; `find_candidates()` ranks the catalog by
      voice similarity in the labeler when an embedding is available

### 3.10 Embeddings + local vector store (historical Q&A) — **superseded by §5.19**

> ⚠️ This subsection became obsolete after the AI Layer design. The
> final decision is in **§5.19** (LEANN as vector store, embedding
> `intfloat/multilingual-e5-large`). Kept here for historical
> traceability.

- [ ] ~~Per-segment embeddings at session close (local bge-m3 or OpenAI)~~
      → see §5.19
- [ ] ~~Persistence in SQLite + sqlite-vec or ChromaDB~~
      → replaced by LEANN
- [ ] ~~Top-K retrieval as context for Claude~~
      → see cascade in §5.22

### 3.11 Automatic detection of meeting start/end — **N/A (web workflow)**

> ⚠️ Does not apply to the current workflow: meetings are accessed from the
> browser (no native Zoom/Meet/Teams window to detect). Jarvis start/stop
> stays manual. If browser tab title auto-detection is later considered,
> reopen this section.

- ~~Hyprland hook on opening a Zoom/Meet/Teams window~~ N/A
- ~~Close on closing the video-call client window~~ N/A
- [ ] Optional fallback: close on sustained absolute silence > 30 s
      (possible even with the web workflow; evaluate after §5.18 if the
      manual start/stop becomes annoying)

---

## 4. Polish

### 4.12 Live display

- [x] Status line with elapsed, q-size, n_segments (you/others), low-conf
- [x] Implemented with ANSI cursor (`\r\033[K`) — degrades to plain prints if not a TTY
- [x] Instantaneous RMS per stream (`lvl mic=X mon=Y`, 5 s rolling window)
- [x] Informative initial health check (3 s) + lazy warning at 60 s only if
      the mic accumulated activity and the monitor stays almost mute
      (reduces false positives when the call starts in silence)

### 4.13 Desktop notification on completion

- [x] `notify-send` with the path to the generated `.md` (Linux)
- [x] `terminal-notifier` and `osascript` fallback on macOS

### 4.14 Quality logs (`session_*.metrics.json`) — **✅ completed**

Consolidates `silence_ratio` and `hallucinations_dropped` from §1.3 + new
metrics in a single per-session artifact. **Real blocker for tuning
Whisper/VAD with data instead of intuition**, and a prerequisite to trust
that the summarizer (§5.18) receives clean transcripts.

- [x] Create `jarvis/storage.py::write_metrics()` that produces
      `session_*.metrics.json` on finalize, with schema:
      ```json
      {
        "whisper": {
          "avg_logprob_histogram": {...},
          "no_speech_prob_histogram": {...},
          "temperature_fallback_count": int,
          "temperature_fallback_by_step": {0.0: n, 0.2: n, 0.4: n, 0.6: n},
          "low_confidence_count": int
        },
        "vad": {
          "silence_ratio_mic": float,
          "silence_ratio_monitor": float,
          "chunks_at_max_cap": int,
          "avg_chunk_duration_ms": float
        },
        "audio": {
          "rms_mean_mic": float,
          "rms_mean_monitor": float,
          "rms_p50_mic": float,
          "rms_p95_mic": float
        },
        "hallucinations": {
          "total_dropped": int,
          "by_pattern": {"Subtitles by ...": n, "Thanks for watching": n, ...}
        }
      }
      ```
- [x] **§1.3 silence_ratio**: instrumented in `_StreamCapture` with
      `frames_total` / `frames_silent` per stream; exposed via
      `DualCapture.metrics()`
- [x] **§1.3 hallucinations_dropped**: exported via `Transcriber.metrics()`
      with `hallucinations_by_pattern` breakdown (Counter per blacklist
      entry; pseudo-pattern `<empty_after_normalize>` for text that becomes
      empty after normalization)
- [x] `temperature_fallback` tracking in `transcribe.py`: counts
      `temperature_fallback_count` and breakdown by step (`0.2`, `0.4`, `0.6`)
      using `seg.temperature` from faster-whisper
- [ ] Unit tests of the schema with `pydantic` or `jsonschema` (optional;
      the schema is validated with a smoke test covering edge cases)
- [x] Document interpretation in the README ("Quality metrics" section
      with a symptom → action table and `jq` examples)

### 4.14.1 WM shortcut to the bookmarks FIFO (§2.5 wrap-up) — **✅ completed**

Closes the last pending item of §2.5. The FIFO infrastructure is already
there; only the binding is missing.

- [x] Hyprland bindings documented in the README (adapted to Omarchy):
      - `SUPER+B` → `pkill -USR1` (without label, free in Omarchy)
      - `SUPER+ALT+B` → `walker -d -I` → writes to the FIFO (with label).
        **Note**: in Omarchy `SUPER+SHIFT+B` is taken by
        `omarchy-launch-browser`, hence we use `SUPER+ALT+B`
      - Table with equivalents for `wofi`/`rofi`/`fuzzel`/`dmenu` if the
        user does not use walker
- [x] Equivalent snippet for sway (`bindsym`); note about i3
- [x] Validation command documented: `hyprctl reload && hyprctl configerrors`
- [ ] (Pending from the user) Copy the bindings into their
      `~/.config/hypr/bindings.conf` (NOT `hyprland.conf` on Omarchy)
      and validate with `hyprctl reload && hyprctl configerrors`

### 4.15 Optional PII / redaction before sending to Claude — **superseded by §5.23**

> ⚠️ Moved to §5.23 with a concrete stack (`presidio-analyzer`, whitelist
> from `proper_nouns`, toggle per Goose profile). Kept here for historical
> traceability.

- [ ] ~~Configurable layer with `presidio-analyzer` or regex~~ → see §5.23
- [ ] ~~Toggle via config~~ → see §5.23 (`redact_before_remote` toggle per profile)

### 4.16 Encrypted backup — **superseded by §5.23**

> ⚠️ Consolidated into §5.23 along with the rest of the privacy/security
> measures.

- [ ] ~~`age` or `gocryptfs` over `~/Jarvis_Logs/`~~ → see §5.23

### 4.17 Reproducibility, diagnostics, and tooling — **✅ completed 2026-05-17 / 19**

Subsection created retroactively to document the infrastructure that was
built along the way and was not in the original roadmap. **Silent enabler
for Phases B/C/D**: without this, sharing the project across machines or
debugging a CUDA OOM took hours of yak-shaving.

**Reproducible dependency management (`uv` + lockfiles)**

- [x] Project migrated to `uv` with a dedicated Python 3.13 in `.venv/`
      (resolves the PEP 668 incompatibility of Arch + Python 3.14)
- [x] Pipeline `requirements/*.in` (high-level) + `*.lock` (deterministic
      resolved) compiled with `uv pip compile`
- [x] **Venv unification** (2026-05-17 afternoon): pinned
      `torch>=2.7,<2.9` (native CU12) and merged WhisperX into the main
      venv. Result: −7 GB of disk, a single lockfile, setup in
      ~3 min on a clean machine
- [x] `requirements/README.md` with `compile → sync` workflow and when
      to recompile
- [x] Lockfiles versioned in git to guarantee bit-perfect reproduction

**Cross-platform bootstrap**

- [x] `scripts/setup.sh` idempotent: detects OS/arch, installs `uv` if
      missing, creates venv, syncs lock, validates ffmpeg/portaudio.
      Supports `--recreate` for nuke + rebuild
- [x] Shell wrapper `./jarvis-cli` that ALWAYS invokes
      `.venv/bin/python -m jarvis` — eliminates the bug class where
      the user runs `python -m jarvis` against the system Python
      and WhisperX is not found (problem reported by the user on
      2026-05-19)

**Diagnostics (`tools/doctor.py`)**

- [x] Verifies Python, ffmpeg, ffplay, pactl, sounddevice
- [x] Detects CUDA GPU + version + available libs
- [x] Checks presence of `whisperx`, `pyannote.audio`, `faster_whisper`
      in the active venv
- [x] Prints an actionable summary: what is OK, what is missing, suggested
      commands to fix it

**Robust CUDA handling (CU12 vs CU13)**

- [x] `setup_cuda_libs()` with dual detection: searches
      `nvidia/cublas/lib`, `nvidia/cu12/lib`, `nvidia/cu13/lib` and
      adds them all to `LD_LIBRARY_PATH` before importing
      faster-whisper / WhisperX
- [x] Clean coexistence: `torch 2.8` (CU12) + explicit `nvidia-cublas-cu12`
      + WhisperX using CU12 with no conflicts
- [x] Device banner at startup (`_print_device_banner`) that shows the
      detected GPU / fallback to CPU + reason, eliminating the silent
      doubt "is it really using the GPU?"

**Analysis tooling**

- [x] `tools/compare_models.py` — comparison of Whisper `large-v3` vs
      `medium` vs `small` on the same WAV (CPU or CUDA): measures load
      time, transcribe time, realtime factor, Jaccard vocabulary
      against baseline, dump of the first N lines for manual
      inspection. **Justified with data** the snappy-mode auto-tune of
      WhisperX (Jaccard 0.953 medium vs large-v3 on a technical podcast)
- [x] `tools/spike_whisperx.py` — standalone runner to process a WAV
      with WhisperX and emit `.whisperx.md`. Auto-detects GPU,
      supports `--cpu-threads`, does pre-import threading env setup
- [x] `tools/run_whisperx.py` — official subprocess invoked by
      `WhisperXDiarizer` with a stable JSON contract, retry-on-OOM
      (batch halving), CPU threading optimization, error parsing
      with actionable hints

---

## 5. AI Layer (post-transcription)

Stack built **on top of** the existing capture/transcription pipeline
(§0-§4). The local recording phase produces the per-session `.md/.json`;
this layer turns them into a conversational assistant with access to
historical context, Jira, Bitbucket, Confluence, and calendar.

**Reference stack for the MVP (Claude-only)**:

| Component | Choice | Notes |
|---|---|---|
| LLM | **Claude Sonnet 4.5** via ACP (subscription) | automatic fallback to Anthropic API key |
| Reranker | `BAAI/bge-reranker-v2-m3` | ~1.2 GB, on-demand, cross-encoder on CPU/GPU (no LLM) |
| Embeddings (RAG) | `intfloat/multilingual-e5-large` | ~1.4 GB, on-demand during index, CPU/GPU |
| RAG | **LEANN** (graph-based, MCP-native) | 97% less storage than FAISS |
| Agent | **Goose** (Rust, MCP-native) | CLI + desktop |
| PII (optional) | **presidio-analyzer** | local, no LLM, opt-in per profile |

> **Architecture decision (2026-05-17)**: start with **Claude as the only
> LLM** of the MVP. Reasons:
> 1. The ACP subscription is already paid → marginal cost per token is zero.
> 2. Operational simplicity: a single client, no multi-model orchestration.
> 3. 200K context → the entire meeting fits into one call, with no
>    map-reduce or chunker.
>
> The **local-model layer (Ollama: Gemma 3 12B QAT, Qwen 2.5
> 7B/3B)** is fully designed and kept as an **optional post-MVP improvement**
> in §7. It gets activated when any of these signals appears:
> recurring ACP rate limits, need for offline / air-gapped processing,
> runaway cost if the subscription is dropped, or unacceptable latency in
> sub-tasks (router/conceptual reranker). In the meantime, we keep that
> part outside the critical path so we do not inflate complexity.

**General MVP pattern**: `local LEANN → local reranker → Claude`. No
routing, no model cascade, no chunker. Token savings come from Anthropic
prompt caching and the local reranker (sending 5 chunks instead of 50),
not from pre-processing with local LLMs.

### 5.17 Provider-agnostic LLM client (`jarvis/llm/`) — **✅ COMPLETED 2026-05-19**

Provider-agnostic abstraction to invoke any LLM. The `LLMClient` ABC has
ZERO knowledge of who serves the model; concrete backends are looked up
in a small registry in `jarvis/llm/__init__.py`.

> **Design history**:
>
> 1. *Original plan (2026-05-17)*: ACP (Agent Client Protocol) client +
>    Anthropic API fallback. **Discarded** — ACP was never implemented
>    by Anthropic ([issue #6686, closed as "not planned"](https://github.com/anthropics/claude-code/issues/6686)).
> 2. *Iteration 2 (early 2026-05-19)*: bind to `claude-agent-sdk` which
>    wraps the official `claude` CLI binary, with auth via
>    `CLAUDE_CODE_OAUTH_TOKEN` (subscription) or `ANTHROPIC_API_KEY`.
>    Shipped briefly. **Discarded** — too coupled to one vendor.
> 3. *Final (2026-05-19)*: provider-agnostic via the **OpenAI Chat
>    Completions HTTP protocol**, the de-facto lingua franca. A single
>    `OpenAICompatibleClient` covers OpenAI direct, OpenRouter, Ollama,
>    vLLM, LM Studio, and any other compatible server. Registry pattern
>    in `__init__.py` makes adding a non-OpenAI-compatible backend
>    (e.g. Bedrock's native API, or `claude-agent-sdk` for the
>    subscription path) a one-function change.
>
> **Trade-off accepted**: Anthropic does not expose Claude Pro/Max
> subscription billing through any REST API. With the current setup,
> using Claude means an API key (pay per token) via OpenRouter or
> Anthropic. A future `claude_subscription` backend can be registered
> if needed — see §7.

- [x] `LLMClient` ABC with uniform interface
      `complete(prompt, *, system=None, max_tokens=8192) → Response`.
      Lives in `jarvis/llm/client.py`. Synchronous, stateless, single-shot.
      Multi-turn / streaming / tools are deliberately out of scope for
      the MVP (can be added without breaking callers when needed)
- [x] **Concrete backend**: `OpenAICompatibleClient` in
      `jarvis/llm/openai_compat.py`. Uses the official `openai>=1.50`
      SDK with a configurable `base_url`. Same client serves OpenAI,
      OpenRouter, Ollama, vLLM, LM Studio, etc. For local URLs
      (`localhost` / `127.0.0.1`) a missing API key falls back to the
      stub `"local"` because those servers don't validate it
- [x] **Typed error hierarchy**: `LLMAuthError`, `LLMConfigError`,
      `LLMTransportError`, `LLMRateLimitError`, `LLMError`. Maps
      `openai.AuthenticationError`/`RateLimitError`/`APIConnectionError`/
      `APITimeoutError`/`NotFoundError`/`BadRequestError` to the right
      Jarvis-level exception, so callers can write provider-agnostic
      retry logic
- [x] `[llm]` and `[llm.openai_compat]` blocks in
      `~/.config/jarvis/config.toml`. Schema in `jarvis/configfile.py`
      (`_LLM_KEYS`, `_OPENAI_COMPAT_KEYS`, plus a `dict[str,str]` caster
      for `extra_headers`). Exhaustive comments + recipes for every
      common provider in `config.example.toml`. The `--init-config`
      template includes a compact version with the same recipes
- [x] **Registry pattern**: `_REGISTRY = {"openai_compat": _build_openai_compat}`
      in `jarvis/llm/__init__.py`. Adding a new provider is one factory
      function + one entry. Callers stay agnostic — they only see
      `make_client(cfg)`
- [x] **Token / cost tracking**: every successful call appends a JSON
      line to `~/Jarvis_Logs/llm_calls.jsonl` (configurable). Schema:
      `{ts, model, input_tokens, output_tokens, cache_read_tokens,
      cache_creation_tokens, cost_usd, latency_ms, session_id,
      stop_reason, prompt_chars, response_chars}`. Best-effort: audit
      failures never block the LLM call. **Only sizes are logged, not
      prompt/response content** (full sanitization framework lives in
      §5.23). Cost is reported by OpenRouter; OpenAI direct returns
      `None` (compute it externally with their pricing table)
- [x] **Mock client**: `MockLLMClient` in `jarvis/llm/mock.py`. Takes a
      scripted list of `str | Response`, records every call in
      `self.calls`. For manual iteration on §5.18 prompts without
      hitting any provider
- [x] **End-to-end smoke test**: `./jarvis-cli --llm-smoke [PROMPT]`
      sends a short prompt, prints response + token/cost/latency stats
      including provider/model/URL banner, and exits. Acceptance test of
      the full stack (auth → SDK → HTTP → provider → audit)
- [x] **Default provider**: OpenRouter (`anthropic/claude-sonnet-4.5`).
      Reason: 1 API key → 100+ models, ideal for §5.18 prompt
      experimentation across different vendors without juggling accounts
- [x] **Presets** (`jarvis/llm/presets.py`): 16 built-in named bundles
      covering OpenRouter (Claude / GPT / Gemini / Llama / DeepSeek /
      Haiku / GPT-mini / Gemini-Flash), OpenAI direct (GPT-4o + mini),
      Google AI Studio direct (Gemini Pro + Flash), Ollama (Llama + Qwen),
      LM Studio, and vLLM. Activate with `--llm-preset <name>`; list with
      `--list-llm-presets`. Users can define their own under
      `[llm.presets.<name>]` in TOML, which shadow built-ins of the same
      name. Resolved by `jarvis.llm.resolve_preset()`
- [ ] Hook in `cli.py` that unloads Whisper (`del model;
      torch.cuda.empty_cache()`) on session close, before the post-session
      pipeline. **Deferred to §5.18**: the hook only makes sense when a
      post-session pipeline actually invokes the LLM; today there is no
      caller. We already unload Whisper before the WhisperX subprocess
      via `Transcriber.unload()`

### 5.18 Post-session pipeline (`jarvis/pipelines/summarize.py`) — **✅ COMPLETED 2026-05-19**

Single-shot pipeline: `transcript.md` + metadata → `summary.md` +
`decisions.json` + `action_items.json` + metrics. With modern model
context windows (Sonnet 4.5 / Gemini 2.5 Pro = 1M+, GPT-4o = 128K,
Llama 3.1 = 128K) a typical 4-6 h meeting (≈60-90K tokens) fits in one
call. The map-reduce variant for very long transcripts stays in §7.2.

> **Dependency**: requires §3.9 Block A (real `PyannoteDiarizer`)
> completed, so the `transcript.md` handed to the LLM already has
> `speaker_id` attribution per segment. Without it, the `owner` /
> `assignee` fields in `decisions.json` / `action_items.json` come out
> null or with generic identifiers (`SPEAKER_XX`).

> **Design history**:
>
> 1. *Original (2026-05-17)*: bind to Anthropic prompt caching (cacheable
>    system prompt + few-shot, dynamic transcript). **Discarded** — after
>    the §5.17 refactor to a provider-agnostic client (OpenAI Chat
>    Completions HTTP shape), explicit cache markers don't apply
>    portably. OpenAI caches automatically, Gemini uses a different
>    mechanism, OpenRouter passes through. The MVP relies on whatever
>    each provider does automatically; explicit caching can be added
>    later as an optional optimization (§7.4).
> 2. *Original (2026-05-17)*: detached background subprocess on
>    `cli.finalize()`. **Discarded** — POSIX/macOS detach handling adds
>    surface area for bugs in exchange for saving 5-30 s of shutdown
>    time. The MVP runs the pipeline INLINE at session close (default
>    ON; opt out with `--no-summarize` or `[summarize] auto = false`).
> 3. *Original (2026-05-17)*: hardcoded Spanish output. **Discarded** —
>    the repo is now in English. The MVP defaults to `language = "auto"`
>    which reads `metadata.language` from the session JSON and asks the
>    model to respond in the same language as the transcript.

- [x] `jarvis/pipelines/summarize.py::summarize_session(cfg, session_id)`:
      single prompt that takes the full `.md` + metadata (auto-detects
      language from `metadata.language`) and writes back to the session
      folder:
      - `<session>.summary.md` (200-400 words, flowing narrative in the
        transcript's language)
      - `<session>.decisions.json`:
        `[{id, text, owner, context, source_ts}]`
      - `<session>.action_items.json`:
        `[{id, task, assignee, due, source_ts, source_speaker}]`
      - `<session>.summary.metrics.json`:
        `{provider, model, input_tokens, output_tokens,
        cache_read_tokens, cache_creation_tokens, cost_usd, latency_ms,
        retries, schema_errors, transcript_chars, transcript_sha256,
        timestamp}`
      - `<session>.summary.hash`: sha256 of the transcript for idempotency
- [x] Single prompt with strict output format: narrative + literal
      `---JSON---` separator + JSON payload. The system prompt
      interpolates `{language}` and `{separator}` so providers cannot
      drift. Custom system prompt overridable via `[summarize] system_prompt`
- [x] **Size guardrail**: if the transcript estimated tokens
      (`len(transcript) / 4`) exceed `max_input_tokens` (default
      inherited from `[llm].max_input_tokens` = 180K), abort with a
      clear error pointing to §7.2 (map-reduce, not in the MVP).
      No silent fallback
- [x] Schema validation with `pydantic` (`_Decision`, `_ActionItem`,
      `_Payload`). On parse / validation failure, retry up to
      `max_retries` times (default 2), each retry adding the previous
      error to the prompt asking for a corrected JSON. Total of
      `max_retries + 1` attempts before raising `SummarySchemaError`
- [x] Auto-trigger hook in `cli.py::main()` at the end of a normal
      session, INLINE (no detached subprocess). **Default OFF**
      (2026-05-19 decision): the recommended flow is
      `record → label speakers → re-finalize → summarize`, so the LLM
      sees real names (`Alice`/`Bob`) instead of `SPEAKER_XX`. Opt in
      globally with `[summarize] auto = true`, or per-run with
      `--auto-summarize`. Opt out per-run with `--no-summarize`. When
      auto runs, it catches every LLM/pipeline exception gracefully and
      prints an actionable message with the rerun command. When auto
      does NOT run, the CLI prints the recommended 3-step manual
      sequence right after the session files are written
- [x] **Idempotency**: stores sha256 of the transcript in
      `<session>.summary.hash`. Subsequent calls skip when the hash
      matches. `--re-summarize <id>` bypasses the check
- [x] Standalone CLI:
      - `./jarvis-cli --summarize <session_id>` — honors idempotency
      - `./jarvis-cli --re-summarize <session_id>` — forces a re-run
      - Both also accept `--llm-preset <name>` to override the model
- [x] **Atomic writes**: each output is written via a sibling `.tmp`
      file + rename, so a crash mid-write never leaves a half-flushed
      file behind

### 5.19 RAG indexing with LEANN — **✅ COMPLETED 2026-05-19**

Cross-session semantic search over the full history (raw + summaries +
decisions + action_items). Lives in `jarvis/rag/` and is invoked from
the CLI via `--ask`, `--search` and `--reindex`.

**Design history (decisions taken with the user on 2026-05-19):**

- **No daemon by default.** The user's hard requirement was "nothing
  running in the background after the command exits". Implementation:
  HNSW with `is_recompute=False` (stored embeddings) + `use_daemon=False`
  on the searcher. Trade-off: ~200 MB more disk per 1000 sessions, but
  every `--ask` / `--search` opens, runs, closes cleanly.
- **Append-only incremental.** HNSW with `is_compact=False` supports
  `LeannBuilder.update_index()`. A new session adds ~10 chunks in
  ~2-5 s instead of rebuilding from scratch. Wired as an inline hook at
  the end of `summarize_session()` (best-effort: failures warn but
  never break the summarize itself).
- **MCP server deferred to §5.21.** LEANN ships `leann_mcp` built-in
  so we could expose the index to Cursor / Claude Desktop today. The
  user chose to wait until Goose lands to avoid having a background
  MCP process when nothing is querying. The Python API in
  `jarvis/rag/search.py` is reusable from a future MCP wrapper with
  zero changes.

**Implemented:**

- [x] `leann>=0.3,<0.4` added to `requirements/base.in` (pulled
      `leann-core`, `leann-backend-hnsw`, `sentence-transformers`,
      `llama-index-*` as transitive deps; the `.venv` grew ~1 GB)
- [x] `RagConfig` in `jarvis/config.py` with sensible defaults
      (`intfloat/multilingual-e5-large`, top_k=8,
      `context_format="metadata"`) and `[rag]` section parser in
      `jarvis/configfile.py`
- [x] `jarvis/rag/chunker.py`: structure-aware chunker that walks the
      session directory and produces typed chunks per source:
      - `summary:{id}` — the narrative summary, 1 chunk
      - `decision:{id}:{idx}` — 1 chunk per decision, rendered as prose
      - `action:{id}:{idx}` — 1 chunk per action item, with `assignee`
        in metadata for future filtering
      - `turn:{id}:{idx}` — transcript turns grouped by speaker, capped
        at `max_chunk_chars` with a small overlap to preserve seam context
- [x] `jarvis/rag/index.py`: `add_session()` (bootstrap on first call,
      append-only otherwise), `rebuild_index()` for `--reindex --rebuild`,
      `index_stats()` for introspection, and `index_paths()` for path
      resolution. Pre-filters duplicate IDs against
      `<name>.leann.passages.jsonl` so re-summarizing a session does NOT
      raise — it logs as "skipped"
- [x] `jarvis/rag/search.py`: wraps `LeannSearcher` and exposes
      typed `RetrievedChunk` results + `format_chunks_for_prompt()`
      with provenance headers (so the LLM can cite back as
      `[#2 | session_20260519_xxx | 2026-05-19]`)
- [x] `jarvis/pipelines/ask.py`: full RAG pipeline that composes
      retrieval + `make_client()` + `complete()`. Uses our existing
      provider-agnostic `LLMClient` (NOT `LeannChat`) so audit log,
      presets, and error handling are unified across all Jarvis
      callers. Honors `--llm-preset` per call
- [x] CLI handlers in `jarvis/cli.py`:
      - `--ask "<question>"` — one-shot RAG Q&A, prints answer +
        deduplicated source session IDs + per-call metrics
      - `--search "<query>"` — retrieval only, no LLM, useful to
        validate before paying for an answer
      - `--k N` — override `top_k` per call
      - `--reindex` — incremental scan: every session under
        `paths.sessions_dir`, skipping chunks already present
      - `--reindex --rebuild` — wipe the index and re-embed from scratch
        (required after changing the embedding model since dims change)
- [x] Hook in `pipelines/summarize.py` at the tail of
      `summarize_session()`: adds the session to the index inline
      (~2-5 s). Wrapped in defensive try/except so any RAG failure
      degrades to a warning rather than blocking the summary
- [x] Friendly empty-state handling: `--ask` against an empty index
      returns a helpful message ("run `--reindex --rebuild`") rather
      than crashing or hallucinating
- [x] Smoke test (synthetic 2-session corpus, e5-base for speed) on
      2026-05-19: bootstrap → search (single language) → incremental
      append → cross-language search (Spanish query retrieves Spanish
      turn at 0.87 score, English chunk at 0.77) → process cleanup
      verified with `ps aux`

**Consciously deferred:**

- [ ] **`leann_mcp` server wrapper** — postponed to §5.21 (Goose)
- [ ] Hybrid search (`gemma` parameter for BM25 + vector blend) — LEANN
      supports it natively; we use pure vector by default. Re-evaluate
      after dogfooding when the index has 50+ sessions
- [ ] `intfloat/multilingual-e5-large` vs `BAAI/bge-m3` head-to-head
      benchmark — both are exposed via config, switch is one line
- [ ] Reranker (`bge-reranker-v2-m3`) — see §5.22, after dogfooding
      shows retrieval ceiling is hit

### 5.20 MCP servers (agent extensions)

Each one exposes capabilities as tools to the agent. Goose registers them
via config and invokes them as needed.

- [ ] **`leann_mcp`** (included in LEANN): enable for semantic search
      over the `meetings` index
- [ ] **`jarvis-control` MCP (new, in-house)** at `jarvis/mcp/control.py`,
      written with the Python `mcp` SDK, exposes:
      - `start_recording(title, lang, names)`
      - `stop_recording()`
      - `list_sessions(filter, limit, since, until)`
      - `get_session(session_id) → {md, summary, decisions, action_items}`
      - `add_bookmark(label)` (writes to the existing FIFO)
      - `get_session_status()` → status of the current process
- [ ] **Atlassian Remote MCP** (official, OAuth) — covers Jira + Confluence
- [ ] **Bitbucket MCP** — official Atlassian or community depending on the
      instance (Cloud vs Server/Data Center)
- [ ] **Calendar MCP** — Google Calendar (`mcp-google-calendar`) or CalDAV
      depending on the actual calendar provider
- [ ] **filesystem MCP** pointing at `~/Jarvis_Logs/sessions/` and `~/Notes/`
      (read-only) — fallback / direct access when RAG falls short
- [ ] Optional: middleware/MCP for **PII redaction** pre-prompt (§5.23)
- [ ] Document in `mcp/README.md` what each server does and what scopes it asks for

### 5.21 Goose agent

Runtime that orchestrates MCP + invokes Claude.

- [ ] Install Goose CLI (`download_cli.sh`); desktop optional
- [ ] Configure provider via **ACP** (existing Claude subscription) as
      default — no extra cost per token
- [ ] Configure provider **Anthropic API key** as fallback (for when
      hitting subscription rate limits)
- [ ] Agent profiles in `~/.config/goose/profiles/`:
      - `meetings`: leann + jarvis-control + filesystem
      - `tickets`: leann + atlassian + bitbucket
      - `daily`: all MCPs (general use)
      - `code-review`: bitbucket + filesystem (no leann/meetings)
- [ ] Per-profile system prompt:
      - reply in Rioplatense Spanish
      - cite sources (`[session_2026-05-12_sprint-retro]`, `[JIRA-PROJ-123]`)
      - do not invent; if context is missing, say so explicitly
- [ ] E2E smoke test: cross-meeting + cross-ticket question
      ("what did we decide about the rollout and which Jira tickets did it touch?")
- [ ] CLI wrapper `jarvis ask "..."` that invokes Goose with the `daily` profile
- [ ] CLI `jarvis chat` (multi-turn REPL with persistent context)

### 5.22 RAG pipeline optimizations (Claude-only)

Reduce Claude subscription consumption and latency **without introducing
local LLMs**. The version with a local router/compressor (Qwen 3B /
Gemma 3 12B) is left as an optional improvement in §7.3.

- [ ] **Local reranker** (`bge-reranker-v2-m3` via sentence-transformers):
      post-LEANN, reorders top-50 to top-5 by real relevance (not just
      semantic similarity). Cross-encoder on CPU/GPU, ~200 ms for 50
      pairs. **This is where you save the most over any LLM trick**: you
      go from sending 50 chunks to sending 5
- [ ] **Anthropic prompt caching**: structure system prompt +
      few-shot + glossary + people list in the cacheable section
      (TTL 5 min, 1 h with extended caching). Reduces ~80% of the cost of
      repeated tokens across back-to-back queries
- [ ] **Frequent-response cache**: hash of
      `(canonicalized_prompt + retrieved_context)` → response cached for
      24 h in `~/.cache/jarvis/agent_cache.sqlite`. Hits cost 0 tokens
- [ ] Tracked metrics: `tokens_remote_per_query`,
      `tokens_cached_per_query`, `cache_hit_ratio`, `rerank_skipped`
      (when RAG returned < 5 chunks), `latency_p50/p95`,
      `cost_estimate_per_query`
- [ ] Simple dashboard (TUI with `rich` or `textual`) that shows the
      real savings: tokens sent vs avoided by caching/rerank,
      equivalent cost vs cached cost

### 5.23 PII / consent / security

- [ ] **Recording notice**: toggle in `config.toml` to announce it at the
      start of the session (text/audio configurable). Consider local legal
      requirements (explicit consent depending on jurisdiction)
- [ ] **Optional PII redaction before remote prompt**: `presidio-analyzer`
      to detect and redact emails, phones, national IDs, IBANs, CBUs,
      names not on the whitelist (whitelist = configured `proper_nouns`)
- [ ] `redact_before_remote = true|false` toggle per Goose profile
- [ ] Audit log of queries sent to Claude (which chunks, which tools,
      which final prompt) → `~/Jarvis_Logs/agent_audit/YYYY-MM-DD.jsonl`
- [ ] Encrypted backup of `~/Jarvis_Logs/` with `age` or `gocryptfs`
      (consolidates the existing §4.16)
- [ ] Retention policy: rotate logs > 90 days to a separate encrypted
      backup or purge depending on preference

### 5.24 Observability and rate limits

- [ ] Per-agent-session metrics: latency per layer (retrieval →
      rerank → Claude), tokens sent, tools called, cache hit ratio
      (Anthropic prompt cache + response cache)
- [ ] Claude ACP rate-limit detection (HTTP 429 / specific message)
      → automatic fallback to the Anthropic API key with a visible
      notice to the user
- [ ] **Graceful degradation** (no local LLM in the MVP): if Claude does
      not respond via ACP **nor** via API, return the reranked raw chunks
      to the user ("retrieval-only response") with a clear disclaimer
      that no synthesis was performed. Do not invent summaries
- [ ] Daily / weekly consumption dashboard: tokens sent, tokens cached,
      equivalent Anthropic API cost (even when using ACP, so you know how
      much your usage "is worth"), ACP→API fallback rate, retrieval-only
      degradation rate
- [ ] Optional alert (notify-send) when the equivalent monthly cost
      exceeds a configurable threshold: early signal that it is worth
      activating §7.2 (local pipeline) or §7.3 (local cascade)

### 5.25 UX / interface

- [ ] CLI `jarvis ask "..."` (one-shot, `daily` profile)
- [ ] CLI `jarvis chat` (interactive REPL, multi-turn persistent context
      via Goose sessions)
- [ ] Invocable report templates: `jarvis report daily`,
      `jarvis report retro <session_id>`, `jarvis report oncall`,
      `jarvis report weekly`
- [ ] (Optional) Goose Desktop hook as the primary GUI
- [ ] (Optional advanced, out of v1) Bidirectional voice layer:
      Piper TTS + wake word (`openWakeWord`) + streaming STT —
      a separate project with its own conversational loop, not to be
      confused with the meeting recording in §0-§4

---

## 6. Update notes on previous sections

### 6.26 §3.10 obsolete

§3.10 ("Embeddings + local vector store") is **superseded by §5.19**.
The stack decision is LEANN (not SQLite+sqlite-vec nor ChromaDB) because:
- 97% less storage on personal data (relevant for scaling to years of
  meetings)
- Integrated MCP server (`leann_mcp`) — free glue with Goose
- `leann watch` with incremental detection via Merkle tree
- No additional service to maintain (vs ChromaDB server)

### 6.27 §5 (legacy stub) replaced

The original §5 ("Claude integration — next phase") was a 5-item stub.
Replaced by §5.17-§5.25 with a concrete stack and per-component
subdivision.

### 6.28 Local LLM layer moved to §7 (optional improvements) — 2026-05-17

**Decision**: the full design of the local layer with Ollama (Gemma 3 12B
QAT, Qwen 2.5 7B/3B, map-reduce, cascade with router/compressor) is kept
**out of the MVP** but **fully preserved** in §7. The MVP starts with
Claude-only (§5.17-§5.18 rewritten) to minimize time to first real value
and operational complexity.

Triggers to promote §7 to the critical path:
- ACP rate limits become recurrent (>1/week).
- Need for offline or air-gapped processing.
- Usage volume overflows the subscription and forces an API key with a
  monthly bill > acceptable threshold.
- Unacceptable latency in sub-tasks (router, conceptual reranker,
  chunk compressor).

Until one of these is met, §7 stays as a design reference ready to
execute, with no active tasks.

---

## 7. Optional improvements (post-MVP)

Each subsection here represents an improvement axis **fully designed but
deliberately deferred**. They do not block the MVP. They get activated
when a concrete trigger justifies it (see §6.28).

### 7.1 Local model stack with Ollama

Hardware budget: 4070 12GB with Whisper offloaded post-session
(~11.5 GB free).

- [ ] Install Ollama and a systemd unit with efficiency flags:
      `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`
      (~40% less KV cache), `OLLAMA_KEEP_ALIVE=30m`
- [ ] `ollama pull gemma3:12b-it-qat` — main summarizer
- [ ] `ollama pull qwen2.5:7b-instruct-q5_K_M` — JSON extractor
- [ ] `ollama pull qwen2.5:3b-instruct-q4_K_M` — router
      (alternative: `gemma4:e4b`)
- [ ] **Comparative smoke test** (Gemma 3 12B vs Qwen 14B Q4 vs
      Mistral Nemo) over 2-3 real meetings — pick the winning
      summarizer with data
- [ ] `[ollama]` block in `~/.config/jarvis/config.toml` with
      `base_url`, models per slot, `keep_alive`, `ctx_size`
- [ ] Extend `LLMClient` (§5.17) with `provider = "ollama"` so
      `pipelines/summarize.py` and the agent can route to local without
      structural changes

### 7.2 Post-session map-reduce pipeline with local models

Replaces the single-shot to Claude of §5.18 when the pipeline runs with
`provider=ollama`. Needed because 7-14B models degrade quality > 10k
tokens in a single call.

- [ ] `chunker.py`: split the `.md` into blocks of ~3000 tokens with
      ~200 overlap; respect turn boundaries (do not cut mid-sentence)
- [ ] `map.py`: for each chunk, prompt the summarizer to return
      `{topics, key_points, relevant_quotes}` as JSON
- [ ] `reduce.py`: aggregate all maps + referenced key transcript →
      final prompt that produces `session_*.summary.md` (200-400 words,
      flowing narrative in Spanish)
- [ ] `extract.py`: pass with Qwen 7B (Ollama `format=json`) that
      produces `decisions.json` and `action_items.json` with the same
      schemas as §5.18
- [ ] Extended metrics in `session_*.summary.metrics.json`: total time,
      tokens per chunk, JSON retries, model used per stage

### 7.3 Model cascade (aggressive remote-token savings)

Reduce Claude subscription consumption and latency with local
preprocessing. Goal: 30-40% of queries resolved 100% locally; the rest
with ~5-10× fewer tokens than naive RAG.

- [ ] **Local router** (Qwen 3B / Gemma 4 E4B): classifies intent
      `{meeting_query, code_query, agenda_query, trivial, chat_general}`.
      If `trivial` or short `chat_general`, respond locally; otherwise
      escalate to Claude
- [ ] **Query rewriter** (same model or Qwen 7B): expands the question
      into 2-3 sub-queries optimized for LEANN before retrieval
- [ ] **Chunk compressor** (Gemma 3 12B): takes the top-5 reranked and
      distills them into a 500-800 token block with the facts relevant
      to the query before sending to Claude
- [ ] Extended metrics: `local_only_ratio`, `compression_ratio`,
      `tokens_saved_per_query`
- [ ] Toggle in config: `[pipeline] cascade = "off" | "rerank_only"
      | "full"` to activate gradually

### 7.5 WhisperX backend for word-level diarization — **✅ implemented 2026-05-17**

Optional re-pass at close with [WhisperX](https://github.com/m-bain/whisperX)
(faster-whisper + wav2vec2 alignment + integrated diarization). Improves
speaker attribution on overlap / fast turn-taking by assigning speaker at
the WORD level instead of the whole segment.

**History note — unified venv (2026-05-17 afternoon)**: initially WhisperX
lived in a separate `.venv-whisperx/` because it pinned `torch~=2.8` and
required `requires_python<3.14`, incompatible with torch ≥2.10 of the main
venv. Once we diagnosed CUDA duplication issues (CU12 vs CU13), we
re-pinned Jarvis to `torch>=2.7,<2.9` (which does ship native CU12 and is
compatible with CTranslate2). That made it possible to MERGE WhisperX
into the same venv. Result: ~7 GB of disk saved, a single lockfile,
simpler setup. The subprocess is kept to isolate VRAM (Jarvis frees the
live model before the re-pass) but no longer requires a separate venv.

Comparative spike activation (2026-05-17, podcast audio with 3 speakers,
clean turn-taking without real overlap):

| Pipeline | Speakers | Turns | Attribution match | Wall-time |
|---|---|---|---|---|
| pyannote (default) | 3 | 76 | baseline | live (0 s extra) |
| WhisperX (re-pass) | 3 | 73 | 100% on transitions | +192.7 s (1.68× realtime CPU) |

WhisperX won on segment grouping (less fragmentation) and fewer spurious
Whisper repetitions. The improvement on overlap could not be validated
with that audio; a second spike with retrospective / debate audio is
pending.

- [x] Spike `tools/spike_whisperx.py` that processes a WAV and emits
      `.whisperx.md` with per-speaker turns
- [x] Isolated venv setup with `uv venv --python 3.13 .venv-whisperx`
      (deprecated later: WhisperX now lives in the unified `.venv`)
- [x] `whisperx` backend in `make_diarizer` that invokes the subprocess
      and replaces `others` segments with the word-level enriched ones
- [x] Re-segmentation by speaker change within a single Whisper turn
      (case `"yeah no that is right"` → 2 separate turns)
- [x] CLI `--diarize whisperx`, config `[diarize.whisperx]` with override
      of model, device, diar_model
- [x] Non-fatal fallback: if the subprocess fails, the live transcription is preserved
- [x] "Live snappy" auto-tune when backend=whisperx: drops to `medium` +
      `min_silence_ms=400` + `max_chunk_ms=10000` automatically to reduce
      live latency ~3×, backed by `large-v3` re-pass at close. Respects
      explicit user overrides (config.toml or CLI) via `cfg.user_overrides`
      tracking. Empirical justification: medium vs large-v3 Jaccard = 0.953
      on an English technical podcast, −2 unique words in vocabulary
      (validated on RTX 4070 with `tools/compare_models.py`)
- [x] Full offline reprocess `--reprocess-whisperx <SESSION_ID>` that
      re-transcribes `mic.wav` + `others.wav` from scratch, merges by
      timestamp, and regenerates every output
      (`.json/.txt/.srt/.md/.metrics`). Useful for sessions recorded
      without `--diarize whisperx` or where diarization failed because of
      OOM / missing HF_TOKEN. Makes a defensive backup of the original
      JSON as `.json.bak.<timestamp>`. Reusable refactor: extracted
      `WhisperXDiarizer.run_on_wav()` (no-merge) and moved
      `write_speakers_template()` from `PyannoteDiarizer` to
      `jarvis/diarize.py` as a free function. Bonus: fix bug where the
      live WhisperX backend announced "template created" but did not
      actually write it
- [x] Unification live ↔ reprocess: the live flow with `--diarize whisperx`
      now also re-processes `mic.wav` with WhisperX (previously it kept
      the segments from the live faster-whisper pipeline, which produced
      inconsistent output between live and reprocess on the same audio).
      Live streaming stays as pure visual feedback; the final output is
      always produced by WhisperX via the shared helper
      `run_whisperx_on_session_wavs()`. Guarantees that
      `./jarvis-cli --diarize whisperx` and `./jarvis-cli --reprocess-whisperx`
      produce equivalent outputs on the same audio (modulo backups and
      capture/VAD metrics that only exist in live). Fallback preserved:
      if WhisperX fails on both WAVs in live, the segments from the live
      pipeline are kept as a backup
- [x] Bench on NVIDIA GPU: with cuda the re-pass drops from ~3 min to
      ~100 s on 57 min of audio (33× realtime). Enough to make it a
      candidate as default on GPUs ≥8 GB VRAM in a future phase
- [x] **VRAM release before the re-pass**: `Transcriber.unload()` +
      `torch.cuda.empty_cache()` on closing the capture, before launching
      WhisperX. Frees ~1.96 GB (the live `medium` model) so the re-pass
      `large-v3` fits comfortably on 8-12 GB GPUs without OOM
- [x] **Retry-on-OOM** in `tools/run_whisperx.py`: if CUDA OOMs with
      `batch_size=N`, retry with `batch_size=N/2` down to 2. Covers the
      edge case where a very long session accumulates activations
- [x] **Full CPU threading optimization** for WhisperX:
      `--cpu-threads N` (default auto = all cores) in
      `tools/spike_whisperx.py` and `tools/run_whisperx.py`; sets
      `OMP_NUM_THREADS` / `MKL_NUM_THREADS` / `OPENBLAS_NUM_THREADS` /
      `NUMEXPR_NUM_THREADS` BEFORE the imports (necessary so the native
      kernels read them), `torch.set_num_threads()` +
      `torch.set_num_interop_threads()`, and passes `threads=` to
      `whisperx.load_model`. Makes the most of GPU-less MacBooks and
      Linux/Windows PCs without CUDA
- [x] **`cfg.user_overrides` tracking**: the snappy-mode auto-tune only
      applies if the user has NOT explicitly set those parameters (in
      `config.toml` or CLI). If the user pinned
      `whisper.model_size = "large-v3"` in their config, Jarvis respects
      it and does not degrade to `medium` even when the backend is
      WhisperX
- [x] **Smart `_resolve_python_bin`** in `WhisperXDiarizer`: prioritizes
      `JARVIS_WHISPERX_PYTHON` env var → `cfg.python_bin` → checks
      whether `sys.executable` has WhisperX importable → falls back to
      `REPO_ROOT/.venv/bin/python`. Eliminated the bug class where the
      user invoked `python -m jarvis` against the system without
      WhisperX and the subprocess failed with `ModuleNotFoundError`
- [x] **Actionable error parsing** in `WhisperXDiarizer`: detects
      common patterns in the subprocess stderr (CUDA OOM, missing
      HF_TOKEN, model not found) and reformats the error with specific
      hints instead of the raw WhisperX traceback
- [x] **Phantom `others` speaker fix**: segments where pyannote fails
      to assign a `speaker_id` now receive `SPEAKER_UNKNOWN` instead of
      the generic `others` role. Eliminated a spurious entry in the
      "per speaker" table of the final MD
- [x] **Defensive JSON backup** in `--reprocess-whisperx`: before
      regenerating, copy the original JSON as
      `<id>.json.bak.<YYYYMMDD_HHMMSS>`. Allows undo if the reprocess
      turns out worse than the live result
- [x] **Pyannote-only offline reprocess** `--reprocess-pyannote <SESSION_ID>`:
      reloads segments from JSON, re-runs pyannote on `others.wav` only
      (no ASR), regenerates outputs; mutual exclusion with
      `--reprocess-whisperx`; same backup + speaker-hint flags
- [x] **Metadata refresh post-reprocess**: `_resolve_effective_whisperx_runtime`
      in `jarvis/reprocess.py` resolves `auto/auto/auto` to the real
      values (`large-v3 / cuda / float16`) so the regenerated MD does
      not display stale metadata from the previous live run
- [x] **`run_whisperx_on_session_wavs` shared helper** in
      `jarvis/reprocess.py`: orchestrates WhisperX over independent
      mic+others (mic with `num_speakers=1` to avoid
      over-segmentation; others with user hints). Reusable from the
      live flow (cli.py post-finalize) and the offline flow
      (`--reprocess-whisperx`), guaranteeing equivalent outputs
- [ ] Second spike with audio that DOES have real overlap (retrospectives,
      backchannels, interruptions), to quantify the benefit of
      word-level vs segment-level attribution

### 7.4 MLX-Whisper backend for Apple Silicon (Mac GPU)

Today faster-whisper / CTranslate2 does NOT support MPS, so on Mac
transcription always falls back to CPU (ARM/NEON kernels). It works —
`medium` runs 3-5× realtime on M3/M4 — but leaves the GPU idle.
[MLX-Whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper)
is Apple's canonical backend for this: 5-8× realtime on M1, higher on M4.
Trade-off: an additional dependency and a different model format (no
shared cache with faster-whisper).

- [x] Create a `WhisperBackend` interface that abstracts the common
      surface (`load`, `detect_language`, `transcribe`, `unload`).
      `FasterWhisperBackend` wraps the current code with no behavior
      change; `MlxWhisperBackend` is the new one (macOS only, lazy import)
- [x] Automatic detection in the backend factory: on macOS Apple Silicon
      with `mlx-whisper` importable, `whisper.backend = "auto"` resolves
      to `mlx`; everywhere else it resolves to `faster`. CLI override via
      `--whisper-backend {auto,faster,mlx}` and TOML `[whisper] backend`
- [x] Map of sizes/quantizations: MLX uses its own repos
      (`mlx-community/whisper-*`); the backend resolves Jarvis short names
      (`large-v3`, `medium`, …) and accepts a full `user/repo` override
- [x] Doctor check (Mac-only) that warns when `mlx-whisper` is missing
      and prints the one-line install / opt-in instructions
- [ ] Document the RAM trade-off (MLX shares unified memory with the
      GPU, so `large-v3` on a 16 GB M4 needs ~6-8 GB free) — deferred until
      we benchmark on a real machine
- [ ] (Stretch) Support for
      [whisper.cpp + CoreML](https://github.com/ggerganov/whisper.cpp)
      as a second Mac backend (more portable but ~30-40% slower than
      MLX)
- [ ] Benchmark M4 vs CPU: document the real speedup in the README and
      decide whether to switch the Mac default from CPU to MLX

> **Why post-MVP**: the speedup is real but the CPU path works today for
> live meetings. We prioritize closing the Claude pipeline (Phase B+)
> before fragmenting the backend matrix.

---

## Suggested next milestones (proposed order, updated)

**Phase A — pre-AI transcription quick wins** — **✅ COMPLETED**

1. **§4.14.1 — WM shortcut to the bookmarks FIFO** ✅
   - Hyprland bindings documented in the README
   - Equivalent snippets for sway / i3
   - Remaining: copy into the personal `~/.config/hypr/hyprland.conf`

2. **§4.14 + §1.3 consolidated — `session_*.metrics.json`** ✅
   - `DualCapture.metrics()` → silence_ratio, RMS p50/p95/mean, chunks
     emitted vs chunks at the cap (symptom of bad VAD)
   - `Transcriber.metrics()` → hallucinations broken down per blacklist
     pattern, temperature_fallback per step (0.2/0.4/0.6)
   - `write_metrics()` in `storage.py` with histograms of avg_logprob and
     no_speech_prob, called from `cli.py::main()` post-shutdown
   - "Quality metrics" section in the README with a symptom → action
     table and `jq` examples

3. **§4.17 — Reproducibility, diagnostics, and tooling** ✅
   - `uv` + lockfiles (`base.in/.lock`) versioned; setup on a clean
     machine ~3 min
   - Venv unification (Jarvis + WhisperX in a single one, −7 GB)
   - `scripts/setup.sh` cross-platform + `./jarvis-cli` wrapper
   - `tools/doctor.py` to diagnose the environment
   - `setup_cuda_libs()` with dual CU12/CU13 detection +
     `_print_device_banner` at startup
   - Tooling: `compare_models.py`, `spike_whisperx.py`, `run_whisperx.py`

**Phase A.bis — consciously deferred** (DO NOT do until it bites):

- §2.6 (device hot-swap) — complex, low ROI for personal use. Wait for
  it to fail in a real meeting before prioritizing.
- §3.11 (automatic start/end detection) — N/A currently (web workflow).
  Reopen only if browser tab title auto-detection is considered.

**Phase B — minimum viable AI layer (Claude-only)** (strict order, each
step depends on the previous one):

2. **PyannoteDiarizer backend (§3.9 Block A)** — real implementation of
   pyannote-audio + semi-manual `speakers.yaml` mapping. **Goes before**
   the AI pipeline because the extractor produces `owner` /
   `assignee` per segment; without real diarization those fields come
   out null or `SPEAKER_03` and the value of the extractor drops
   sharply. Moving this to Phase E would guarantee re-processing
   everything afterward.
3. **Unified Claude client (§5.17)** — `LLMClient` with ACP + API key
   fallback, mock for tests, config, and basic metrics.
4. **Single-shot post-session pipeline (§5.18)** — `summarize.py` that
   sends the full `.md` (already with real speakers thanks to B.2) to
   Claude and returns `summary.md` + `decisions.json` +
   `action_items.json` with `owner`/`assignee` populated from the
   start. **This is where you start getting real value.**
5. **LEANN + indexing (§5.19)** — ✅ done 2026-05-19. Single-index with
   metadata (including `speaker`), inline hook at the end of
   `--summarize`, no daemon at rest. CLI: `--ask`, `--search`,
   `--reindex [--rebuild]`. MCP server intentionally deferred to §5.21
   so we don't run any background process before Goose lands.
6. **MCP `jarvis-control` (§5.20)** — ~150 LOC in Python, the only
   MCP you write. The rest are third-party.
7. **Goose + ACP (§5.21)** — online agent with the `meetings` profile.
   First real chat working.

**Phase C — external integrations**:

8. **Atlassian + Bitbucket MCP (§5.20)** — OAuth, no in-house code.
   `tickets` profile.
9. **Calendar MCP (§5.20)** — depending on provider.

**Phase D — optimization and production**:

10. **RAG optimizations (§5.22)** — local reranker + Anthropic prompt
    caching + response cache. Significantly reduces consumption
    without touching the stack.
11. **PII + audit + observability (§5.23, §5.24)** — before any usage
    involving sensitive customer data.

**Phase E — transcription improvements** (in parallel with or after
Phase D depending on usage):

12. **Voice fingerprinting (§3.9 Block B)** — ✅ done 2026-05-29.
    Auto-mapping `SPEAKER_NN → known person` by centroid embedding
    (`jarvis/voiceid.py`), backend/device agnostic. `--learn-voices`
    seeds the store from already-labeled sessions; new sessions
    auto-fill `speakers.toml` (>=0.80) or suggest (>=0.70). Removes the
    manual naming step for recurring participants.
13. **Device hot-swap (§2.6)** — consciously deferred (see Phase A.bis).
14. **Bidirectional voice (§5.25)** — separate project, optional
    advanced.

**Phase F — optional (local models)** — activate only if one of the
triggers in §6.28 is met:

15. **Local Ollama stack (§7.1)** — installation + comparative smoke
    test of summarizers. Enables §7.2 and §7.3.
16. **Map-reduce pipeline with local models (§7.2)** — alternative to
    the single-shot Claude of §5.18 when operating offline or without
    an available subscription.
17. **Cascade with local router/compressor (§7.3)** — aggressive
    remote-token savings for high volume.

Version control status: `git` repo initialized on `main`, local identity
configured, initial commit with the full base.

## 8. macOS system audio: Core Audio Process Taps (native, no BlackHole)

**Status: researched (2026-08-28), deferred.** The current automated path
(`--setup-macos-audio` → BlackHole + programmatic Multi-Output Device via
`jarvis/macos_audio.py`) works on every macOS version and is the shipped
solution. This section records the findings for a future driver-free path.

macOS 14.4+ exposes `AudioHardwareCreateProcessTap` + tap-aware aggregate
devices: system output can be captured natively with no virtual driver and
no output re-routing (the user keeps hearing audio normally). References:
Apple's "Capturing system audio with Core Audio taps", `insidegui/AudioCap`
(reference implementation), `audiotee` (stdout PCM helper).

Known risks measured against macOS 26 (Tahoe), from production reports:

1. **TCC attribution**: the "System Audio Recording" permission
   (`kTCCServiceAudioCapture`, separate from Screen Recording) is granted
   to the *responsible* launching app. A terminal without
   `NSAudioCaptureUsageDescription` gets **silent zeroed audio instead of
   an error** — our 3s RMS probe would catch this.
2. **App bundle required on macOS 26**: plain CLI binaries don't appear in
   Privacy settings; the helper would need a minimal `.app` wrapper.
3. **Signing**: ad-hoc signing invalidates TCC grants on every recompile;
   a stable (free) Apple Development certificate is required.
4. **Fragility**: tap aggregates have gone silent under specific
   output-device conditions (screenpipe #101); several projects
   (Debrief, macparakeet) eventually moved to ScreenCaptureKit audio,
   which needs the broader Screen Recording permission.

Migration plan if attempted: add a `--system-audio tap` experimental mode
supplying the `others` stream as a PCM pipe (parallel to the avfoundation
ffmpeg path in `capture.py`), probe RMS at startup, and fall back
automatically to the BlackHole/MOD path with a permissions message.
