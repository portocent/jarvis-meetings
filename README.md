# Jarvis — Local meeting transcription with Whisper

Captures your microphone and the system audio in parallel, transcribes them
with `faster-whisper`, and produces structured outputs ready for an LLM
(Claude) to generate reports, summaries, and answer questions about your
meetings.

## Features

- **Dual capture** (mic + system monitor) via two independent `ffmpeg`
  pipelines; every segment is tagged as `you` or `others`.
- **Silence-based chunking** (in-house VAD): chunks are cut when a phrase
  ends, not every N fixed seconds.
- **Whisper `large-v3`** by default, with automatic GPU/CPU detection.
- **Multi-language restricted to Spanish / English** (forced or autodetect).
- **Audio pre-processing** in ffmpeg (`highpass → afftdn → dynaudnorm`)
  tuned for heterogeneous accents and far-field voices on calls.
- **Custom vocabulary** (`proper_nouns`): names and domain-specific terms
  that bias decoding — via Whisper's `initial_prompt` in the live pass, and
  via faster-whisper's native `hotwords` when the WhisperX re-pass is on
  (where it is the only channel that reaches the final transcript, since
  the live pass is discarded). `tools/eval_transcription.py` ranks the names
  your own sessions actually get wrong.
- **Post-Whisper anti-hallucination filter**: drops signature phrases from
  the subtitle dataset ("Subtitles by …", "Thanks for watching", "♪").
- **External configuration** at `~/.config/jarvis/config.toml` (XDG-aware)
  with a clear precedence order: defaults < TOML < CLI flags.
- **Outputs for humans and for LLMs**: `.txt`, `.srt`, `.json`, and a
  structured `.md`.
- **Live bookmarks** via `SIGUSR1` or a FIFO at `/tmp/jarvis.fifo`.
- **Status display** in the terminal with elapsed time, counters, and
  pending queue.
- **Desktop notification** on completion.
- **Cross-platform**: Linux (PipeWire/PulseAudio), macOS (avfoundation +
  BlackHole with **automated one-command setup**), Windows (dshow). Defaults
  adapt to your platform.

## TL;DR (60-second version)

```bash
# macOS — install everything (venv + ffmpeg + BlackHole + Multi-Output, automated):
./scripts/setup.sh && ./jarvis-cli --setup-macos-audio && ./jarvis-cli --pick-devices

# Linux:
./scripts/setup.sh

# Daily use — on BOTH platforms, that's all you type:
./jarvis-cli        # record → Ctrl+C to stop → transcript ready
```

Everything else on this page is optional.

## Contents

| Section | What's in it |
|---|---|
| [Structure](#structure) | Repo layout, one line per module |
| [Quick Start](#quick-start) | Per-platform install (macOS / Linux) |
| [Essential commands](#essential-commands) | The 10 commands you actually need |
| [Compatibility](#compatibility) | Supported OS/GPU matrix |
| [Diagnostics](#diagnostics-toolsdoctorpy) | `tools/doctor.py` — first thing to run when anything fails |
| [Quick usage](#quick-usage) | Interactive vs flags, CPU tuning, device picking |
| [macOS audio guide](#macos-pick-mic--system-audio-without-touching-indexes) | Devices by name, Multi-Output automation |
| [Bookmarks](#bookmarks-during-the-session) | Mark moments mid-meeting (Linux hotkeys) |
| [Outputs](#outputs) | What goes in each session folder |
| [Quality metrics](#quality-metrics-session_metricsjson) | Tune VAD/gain from data |
| [Speaker diarization](#speaker-diarization-pyannote-audio) | Who said what, naming, voice fingerprints |
| [Meeting titles & sessions list](#meeting-titles---set-title-optional-end-of-session-prompt) | Renaming, triaging the backlog |
| [People catalog & voice ID](#people-catalog-configjarvispeopletoml) | Cross-session speaker names |
| [Advanced diarization (WhisperX)](#advanced-diarization-with-whisperx---diarize-whisperx) | Word-level + alignment backend |
| [AI layer (LLM)](#ai-layer--provider-agnostic-llm-client-517) | Providers, presets, audit log |
| [Summarization](#post-session-summarization-518) | Summary / decisions / action items |
| [Obsidian export](#obsidian-export---export-obsidian) | Vault mirroring |
| [Cross-session Q&A (RAG)](#cross-session-qa--rag-with-leann-519) | `--ask`, `--search`, planner |
| [Configuration](#configuration) | config.toml reference and tuning |
| [Non-Linux platforms](#non-linux-platforms) | macOS deep details, Windows |
| [Command summary](#command-summary-gpu--cpu) | Full cheat sheet (GPU & CPU) |

## Structure

```
jarvis/
├── jarvis-cli                # shell wrapper: always uses .venv/bin/python
├── jarvis/
│   ├── __init__.py
│   ├── __main__.py           # entry point: `python -m jarvis`
│   ├── config.py             # dataclasses + autodetect device + paths
│   ├── configfile.py         # TOML loader (~/.config/jarvis/config.toml)
│   ├── detect.py             # devices + active window (cross-platform)
│   ├── macos_audio.py        # macOS: Multi-Output Device + auto output switch
│   ├── capture.py            # two parallel ffmpegs + per-stream VAD
│   ├── transcribe.py         # backend-agnostic worker + filters + unload()
│   ├── whisper_backends/     # transcription engine abstraction
│   │   ├── base.py           #   WhisperBackend interface + chunk dataclass
│   │   ├── faster.py         #   faster-whisper / CTranslate2 (default)
│   │   └── mlx.py            #   mlx-whisper (macOS Apple Silicon GPU)
│   ├── storage.py            # JSON/TXT/SRT/MD + resolve_session_dir + migrate
│   ├── display.py            # terminal status bar
│   ├── bookmarks.py          # SIGUSR1 + FIFO listener
│   ├── diarize.py            # Diarizer interface + write_speakers_template
│   ├── diarize_pyannote.py   # pyannote-audio backend (lazy)
│   ├── diarize_whisperx.py   # WhisperX backend (subprocess + run_on_wav)
│   ├── reprocess.py          # --reprocess-whisperx / --reprocess-pyannote + helpers
│   ├── label_speakers.py     # interactive TUI for --label-speakers
│   ├── voiceid.py            # §3.9B voice fingerprinting: VoiceStore + auto-match + --learn-voices
│   ├── people.py             # ~/.config/jarvis/people.toml catalog + alias resolver
│   ├── skills/               # Markdown skills layer (prompts + schemas)
│   │   ├── loader.py         #   layer-aware resolver (~/.config/jarvis/skills/ override)
│   │   ├── summarize.md      #   meeting summary, decisions, actions, topics
│   │   ├── architecture.md   #   architecture brief, risks, tasks, questions
│   │   ├── topic_synthesis.md#   living-topic synthesis across meetings
│   │   ├── ask.md            #   RAG assistant prompt with exact citations
│   │   ├── query_planner.md  #   NL-to-filter query planner
│   │   └── judge.md          #   LLM-as-a-judge faithfulness evaluator
│   ├── commands/             # modular CLI command dispatchers
│   │   ├── sessions.py       #   --list-sessions, --set-title, --migrate, --re-finalize
│   │   ├── people.py         #   --list-people, --recompute-people
│   │   ├── voiceid.py        #   --learn-voices, --list-voices, --forget-voice
│   │   ├── obsidian.py       #   --export-obsidian, --export-obsidian-all, architecture
│   │   ├── ai.py             #   --summarize, --architecture, --ask, --search, --run-skill
│   │   └── diarize.py        #   --reprocess-whisperx, --reprocess-pyannote
│   ├── obsidian/             # modular Obsidian vault exporter
│   │   ├── paths.py          #   vault layout and filename sanitization
│   │   ├── managed.py        #   managed HTML comment markers and checkbox preservation
│   │   ├── wikilinks.py      #   participant wikilink resolution and rewriting
│   │   └── index.py          #   cross-session MeetingRef index and daily stats
│   ├── export_obsidian.py    # facade re-exporting obsidian/ for backwards compatibility
│   ├── llm/                  # AI layer (§5.17): provider-agnostic client
│   │   ├── client.py         #   LLMClient ABC + Response + 5 exceptions
│   │   ├── openai_compat.py  #   OpenAICompatibleClient (covers OpenAI / OpenRouter / Ollama)
│   │   ├── presets.py        #   16 built-in LLMPresets + resolver
│   │   ├── mock.py           #   MockLLMClient (deterministic, for tests)
│   │   └── audit.py          #   append-only JSONL log of every call
│   ├── pipelines/            # post-session pipelines (§5.18+)
│   │   ├── summarize.py      #   meeting summary coordinator and JSON validator
│   │   ├── architecture.py   #   architecture analysis pass
│   │   ├── topic_synthesis.py#   living synthesis updates across topics
│   │   ├── retries.py        #   exponential backoff on transient HTTP 5xx errors
│   │   ├── ask.py            #   RAG retrieval → LLM → answer + sources
│   │   └── query_planner.py  #   NL → typed filters (LLM query planner)
│   ├── rag/                  # cross-session RAG (§5.19): LEANN wrapper
│   │   ├── chunker.py        #   structure-aware chunks per session
│   │   ├── index.py          #   bootstrap / append / rebuild
│   │   ├── search.py         #   typed results + prompt-ready formatter
│   │   └── transcripts.py    #   wide-mode loader: full transcripts + filters
│   └── cli.py                # argparse + orchestration router
├── tests/                    # pytest suite (254 tests, see "Running tests")
│   ├── conftest.py           # fixtures: tmp vault, session_factory, people catalog
│   ├── test_skills.py        # skills loader and markdown prompt rendering
│   ├── test_run_skill.py     # generic skill runner execution
│   ├── test_cli_parser.py    # CLI flags, mutual exclusions, and preset overrides
│   ├── test_query_planner.py # retrieval planner heuristics with MockLLMClient
│   ├── test_export_obsidian_*.py  # exporter coverage (helpers / managed / wikilink / stats / e2e)
│   ├── test_detect_macos_devices.py  # avfoundation parsing + device-name resolution
│   └── test_macos_audio.py   # Multi-Output creation + session output switcher
├── tools/
│   ├── doctor.py             # environment diagnostics (Python/CUDA/deps + macOS audio chain)
│   ├── jarvis_audio_helper.swift  # macOS CoreAudio helper (compiled on demand)
│   ├── run_whisperx.py       # official subprocess used by diarize_whisperx
│   ├── compare_llm.py        # benchmark LLM models on real session pipelines
│   ├── compare_models.py     # benchmark Whisper large-v3 vs medium vs small
│   ├── spike_whisperx.py     # standalone WhisperX runner over any WAV
│   └── eval_voiceid_loo.py   # leave-one-out evaluation for voice fingerprinting
├── docker/
│   ├── Dockerfile.test-cpu   # validate reproducibility without GPU
│   ├── Dockerfile.test-gpu   # validate with NVIDIA
│   └── test-reproducibility.sh
├── requirements/
│   ├── base.in / base.lock   # Python deps + WhisperX (versioned in git)
│   ├── cuda.in / cuda.lock   # CUDA libs (optional, override)
│   └── README.md             # compile → sync workflow
├── requirements-dev.txt      # pytest + ruff (developer tooling)
├── pyproject.toml            # standard PEP 518/621 packaging, pytest & ruff config
├── CONTRIBUTING.md           # guide for contributors and skill authors
├── scripts/
│   ├── setup.sh              # idempotent cross-platform bootstrap
│   ├── setup-macos.sh        # macOS extras: brew stack + hotkey launcher
│   └── jarvis-record-macos   # global-hotkey recorder (skhd/Raycast)
├── config.example.toml       # exhaustive reference for every field
├── JARVIS_ROADMAP.md         # improvements checklist
└── README.md
```

## Quick Start

> Requires **Python 3.13** (pinned by `scripts/setup.sh` and `tools/doctor.py`).
> `uv` will install the right interpreter for you if your system doesn't have it.

### macOS (Apple Silicon or Intel)

```bash
# 1. Install uv (Python/venv manager) and Homebrew if you don't have them.
curl -LsSf https://astral.sh/uv/install.sh | sh          # uv
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"  # brew

# 2. Clone the repo.
git clone <repo-url> && cd jarvis

# 3. Automatic bootstrap (creates .venv with Python 3.13, installs ffmpeg; idempotent).
./scripts/setup.sh

# 4. One-command audio setup: installs BlackHole if missing, creates the
#    "Jarvis Multi-Output" device, verifies it, saves the config.
./jarvis-cli --setup-macos-audio

# 5. Pick your microphone (3s signal test; saved by name, asked only once).
./jarvis-cli --pick-devices

# 6. Validate everything.
.venv/bin/python tools/doctor.py
```

That's it. From now on `./jarvis-cli` records with your saved devices and
handles the system-output switching automatically (restored on Ctrl+C).

Optional GPU on Apple Silicon: `./jarvis-cli --whisper-backend mlx` (see
[Command summary](#command-summary-gpu--cpu) for recommended combos).

### Linux

```bash
# 1. Install uv.
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Clone the repo.
git clone <repo-url> && cd jarvis

# 3. Automatic bootstrap (detects OS + GPU; idempotent).
./scripts/setup.sh

# 4. Export your Hugging Face token for diarization.
export HF_TOKEN=hf_xxx   # generate one at https://hf.co/settings/tokens

# 5. Validate that everything is OK.
.venv/bin/python tools/doctor.py

# 6. Run (use the `./jarvis-cli` wrapper, which ALWAYS invokes .venv).
./jarvis-cli --diarize whisperx
```

### Before your first diarization

You have to accept the terms of use (free, one click each) for the
`pyannote.audio` models on Hugging Face. **The doctor tells you which ones
are missing**, but the full list is:

- https://hf.co/pyannote/segmentation-3.0
- https://hf.co/pyannote/speaker-diarization-3.1
- https://hf.co/pyannote/speaker-diarization-community-1

### Essential commands

The 10 you actually need. The full cheat sheet lives at the bottom in
[Command summary](#command-summary-gpu--cpu).

| Action | Command |
|---|---|
| Record a meeting (everything automatic) | `./jarvis-cli` |
| Record + word-level diarization at close | `./jarvis-cli --diarize whisperx` |
| Apple Silicon GPU: Whisper + diarization on the M-chip | `./jarvis-cli --whisper-backend mlx --diarize pyannote --diarize-device mps --model medium` |
| Pick mic / system audio interactively (macOS, saved) | `./jarvis-cli --pick-devices` |
| Name the speakers after a meeting (TUI) | `./jarvis-cli --label-speakers <id>` |
| Rename a session after the fact | `./jarvis-cli --set-title <id> --title "Sprint Retro Q3"` |
| List sessions with status (triage the backlog) | `./jarvis-cli --list-sessions` |
| List available LLM skills in Markdown | `./jarvis-cli --list-skills` |
| Run a community Markdown skill on a session | `./jarvis-cli --run-skill <skill> <id>` |
| LLM summary of a session | `./jarvis-cli --summarize <id>` |
| Ask questions across ALL meetings (RAG) | `./jarvis-cli --ask "qué decidimos hoy?"` |
| Diagnose anything that "doesn't work" | `.venv/bin/python tools/doctor.py` |

> **Note on `--run-skill`**: it is a *generic prompt runner* — it renders the
> skill, makes one LLM call, and writes the raw response to
> `<session_id>.<skill>.md`. It does **no schema validation** and writes no
> side artifacts. For the built-in skills always prefer the dedicated flags
> (`--summarize`, `--architecture`), which validate the JSON payload and emit
> `.decisions.json` / `.action_items.json` / `.topics.json`.

## Compatibility

| OS | Arch | GPU | Status | Notes |
|---|---|---|---|---|
| Linux | x86_64 | NVIDIA 8 GB+ | ✅ Tested | Optimal setup. RTX 4070: WhisperX re-pass in ~5-6 s per 1 min of audio. |
| Linux | x86_64 | No GPU | ✅ Supported | CPU-only with `medium`: live at ~3× realtime. `setup.sh` skips CUDA libs. |
| macOS | Apple Silicon (M1-M4) | Integrated (MPS) | ✅ GPU via MLX (opt-in) | `--whisper-backend mlx` + `--diarize-device mps` runs both transcription and diarization on the M-series GPU (unified memory). Default backend stays on CPU/NEON via `faster-whisper`. System audio via BlackHole — **installed and routed automatically** by `--setup-macos-audio`. |
| macOS | Intel | — | ⚠️ Untested | Should work with BlackHole + `--setup-macos-audio`; no end-to-end validation. |
| Linux | ARM | — | ⚠️ Untested | Compatible in theory; no validation. |
| Windows | * | * | ❌ Not supported | Use [WSL2](https://docs.microsoft.com/windows/wsl/) with the Linux setup. |

## System requirements (manual, before `setup.sh`)

`setup.sh` installs every Python dep automatically, but a few system
binaries depend on your OS package manager:

- **`ffmpeg`** in `PATH` (audio capture + resampling).
  - Linux Arch: `sudo pacman -S ffmpeg`
  - Linux Debian/Ubuntu: `sudo apt install ffmpeg`
  - macOS: `brew install ffmpeg` (`setup-macos.sh` does this for you)
- **Audio backend** for system capture:
  - Linux: PipeWire or PulseAudio (`pactl`) — ships with every modern desktop.
  - macOS: [BlackHole 2ch](https://github.com/ExistentialAudio/BlackHole) or Loopback —
    **installed automatically** by `./jarvis-cli --setup-macos-audio`.
- **`uv`** ≥ 0.4 to create the venvs (step 1 of Quick Start).

If something is missing, `tools/doctor.py` will tell you with the exact
command to fix it.

## Diagnostics (`tools/doctor.py`)

Before the first recording, after switching machines, or whenever something
fails "weirdly", run:

```bash
.venv/bin/python tools/doctor.py
```

It prints an actionable summary of:

- Python version and whether `uv` is installed.
- System binaries (`ffmpeg`, `ffplay`, `pactl`).
- Detected GPU (CUDA + lib versions) or CPU fallback + reason.
- Presence of `whisperx`, `pyannote.audio`, `faster_whisper` in the active venv.
- **macOS only**: `mlx-whisper` (for the GPU-accelerated MLX backend) +
  `torchcodec` + FFmpeg dynamic-library hookup (required by pyannote 4.x on macOS).
  Plus the audio chain: avfoundation device list, virtual loopback presence,
  whether the saved device names still resolve, and whether the
  "Jarvis Multi-Output" device exists (with your current output).
- **Hygiene**: warns if you still have a legacy `.venv-whisperx`
  alongside the unified `.venv` (since 2026-05-17 everything lives in
  one venv; a stale second one will silently shadow imports).
- HF token in env (`HF_TOKEN`).
- Exact command to fix anything that's missing.

It's the first command to run whenever someone reports that "it doesn't work".

## Analysis tooling (`tools/`)

| Tool | What it's for |
|---|---|
| `tools/doctor.py` | Environment diagnostics (see above). |
| `tools/compare_models.py` | Benchmarks `large-v3` vs `medium` vs `small` on the same WAV: load time, realtime factor, vocabulary Jaccard vs baseline. Useful to decide whether stepping down models is worth it on your hardware. |
| `tools/spike_whisperx.py` | Standalone WhisperX runner over any WAV (without Jarvis). Useful for quality spikes or comparisons with external audio. Auto-detects GPU; supports `--cpu-threads`. |
| `tools/compare_llm.py` | Compares LLM models on the REAL summarize pipeline (same prompts, one session copy per model): tokens, latency, schema_errors, deterministic grounding checks (speaker/timestamp/topic traceability vs the transcript) and optional LLM-as-judge scores (`--judge`). Writes a side-by-side `report.md` under `~/Jarvis_Logs/model_compare/`. Entries are preset names (`go-ds41flash`) or raw model IDs. |
| `tools/run_whisperx.py` | Official subprocess invoked by `WhisperXDiarizer` (JSON contract, retry-on-OOM, CPU threading). Not meant to be called by hand. |

Example model comparison on a podcast WAV (RTX 4070):

```bash
.venv/bin/python tools/compare_models.py \
    --audio ~/Jarvis_Logs/sessions/session_20260517_181556/session_20260517_181556.others.wav \
    --lang en --device cuda \
    --models large-v3 medium small
```

Typical output:

```
[large-v3] transcribe: 18.0 s  (18.0× realtime)  segments: 98  words: 900
[medium]   transcribe:  5.9 s  (54.6× realtime)  segments: 85  words: 865
[small]    transcribe:  3.4 s  (94.5× realtime)  segments: 89  words: 931

[medium vs large-v3]  speedup 3.01×  Jaccard vocab 0.953
[small  vs large-v3]  speedup 5.22×  Jaccard vocab 0.894
```

→ Confirms with data when stepping down models is worth it. The WhisperX
"live snappy" auto-tune (medium in live, large-v3 on the re-pass) is backed
by these numbers.

## Validate reproducibility before sharing (optional)

If you're handing the repo to someone else or publishing it, it's worth
validating that the setup works on a fresh machine. The project ships a
Docker orchestrator that simulates exactly that:

```bash
# Prerequisite: lockfile generated (already committed in the repo; only
# recompile if you changed base.in). WhisperX lives in the same venv as Jarvis.
uv pip compile --python-version 3.13 requirements/base.in -o requirements/base.lock

# cuda.lock is OPTIONAL (override cublas/cudnn to versions different from
# the ones torch ships). Default: skip.
# uv pip compile --python-version 3.13 requirements/cuda.in -o requirements/cuda.lock

# "Linux without GPU" test (clean Ubuntu 24.04).
./docker/test-reproducibility.sh cpu

# "Linux + NVIDIA" test (requires nvidia-container-toolkit on the host).
./docker/test-reproducibility.sh gpu

# Both.
./docker/test-reproducibility.sh both
```

The script copies the repo to `/tmp/jarvis-reproducibility-test` excluding
`.venv*` and `__pycache__/`, builds the image, mounts the copy, and runs
`setup.sh` + `doctor.py` inside. If it passes, you can share with confidence.

Limitations of the Docker test:
- It doesn't validate live audio capture (containers don't expose PulseAudio).
- It doesn't validate macOS (Docker doesn't provide Darwin images). For
  Mac, the recipient runs `./scripts/setup.sh` natively and
  `.venv/bin/python tools/doctor.py`.

See `docker/Dockerfile.test-cpu` and `Dockerfile.test-gpu` for details.

## Quick usage

### Interactive (default)

```bash
./jarvis-cli
# Asks for language (es/en/auto) → mode → starts recording.
# Ctrl+C to stop.
```

### With flags (no prompts)

```bash
./jarvis-cli --lang en --mode batch --title "Sprint Retro" --no-confirm
```

### Force CPU (MacBooks and GPU-less PCs)

Jarvis supports 100% CPU inference using the INT8/AVX2 kernels of
[CTranslate2](https://github.com/OpenNMT/CTranslate2) for Whisper and
PyTorch's native threads for pyannote. The idea: the same code runs on a
workstation with an RTX 4070, on an M-series MacBook, and on a GPU-less
laptop.

Recommended shortcut:

```bash
# Uses the lightest model and all available cores.
./jarvis-cli --cpu --model medium
```

Equivalent to `--device cpu` + `cpu_threads = os.cpu_count()` +
`compute_type = int8`.

Fine-grained options:

| Flag | What it does |
|---|---|
| `--cpu` | Shortcut for `--device cpu`. If you also pass `--device`, the explicit one wins. |
| `--cpu-threads N` | Caps the inference threads for Whisper **and** pyannote. `0` or absent = autodetect (`os.cpu_count()`). |
| `--model {medium,small,base,tiny}` | Lowering the model size is the lever with the biggest impact on CPU. `medium` gives good multi-language quality; `small` runs comfortably on 8 GB MacBooks. |
| `--compute-type int8` | Default when device=cpu. `int8_float16` and `float32` also work; `int8` is the sweet spot. Ignored by the `mlx` backend (precision is baked into the chosen MLX repo). |
| `--whisper-backend {auto,faster,mlx}` | Choose the transcription engine. `auto` (default) → `faster-whisper` on every platform, except macOS Apple Silicon with `mlx-whisper` installed → switches to `mlx` automatically. Pin explicitly when you want determinism or to override autodetection. |
| `--mode {batch,single}` | `batch` (default): live transcription as the meeting runs, split by silence — what you want for any real recording. `single`: skip live decode and transcribe the full audio in one pass at the end — useful when you'd rather not hear text appear during a call, or for ultra-short clips where the live overhead isn't worth it. |

Typical combos:

```bash
# MacBook M2 (10 cores), normal session: medium + int8 + all cores.
./jarvis-cli --cpu --model medium

# GPU-less PC with a strong CPU (e.g. Ryzen 5800X, 8c/16t): cap at physical
# cores to avoid cache contention.
./jarvis-cli --cpu --cpu-threads 8 --model medium

# Weak laptop (4 cores): drop to small and leave 1 core free for the OS.
./jarvis-cli --cpu --cpu-threads 3 --model small
```

Performance notes:

- **Internal empirical benchmark** (Ryzen 24-thread, INT8, English audio with continuous speech):

  | Model | Wall-time / audio duration | Quality vs GPU |
  |---|---|---|
  | `large-v3` | **≈ 1× realtime** (comfortably keeps up with live) | Identical (98.7% of segs in the `[-0.5, 0)` bucket on both) |
  | `medium` | ~2-3× realtime | Equivalent for meetings |
  | `small` | ~5-8× realtime | OK for major languages; proper nouns are worse |

  → On modern CPUs (12+ physical cores, M3/M4) `large-v3` performs so well
  that you usually don't need to step down. On 4-8 core CPUs, start with
  `medium`. The real signal to step down is when `q=...` in the status bar
  keeps growing during the recording.

- CT2 with INT8 typically saturates around **4-8 effective cores** on
  Whisper's kernels (the matmuls are small). You'll see `htop` spiking on
  just a few cores and dropping between chunks — that's normal and doesn't
  mean `cpu_threads` isn't working. What matters is the process's total
  `%CPU` during the peak, not how many cores hit 100% simultaneously.
- `cpu_threads` only takes effect when the effective device is CPU. If
  Jarvis detected a GPU, it's silently ignored (only the GPU device is
  logged).
- On Apple Silicon (M1/M2/M3/M4), `faster-whisper` / CTranslate2
  dispatches to the ARM/NEON kernel automatically — nothing to set up
  for the CPU path. If you want to push transcription onto the
  **M-series GPU**, opt into the **MLX backend**
  (`--whisper-backend mlx`, requires `mlx-whisper`); see the
  "Mac M-series and the GPU" section below for the recommended combo
  (MLX + pyannote on MPS).
- If you want to accelerate **only** diarization with your GPU while
  Whisper runs on CPU (Mac-emulation + real-speed case):
  `--cpu --diarize-device cuda --diarize pyannote`. The explicit
  `--diarize-device` wins over the `--cpu` propagation.

### Change model

```bash
./jarvis-cli --model large-v3-turbo --compute-type float16
```

### Custom vocabulary for a single session

```bash
./jarvis-cli --names "Jacobo, María, BIZSYS"
# or from a file (one name per line, '#' to comment):
./jarvis-cli --names-file ~/equipo.txt
```

Names passed via flag are **merged** with those from the TOML.

### List detected audio devices

```bash
./jarvis-cli --list-sources
```

### macOS: pick mic + system audio without touching indexes

On macOS, avfoundation device **indexes shift between boots** (a plugged-in
webcam can move your mic from `:0` to `:1`), so Jarvis lets you pick devices
interactively and remembers them **by name**:

```bash
./jarvis-cli --pick-devices
```

The picker:

1. Lists the avfoundation audio devices (mics first, virtual loopbacks like
   BlackHole under "System audio").
2. Runs a **3-second signal test** on each choice (`✅ Signal detected (RMS
   0.008)` / `⚠️ Silence`) so you never record a silent stream by mistake.
3. Saves the choice to `~/.config/jarvis/config.toml`:

   ```toml
   [audio]
   mic_device_name = "MacBook Air Microphone"
   monitor_device_name = "BlackHole 2ch"
   ```

From then on, plain `./jarvis-cli` uses the saved devices — re-run
`--pick-devices` whenever you switch hardware. Names also work directly as
overrides (`--mic-source "MacBook Air Microphone"`, `JARVIS_MONITOR="BlackHole
2ch"`); the old `:N` index form still works.

Precedence: CLI flag > TOML name > `JARVIS_MIC`/`JARVIS_MONITOR` env > default.

#### One-command setup: `--setup-macos-audio`

The old BlackHole flow required manual steps (brew install, Audio MIDI
Setup, creating a Multi-Output Device, re-routing the system output before
every recording). Now it's one command:

```bash
./jarvis-cli --setup-macos-audio
```

It installs BlackHole 2ch if missing, compiles a small CoreAudio helper
(`swiftc`, one time), **creates the "Jarvis Multi-Output" device
programmatically** (speakers + BlackHole), verifies it with a signal probe,
and saves the config. After that, every session:

- switches the system output to the Multi-Output Device at start
  (BlackHole receives the call audio while you keep hearing it), and
- restores your original output when the recording stops — including
  Ctrl+C. Disable per config with `[audio] auto_switch_output = false`.

Known limitation: macOS does not support volume keys while a Multi-Output
Device is the active output (adjust volume in the app you're using, or in
Audio MIDI Setup). `tools/doctor.py` reports the whole chain (loopback,
Multi-Output, current output) and warns if your output is routed directly
to BlackHole. A driver-free future alternative (Core Audio Taps, macOS
14.4+) is researched in `JARVIS_ROADMAP.md §8`.

### Disable one of the streams (`--no-mic` / `--no-system`)

By default Jarvis opens **two** parallel `ffmpeg` pipelines (mic + sink
monitor) and produces two masters: `*.mic.wav` (you) and `*.others.wav`
(system). There are scenarios in which you want to record only one:

| Case | Flag | What happens |
|---|---|---|
| Test diarization on a podcast / YouTube video without your voice polluting the `others` side | `--no-mic` | The mic `ffmpeg` is not opened, no `*.mic.wav` is generated, and the "mic active but monitor silent" warnings are silenced. |
| Pure dictation / monologue recorded with headphones | `--no-system` | The monitor `ffmpeg` is not opened and no `*.others.wav` is generated. |
| Normal meeting recording | (none) | Both streams active. |

Examples:

```bash
# Diarization test: record ONLY the system output (a video with 2 voices),
# without my microphone adding a third phantom "speaker".
./jarvis-cli --no-mic --diarize pyannote --title "podcast diarization test"

# Dictation: only my voice, I don't want to capture anything from the system.
./jarvis-cli --no-system --title "dictated notes"
```

Restrictions and behavior:

- `--no-mic` and `--no-system` are **mutually exclusive** (one of the two
  streams must be active; if you pass both, the CLI exits with code 2).
- If you disable a stream, its interactive picker is also skipped
  (`--no-confirm` is not required to avoid the prompt for the disabled
  side) and its line in `🎤 Mic` / `🔊 System` shows as
  `(disabled: --no-mic)`.
- The session JSON (`session_*.json`) and derived outputs (`.md`, `.txt`,
  `.srt`) only contain segments from the active side;
  `session_*.metrics.json` keeps both keys (`mic` and `monitor`) for
  compatibility, with `frames_total=0` for the disabled side.
- Diarization (`--diarize pyannote`) runs **only** on the `others` side,
  so `--no-mic` is the natural combination for speaker-diarization tests
  on external audio.

## Bookmarks during the session

> **Linux-specific section** (Hyprland/sway hotkeys + dmenu launchers). On
> macOS the same works via any launcher that can run shell commands
> (Raycast, skhd): send `SIGUSR1` to the Jarvis process for a quick
> bookmark, or echo a label into `/tmp/jarvis.fifo` for a labeled one.

Mark important moments so the LLM prioritizes them in the summary.

### By signal (no text)

```bash
kill -USR1 $(pgrep -fa "python.*-m jarvis" | awk '{print $1}')
```

### By FIFO (with text)

```bash
echo "key decision about the rollout" > /tmp/jarvis.fifo
```

Recommended integration with Hyprland.

> **If you use [Omarchy](https://omarchy.org/)**: edit
> `~/.config/hypr/bindings.conf` (not `hyprland.conf` — that one only
> sources). Omarchy already binds `SUPER+SHIFT+B` to
> `omarchy-launch-browser`, so we use `SUPER+ALT+B` for the labeled
> bookmark, which is free. The native Omarchy dmenu launcher is `walker`
> (not `wofi`).

```ini
# Bookmark without label (SIGUSR1 signal to the `python -m jarvis` process).
# No picker required; ideal to mark "this was important" in the moment.
bind = SUPER, B, exec, pkill -USR1 -f "python.*-m jarvis"

# Labeled bookmark via FIFO (walker in dmenu mode as the picker).
# In Omarchy the browser owns SUPER+SHIFT+B, so we use SUPER+ALT+B.
bind = SUPER ALT, B, exec, sh -c 'label=$(printf "" | walker -d -I -p "bookmark") && [ -n "$label" ] && echo "$label" > /tmp/jarvis.fifo'
```

If you don't use Omarchy and your launcher is different, replace
`walker -d -I -p "bookmark"` with its equivalent:

| Launcher | Command |
|---|---|
| `wofi` | `wofi --dmenu --prompt "bookmark"` |
| `rofi` | `rofi -dmenu -p "bookmark"` |
| `fuzzel` | `fuzzel --dmenu --prompt "bookmark:"` |
| `dmenu` (i3) | `dmenu -p "bookmark"` |

Equivalent for sway (`~/.config/sway/config`):

```
bindsym $mod+b exec pkill -USR1 -f "python.*-m jarvis"
bindsym $mod+Alt+b exec sh -c 'label=$(printf "" | walker -d -I -p "bookmark") && [ -n "$label" ] && echo "$label" > /tmp/jarvis.fifo'
```

After adding the bindings, validate with:

```bash
hyprctl reload && hyprctl configerrors
```

If `configerrors` reports something, review the snippet and retry.

## Outputs

Every session lives in its own folder under `~/Jarvis_Logs/sessions/`:

```
~/Jarvis_Logs/
├── jarvis_log_YYYY-MM-DD.txt          ← cumulative daily log
└── sessions/
    └── session_YYYYMMDD_HHMMSS/       ← one folder per session
        ├── session_*.mic.wav            ← microphone master (backup)
        ├── session_*.others.wav         ← system audio master
        ├── session_*.txt                ← flat transcript with timestamps
        ├── session_*.srt                ← subtitles
        ├── session_*.json               ← source of truth (segments + metadata + bookmarks)
        ├── session_*.md                 ← structured markdown for LLMs
        ├── session_*.metrics.json       ← quality metrics (see section below)
        ├── session_*.speakers.toml      ← SPEAKER_XX → real name mapping (optional)
        ├── session_*.summary.md         ← LLM narrative (after --summarize, see §5.18)
        ├── session_*.decisions.json     ← extracted decisions (after --summarize)
        ├── session_*.action_items.json  ← extracted action items (after --summarize)
        ├── session_*.topics.json        ← topic labels (after --summarize; used by Obsidian export)
        ├── session_*.architecture.md    ← architecture brief (after --summarize / --architecture; only if arch-relevant)
        ├── session_*.architecture.json  ← architecture topics/decisions/risks/tasks/questions (same condition)
        ├── session_*.summary.metrics.json ← LLM call cost/tokens/latency (after --summarize)
        ├── session_*.summary.hash       ← sha256 of transcript for idempotency (after --summarize)
        └── session_*.json.bak.<ts>      ← defensive backup if --reprocess-whisperx / --reprocess-pyannote was run
```

Advantages: every file for a meeting is grouped together
(zip/share/delete is a single operation), `ls sessions/` stays readable
even with hundreds of sessions, and the reprocess `.bak` files don't
pollute the root listing.

### Legacy sessions (flat layout) and migration

Sessions created before 2026-05-19 are in a flat layout (every file
directly under `sessions/`). The tools (`--re-finalize`,
`--reprocess-whisperx`, `--reprocess-pyannote`, `--label-speakers`) still read them fine because
the resolver detects both layouts.

To physically migrate them to their new folder:

```bash
# Preview (touches nothing):
./jarvis-cli --migrate-sessions --dry-run

# Actual migration:
./jarvis-cli --migrate-sessions
```

It's idempotent: sessions already in their folder are ignored. If there's
a name conflict (a file with the same name already exists in the nested
location), the legacy file is preserved with a `.legacy` suffix.

## Quality metrics (`session_*.metrics.json`)

When each session closes, a JSON with aggregated histograms and counters
is written. **Without these numbers, tuning `silence_rms` / `mic_gain` /
the blacklist is shooting in the dark**; with them you can decide based
on data, not intuition.

### Schema

```json
{
  "session_id": "session_20260517_153000",
  "duration_s": 1842.5,
  "n_segments": 312,
  "whisper": {
    "avg_logprob_histogram": { "[-1.50,-1.00)": 8, "[-1.00,-0.50)": 45, ... },
    "no_speech_prob_histogram": { "[0.00,0.10)": 280, ... },
    "low_confidence_count": 8,
    "temperature_fallback_count": 14,
    "temperature_fallback_by_step": { "0.2": 10, "0.4": 3, "0.6": 1 }
  },
  "vad": {
    "mic":     { "silence_ratio": 0.42, "active_s": 1068, "chunks_emitted": 180,
                 "chunks_at_max_cap": 3, "avg_chunk_duration_ms": 5800 },
    "monitor": { "silence_ratio": 0.78, "active_s": 405, "chunks_emitted": 95,
                 "chunks_at_max_cap": 0, "avg_chunk_duration_ms": 4200 }
  },
  "audio": {
    "mic":     { "peak_rms": 8500, "rms_mean": 1450, "rms_p50": 900, "rms_p95": 5200, "frames_total": 60000 },
    "monitor": { "peak_rms": 5100, "rms_mean": 620,  "rms_p50": 400, "rms_p95": 2100, "frames_total": 60000 }
  },
  "hallucinations": {
    "total_dropped": 7,
    "by_pattern": { "Thanks for watching": 4, "Subtitles by …": 2, "<empty_after_normalize>": 1 }
  },
  "speakers": { "you_segments": 142, "others_segments": 170 },
  "languages": { "es": 305, "en": 7 }
}
```

### Quick interpretation (when to tweak what)

| Symptom in `metrics.json` | What to tweak | How |
|---|---|---|
| `vad.<stream>.silence_ratio > 0.7` and there's real speech | lower `audio.silence_rms` | to 150-200 |
| `vad.<stream>.silence_ratio < 0.2` | raise `audio.silence_rms` | to 350-500 (noise passing as speech) |
| `vad.<stream>.chunks_at_max_cap` > 5% of `chunks_emitted` | VAD doesn't detect phrase ends | lower `silence_rms` or raise `min_silence_ms` |
| `vad.<stream>.avg_chunk_duration_ms` < 800 | chunks fragmented on micropauses | raise `silence_rms` to 350-500 |
| `audio.mic.rms_mean < 200` and `rms_p95 < 1000` | mic too quiet | `pactl set-source-volume @DEFAULT_SOURCE@ 130%` and/or `audio.mic_gain = 2.0` |
| `audio.monitor.rms_mean < 200` with a real meeting | wrong sink or low gain | check `--monitor-source` or raise `audio.system_gain` |
| `whisper.temperature_fallback_count / n_segments > 0.3` | dirty audio or unusual vocab | lower gain (clipping), revisit `proper_nouns`, consider `compute_type=float16` |
| `whisper.avg_logprob_histogram` with a long tail in `<=-2.0` | low ASR quality on many segments | improve audio (gain, noise), try `--model large-v3-turbo` |
| `hallucinations.by_pattern` with a new recurring pattern | outdated blacklist | add the pattern to `whisper.hallucination_blacklist` in the TOML |
| `hallucinations.<empty_after_normalize>` high | a lot of silence/noise passing the initial VAD | raise `silence_rms` or raise `no_speech_threshold` to 0.7 |

### Quick examples with `jq`

```bash
# Mic silence ratio in the last session
LAST=$(command ls -td ~/Jarvis_Logs/sessions/session_* | head -1)
jq '.vad.mic.silence_ratio' "$LAST"/*.metrics.json

# Top 5 hallucination patterns most frequently dropped in the last month
jq -s 'map(.hallucinations.by_pattern) | add | to_entries | sort_by(-.value) | .[:5]' \
   ~/Jarvis_Logs/sessions/*/session_*.metrics.json

# Average temperature-fallback rate (signal of difficult audio)
jq -s 'map({n: .whisper.temperature_fallback_count, t: .n_segments})
       | reduce .[] as $i ({n:0,t:0}; .n += $i.n | .t += $i.t)
       | .n / .t' ~/Jarvis_Logs/sessions/*/session_*.metrics.json
```

## Speaker diarization (`pyannote-audio`)

By default, the `others` side is attributed generically. If you want to
distinguish who said what (María vs Carlos vs …), enable the `pyannote`
backend. The info is added after the session over the `*.others.wav` WAV,
so it doesn't affect live transcription.

### Setup (one-time)

1. **Accept the terms of use** on Hugging Face. There are 3 gated repos
   (free, they only ask for your name for usage tracking):
   - <https://huggingface.co/pyannote/speaker-diarization-3.1>
   - <https://huggingface.co/pyannote/segmentation-3.0>
   - <https://huggingface.co/pyannote/speaker-diarization-community-1>
     (only if you're on `pyannote.audio` 4.x — 4.x references this model
     internally when loading the 3.1 pipeline; on 3.x the first two are
     enough)

2. **Generate an access token** at
   <https://huggingface.co/settings/tokens> (the *read* role is enough).

3. **Export the token** in your shell:

   ```bash
   echo 'export HF_TOKEN=hf_xxxxxxxxxxxxx' >> ~/.zshrc   # or ~/.bashrc
   source ~/.zshrc
   ```

   If you prefer a different variable, change it in the config:
   `diarize.pyannote.hf_token_env = "MY_HF_TOKEN"`.

> **Note**: `pyannote.audio` ships installed in `.venv` via
> `./scripts/setup.sh` (it's part of `requirements/base.lock`). No manual
> `pip install` needed.

### Enable per session

**Normal case (you don't know how many speakers there'll be until the end):**

```bash
# Auto-detect, no need to configure the count at all.
./jarvis-cli --diarize pyannote
```

**To bound the range if you have some hint** (improves accuracy without
pinning):

```bash
# You know the team is at most 8 people (but not how many show up today).
# This is the best lever when you don't want to pin the number.
./jarvis-cli --diarize pyannote --max-speakers 8

# You know there are at least 2 (you + client, but more might join).
./jarvis-cli --diarize pyannote --min-speakers 2

# Full band.
./jarvis-cli --diarize pyannote --min-speakers 2 --max-speakers 5
```

**Only when you know for sure** (1:1 daily, recurring standup):

> The hint applies to the `others.wav` only — your own voice is auto-counted
> as 1 on the mic side. So `--num-speakers N` means "N other people in the
> meeting" (not counting you). The same flags work with both backends.

```bash
# 1:1 with a client → 1 other voice on 'others'.
./jarvis-cli --diarize pyannote --num-speakers 1

# Standup with 4 attendees besides you.
./jarvis-cli --diarize pyannote --num-speakers 4

# Same hints work on the WhisperX backend.
./jarvis-cli --diarize whisperx --num-speakers 4
```

Or leave it as a default in the config (same thing: if you leave it all
blank, auto-detect):

```toml
[diarize]
backend = "pyannote"

[diarize.pyannote]
# device = "auto"        # auto | cuda | cpu | mps
# num_speakers = 4       # ONLY if you know for sure
# min_speakers = 2       # lower bound (no ceiling)
# max_speakers = 8       # upper bound (no floor) — the most useful one
```

> **Rule of thumb**: if you have to think for more than 2 seconds about
> which number to put, **don't put any and leave auto-detect**. It's what
> pyannote is optimized to do, and the cost of getting it wrong manually
> (forcing 2 when there were 3, or forcing 5 when there were 2) is bigger
> than the cost of auto-detect.

### Assign real names (`<session>.speakers.toml`)

#### Your own speaker: `[speakers] me`

The mic always records under the internal role `"you"` (it is never a
SPEAKER_XX, so it never appears in the labeling TUI). To have your turns
rendered with your name in MD/TXT/SRT, summaries and Obsidian exports:

```toml
[speakers]
me = "Jacobo"
```

or pass `--me Jacobo` for a single run. A per-session `you = "Someone"`
key in `<id>.speakers.toml` wins over both (hand-editable, preserved by
`--label-speakers`). The JSON keeps the raw role; this is a render-time
rename only. After changing it, run `--re-finalize <id>` (and
`--re-summarize <id>`) to refresh old sessions.

Precedence: `you=` in speakers.toml > `--me` CLI > `[speakers] me` > raw `"you"`.

When a session ends with `pyannote` or `whisperx`, Jarvis creates a
template inside the session folder:

```
~/Jarvis_Logs/sessions/session_20260517_160000/session_20260517_160000.speakers.toml
```

with the detected speakers:

```toml
[speakers]
SPEAKER_00 = ""  # 47 segments, 12.3 min spoken
SPEAKER_01 = ""  # 22 segments, 5.8 min spoken
```

#### Option A: edit by hand (quick if you recognize the voices from the text)

Edit the values with the real names and regenerate the derived outputs
(it does not re-transcribe or re-diarize, it just rewrites MD/TXT/SRT
with the names):

```bash
./jarvis-cli --re-finalize session_20260517_160000
```

#### Option B: interactive TUI with audio (`--label-speakers`)

If the meeting had a lot of speakers or you're not sure who is who just
from reading, open the interactive tool:

```bash
./jarvis-cli --label-speakers session_20260517_160000
```

It shows a table with the detected SPEAKER_XX entries (stats: segs, talk
time, sample text). Speakers that are already assigned are marked with
`✓` on a green row; pending ones with a gray `·`. The title includes a
progress counter (`3/8 named`) so you can see progress at a glance.

You select one by its number and enter the detail view: top-10 fragments
by duration (the longest are usually clean monologues, ideal for voice
ID). You play each fragment with `<N>` (`ffplay` over the master WAV,
no temp files); **Enter during playback cuts it** so you don't have to
listen to the whole fragment if you already identified the voice. When
you're sure, type `name Juan` to save it in the toml.

Below the fragments table the TUI also renders a **Catalog suggestions**
block with the top entries from `~/.config/jarvis/people.toml` (ranked
by `sample_count`). If the person you want is in the top-5 you can just
`pick <N>` instead of typing the name. When the catalog grows past
five — typing `search lu` filters it to entries matching "lu" on
canonical, aliases, or slug (accent-insensitive, prefix matches first).
The number column then indexes into the filtered list, so `pick 1`
assigns the top match. Bare `search` (no args) resets to the default
top-5 view.

```
📂 session_20260519_093222  (29:22, lang=en, 3/8 named)
┏━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━┳━━━━━━━┳────────────┳──────────────┓
┃ N ┃ Speaker         ┃  Talk ┃ Segs ┃ Words ┃ Status     ┃ Sample text  ┃
┡━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━╇━━━━━━━╇────────────╇──────────────┩
│ ✓ │ SPEAKER_02      │ 06:43 │  114 │  1067 │ → Juan     │ I thought... │
│ · │ SPEAKER_01      │ 05:39 │   69 │   793 │ —          │ hi guys...   │
│ ✓ │ SPEAKER_06      │ 02:22 │   27 │   308 │ → María    │ Okay, so...  │
└───┴─────────────────┴───────┴──────┴───────┴────────────┴──────────────┘

> 2

🎤 SPEAKER_01  (69 segs, 05:39 talk, 793 words)
   WAV: session_20260519_093222.others.wav

  ┌───┬─────────────────┬──────┬─────────────────────────────────┐
  │ N │ Time            │  Dur │ Text                            │
  ├───┼─────────────────┼──────┼─────────────────────────────────┤
  │ 1 │ 17:04 → 17:25   │ 21.6s│ do whatever she wants to the…   │
  │ 2 │ 18:26 → 18:46   │ 19.2s│ ordering part the the only thing│
  │ … │                 │      │                                 │
  └───┴─────────────────┴──────┴─────────────────────────────────┘

Commands: <N> play · name <X> assign · clear · back · ? help
> 1
▶ 17:04 → 17:25  "do whatever she wants to the board..."
  (Enter to stop)

> name Fabian
✓ SPEAKER_01 → "Fabian" saved.
```

Every `name` is saved instantly to the `.speakers.toml` (you never lose
work if you're interrupted with Ctrl+C). On exit it offers to run
`--re-finalize` automatically to apply the mapping.

**Requirements**: `ffplay` (ships with `ffmpeg`, already a transitive dep
of the project) and a terminal with input support (doesn't work over
`ssh` without a TTY, or if you redirect to a pipe). The TUI forces
cooked mode on the terminal and restores the state on exit, so it's
robust against libraries (sounddevice, torch) that leave stdin in raw
mode.

#### Source of truth

The main `.json` keeps the raw IDs (`SPEAKER_00`) as the source of truth,
in case you want to redo the mapping later. The `.toml` is editable as
many times as you want: every `--re-finalize` applies it.

> **Automatic voice fingerprinting** (cross-session mapping without
> re-labeling every session) is planned for a later phase. For now, with
> each new face you edit the toml once (or use the TUI) and you're done.

### Meeting titles (`--set-title`, optional end-of-session prompt)

Sessions are stored under their technical ID (`session_YYYYMMDD_HHMMSS`),
but Jarvis also tracks a human-readable `meeting_title` field that
flows into the MD header (`# <title>`), the RAG chunk metadata
(so `--ask` can cite "session X about Y"), and any future export. There
are three ways to set it:

1. **At session start** with `--title`:

   ```bash
   ./jarvis-cli --diarize whisperx --title "Sprint Retro Q3"
   ```

2. **After the recording finishes**, with `--set-title` (the most
   convenient flow for meetings that start fast and you only know the
   real topic afterwards):

   ```bash
   # Set or update
   ./jarvis-cli --set-title session_20260520_100531 --title "Sprint Retro Q3"

   # Clear (back to "Meeting" in the MD)
   ./jarvis-cli --set-title session_20260520_100531 --title ""

   # Interactive: prompts on stdin if --title is omitted (only on a TTY)
   ./jarvis-cli --set-title session_20260520_100531
   ```

   This edits `metadata.meeting_title` in the JSON and re-runs
   `--re-finalize` internally so MD/TXT/SRT get rewritten with the new
   title. Hint: run `--reindex` afterwards if you want the RAG index to
   reflect the new title in `--ask` citations.

3. **An end-of-session prompt** that asks for the title right before
   Jarvis writes the outputs. It's **opt-in**:

   ```toml
   # ~/.config/jarvis/config.toml
   [ui]
   prompt_title_at_close = true
   ```

   When enabled, after the session ends and diarization finishes you'll
   see:

   ```
   📝 What was this meeting about? (Enter to skip)
      Title: _
   ```

   The prompt is **skipped silently** when:
   - you already passed `--title "..."` on the recording command (CLI wins);
   - stdin is not a TTY (cron / hotkey launchers / piped runs);
   - you hit Enter without typing anything (treated as "skip").

   Whatever you type is stored as `metadata.meeting_title` **before**
   `finalize()`, so the title appears in the very first MD/JSON written —
   no follow-up `--re-finalize` needed, and the auto-summarize pipeline
   (if enabled) already sees the right title.

### Triage your backlog (`--list-sessions`)

Companion to `--set-title`: lists every session under `sessions_dir`
with the four status flags that drive the post-recording workflow.

```bash
./jarvis-cli --list-sessions
```

Sample output:

```
ID                       Started               Dur  Spk  L S I  Title                People
-------------------------------------------------------------------------------------------
session_20260520_100531  2026-05-20 10:05  00:47:23    4  ✗ ✗ ✗  (untitled)           —
session_20260519_093222  2026-05-19 09:32  01:12:08    3  ✓ ✓ ✓  Sprint planning Q3   Bob, Ana +1
session_20260518_141201  2026-05-18 14:12  00:32:15    2  ✓ ✗ ✓  1:1 with PM          Carlos

3 session(s).
Pending: 1 untitled, 1 unlabeled, 1 unsummarized, 1 unindexed.
Legend: L=labeled  S=summarized  I=indexed in RAG
```

`People` shows canonical names from `~/.config/jarvis/people.toml`
(aliases like "Robert" are collapsed to canonical "Bob"). The list is
truncated to two names with `+N` when more participated; pass `--json`
to see the full array.

Status columns:

- **L** — at least one speaker in `<id>.speakers.toml` has a real name.
  Sessions recorded with `--diarize noop` (no SPEAKER_XX) report `✗`
  because there is nothing to label.
- **S** — `<id>.summary.md` exists. A stale summary (transcript edited
  since) still reports `✓`; use `--re-summarize` to refresh.
- **I** — the session has at least one chunk in the RAG index. Shows
  `?` when the RAG index does not exist yet (run `--reindex` to bootstrap).

Filters (each one is additive — combine to scope further):

| Goal | Flag |
|---|---|
| Only show untitled sessions | `--untitled` |
| Only show sessions with unlabeled speakers | `--unlabeled` |
| Only show sessions without a summary | `--unsummarized` |
| Only show sessions not in the RAG index | `--unindexed` |
| Only show sessions where NAME participated | `--with NAME` (resolves aliases) |
| Date range | `--since YYYY-MM-DD` / `--until YYYY-MM-DD` |
| Cap rows (default 30) | `--limit N` or `--all` |
| Machine-readable output | `--json` |

Examples:

```bash
# Find this week's untitled sessions to rename them.
./jarvis-cli --list-sessions --untitled --since 2026-05-15

# Show every session ever recorded, no cap.
./jarvis-cli --list-sessions --all

# Show only sessions where Bob participated (resolves "Robert" alias too).
./jarvis-cli --list-sessions --with bob

# Pipe into a shell loop to rename a batch (--json gives stable keys).
./jarvis-cli --list-sessions --untitled --json --all \
  | jq -r '.[].session_id' \
  | while read id; do
      read -p "Title for $id: " title
      ./jarvis-cli --set-title "$id" --title "$title"
    done
```

### People catalog (`~/.config/jarvis/people.toml`)

Jarvis keeps a cross-session catalog of every person you label, so you
never have to retype the same name twice and you never end up with "Bob"
and "Robert" being silently treated as two different people downstream
(RAG queries, summaries, the Obsidian export).

**The file is created automatically** the first time you accept the
"Add 'Bob' to your people catalog?" prompt in `--label-speakers`. It
lives by default at `~/.config/jarvis/people.toml`; override with
`[paths] people_file = "..."` in `config.toml` if you want it
elsewhere (e.g. synced via dotfiles).

Shape:

```toml
[people.bob]
canonical    = "Bob"
aliases      = ["Robert", "bob.j"]
voice_id     = ""                  # reserved for voice-print matching (future PR)
sample_count = 8                   # cached counter (drift-tolerant)
first_seen   = "2024-03-15"
last_seen    = "2026-05-20"
role         = ""                  # free-form tag (optional)
```

`sample_count` and `last_seen` are **cached denormalizations** —
populated on every TUI assignment and rebuildable from scratch by
scanning the per-session TOMLs. The file size stays **constant per
person**, no matter how many sessions you record (no `sessions = [...]`
array that grows linearly with use). If you ever suspect drift (after
bulk relabeling or hand-editing the TOML), run:

```bash
./jarvis-cli --recompute-people
```

It zeroes the counters and recomputes them by walking every
`<id>.speakers.toml` under `sessions_dir`. Idempotent — safe to run any
time.

#### Bootstrapping the catalog from existing sessions

If you already have a backlog of labeled sessions when you adopt the
catalog, seed it by running a small one-shot script (read existing
mappings, create catalog entries, then recompute counters):

```python
from jarvis.config import Config
from jarvis.configfile import apply_config_data, load_config_file
from jarvis.people import (
    load_people, save_people, slugify, unique_slug, Person,
    recompute_counts_from_sessions, resolve_canonical,
)
from jarvis.storage import list_sessions

cfg = Config()
data, _ = load_config_file(None)
apply_config_data(cfg, data)

people_path = cfg.paths.resolve_people_file()
people = load_people(people_path)

for entry in list_sessions(cfg.paths.sessions_dir):
    for name in entry.participants:
        _, person = resolve_canonical(name, people)
        if person is None:
            slug = unique_slug(slugify(name), set(people.keys()))
            people[slug] = Person(slug=slug, canonical=name)

recompute_counts_from_sessions(people, cfg.paths.sessions_dir)
save_people(people, people_path)
```

After running, edit `~/.config/jarvis/people.toml` to merge duplicates
(`canonical = "Bob"` + `aliases = ["Robert"]`) and re-run
`./jarvis-cli --recompute-people` to reflect the alias collapse in
the counters.

Workflow integrations:

| Where | What it does |
|---|---|
| `--label-speakers <id>` | Shows a **Catalog suggestions** table ranked by `sample_count` (top 5). Use `pick <N>` to one-keystroke-assign a known person. When the catalog grows past the top-5 view, use `search <query>` to filter the catalog by substring (accent-insensitive, alias-aware) — `pick <N>` then indexes into the filtered list. Bare `search` resets to the default top-5. Typing `name Robert` while Bob has Robert as alias auto-resolves to canonical "Bob". Brand-new names trigger a "Add to catalog?" prompt (defaults to yes). |
| `--re-finalize <id>` / end-of-labeling auto-finalize | Applies catalog aliases when regenerating MD/TXT/SRT, so the transcript shows one canonical spelling even if the session TOML uses an alias. The session's `.json` keeps the raw mapping as source of truth. |
| `--set-title <id>` | Calls re-finalize, so canonical names propagate to the MD H1 / transcript at the same time as the new title. |
| `--list-sessions` | Shows the **People** column with canonical names. `--with NAME` filters using alias resolution. |
| `--list-people` | Read-only dump of the catalog (text or `--json`). |
| `--recompute-people` | Zero out `sample_count` / `first_seen` / `last_seen` and re-derive them from every session's `.speakers.toml`. Idempotent. |

```bash
# See who's registered.
./jarvis-cli --list-people

# JSON for scripting.
./jarvis-cli --list-people --json | jq '.[].canonical'

# Pair with --with for "every session with Ana":
./jarvis-cli --list-sessions --with ana
```

Hand-editing is fully supported: change `canonical = "Bob J."` and the
next `--re-finalize` will surface that everywhere. Adding aliases later
also works: if a future session said "Robbie" and you forgot to mark
it as an alias, just add `"Robbie"` to `aliases` and re-finalize that
session.

`voice_id` bridges a catalog person to the voice-print store (see the
next section). It is set automatically to the person's slug the first
time you enroll their voice (by labeling a session or running
`--learn-voices`); new entries start empty (`""`).

### Automatic voice recognition (voice fingerprinting)

Once you've labeled a person a few times, Jarvis can recognize them by
**how their voice sounds** in new sessions and pre-fill the
`.speakers.toml` for you — no more naming `SPEAKER_XX` every meeting for
recurring participants. This is Roadmap §3.9 Block B, implemented in
[`jarvis/voiceid.py`](jarvis/voiceid.py).

**How it works (independent of backend and device).** Both diarization
backends (`pyannote` on CUDA/CPU and `whisperx` via subprocess) end up
producing the same thing at session close: segments tagged with
`SPEAKER_XX` plus a `<id>.others.wav`. Voice fingerprinting runs *after*
diarization, on that WAV: it embeds each speaker's audio with a small
speaker-embedding model and matches the centroid against a per-person
store. So it doesn't matter whether you're on a GPU box, a Mac, or a
CPU-only PC, nor which diarizer ran. The embedding model defaults to
**CPU** (extraction is cheap and we avoid contending with the diarizer
for VRAM; MPS is flaky on Mac, same caveat as the pyannote backend).

**One-time setup.** The model is `pyannote/embedding` (already part of
`pyannote.audio`, no new install) — the canonical x-vector / SincNet
speaker-embedding model (~2.8% EER on VoxCeleb1 with plain cosine
distance). Accept its terms once on Hugging Face and make sure your
`HF_TOKEN` is exported (the same token diarization uses):

- Accept the model terms: [pyannote/embedding on Hugging Face](https://huggingface.co/pyannote/embedding)
- Create / copy a token: [huggingface.co/settings/tokens](https://huggingface.co/settings/tokens), then `export HF_TOKEN=hf_...`

**Seed the store from data you already have** ("learn from existing
data"):

```bash
# Scan every session that has a <id>.speakers.toml + <id>.others.wav,
# embed each named SPEAKER_XX, and build per-person voice centroids.
./jarvis-cli --learn-voices

# After changing the embedding model (or to start clean), wipe + rebuild:
./jarvis-cli --learn-voices --rebuild
```

The store lives in `~/.config/jarvis/voices/`: a `voices.json` manifest
(model, dim, per-person sample counts) plus one `<slug>.npy` centroid per
person. Centroids are a running mean of unit vectors, so every new
session of a person sharpens their fingerprint.

**What happens in new sessions.** After diarization (live or
`--reprocess-*`), each detected voice is matched against the store:

| Cosine similarity | Action |
|---|---|
| `>= threshold` (default **0.80**) | Name is **auto-written** into `<id>.speakers.toml`, annotated `auto (voiceid 0.83) - verify`. |
| `>= suggest_threshold` (default **0.70**) and `< threshold` | Surfaced as a **prioritized suggestion** in `--label-speakers` (recorded in a `<id>.voiceid.json` sidecar). Not auto-written. |
| below | Stays `SPEAKER_XX` for manual naming. |

The session `.json` always keeps the raw `SPEAKER_XX` as the source of
truth — nothing here is destructive, and you can always fix an auto-match
in `--label-speakers` (which now ranks catalog suggestions by **voice
similarity** when an embedding is available). Auto-recognition turns on
by itself once the store has at least one enrolled person; disable it
with `[diarize.voiceid].enabled = false` or per-run with `--voiceid off`
(or force it on with `--voiceid on`).

**Incremental learning.** Every time you confirm a name in
`--label-speakers`, that session's embedding is folded into the person's
centroid automatically — the system keeps getting better at recognizing
them without any extra step.

**Manage enrollments:**

```bash
# List enrolled voices (person, samples, model). Add --json for scripting.
./jarvis-cli --list-voices

# Remove someone's voice-print (by canonical name, alias, or slug).
./jarvis-cli --forget-voice "Bob"
```

Tuning lives under `[diarize.voiceid]` in `config.toml` (`enabled`,
`model`, `device`, `threshold`, `suggest_threshold`, `hf_token_env`,
`min_speaker_seconds`, `store_dir`) — see `config.example.toml` for the
fully commented block.

### Full reprocess with WhisperX (`--reprocess-whisperx`)

Re-processes an already-recorded session using exactly the **same
pipeline** as the live `--diarize whisperx` flow. The only difference:
it doesn't capture new audio (it uses the WAVs already on disk) and it
makes a defensive backup of the original JSON. The output is
**equivalent** to what you'd have gotten if the original session had run
with `--diarize whisperx` from the start.

Typical cases:

- You ran the session without `--diarize whisperx` and you want
  word-level alignment + integrated diarization (the most common).
- The original diarization failed (missing HF_TOKEN, OOM, etc.) and you
  want to retry it on the WAVs that were saved.
- You're iterating on the speaker hints (`--max-speakers`,
  `--num-speakers`) and you want to try several without re-recording the
  meeting.

```bash
./jarvis-cli --reprocess-whisperx session_20260519_093222 \
    --max-speakers 10 \
    --lang en
```

What it does (step by step):

1. Locates `<session>.mic.wav` and `<session>.others.wav` in the
   `sessions_dir`.
2. Makes a **defensive backup** of the original JSON as
   `<session>.json.bak.<timestamp>` (the source of truth of the live
   segments, in case you want to revert).
3. Runs WhisperX on each WAV using the helper shared with the live flow
   (`run_whisperx_on_session_wavs`):
   - `mic.wav` with `num_speakers=1` → segments tagged `you`, no
     `speaker_id` (not needed; the role already identifies the user).
   - `others.wav` with the `--num-speakers/--min-speakers/--max-speakers`
     hints.
4. Merges the segments by timestamp.
5. Regenerates every output (`.json/.txt/.srt/.md/.metrics.json`).
6. Creates `<session>.speakers.toml` with the detected SPEAKER_XX entries
   (only if it doesn't already exist, so it doesn't overwrite edited
   names).

Differences with the live `--diarize whisperx` flow:

| | Live | Reprocess |
|---|---|---|
| Captures audio | Yes | No (uses existing WAVs) |
| Streaming feedback on screen | Yes | No |
| Final output (md/txt/srt/json) | **Identical** | **Identical** |
| `metrics.json` with VAD + RMS | Yes | No (capture_metrics empty) |
| Backup of previous JSON | No | Yes (`.json.bak.<ts>`) |
| `metadata.reprocessed_at` | Absent | Present |

Expected performance (NVIDIA RTX 4070 GPU):

- 30 min session × 2 WAVs ≈ ~3-5 min total.
- On CPU, multiply by 8-12× (~30-60 min).

Reprocess respects the same flags as the live flow: `--cpu`,
`--cpu-threads`, `--max-speakers`, `--num-speakers`, `--lang`. If you
don't pass `--lang`, it's inferred from the original JSON's
`metadata.language`.

### Pyannote-only reprocess (`--reprocess-pyannote`)

When you already have a good transcript in `<session>.json` but the
**system-audio** side was diarized poorly (or not at all), you can
re-run **only** the pyannote step on `<session>.others.wav` without
paying for a full WhisperX re-transcription.

Typical cases:

- You recorded with `--diarize pyannote` and want to retry with
  different `--num-speakers` / `--max-speakers` hints.
- You recorded with `--diarize noop` and only need diarization on
  `others` (mic stays as role `you`); faster than `--reprocess-whisperx`
  when the text is already acceptable.
- WhisperX is overkill or unavailable, but you still have `others.wav`
  and a JSON with `speaker: "others"` segments.

```bash
./jarvis-cli --reprocess-pyannote session_20260519_093222 --max-speakers 8
```

What it does:

1. Requires `<session>.others.wav` and `<session>.json`.
2. Backs up the JSON (same `.json.bak.<ts>` pattern as WhisperX reprocess).
3. Loads segments from JSON, runs `make_diarizer("pyannote", ...)`, and
   applies new `speaker_id` only on rows with `speaker == "others"`.
4. Regenerates `.json/.txt/.srt/.md/.metrics.json` and refreshes
   `<session>.speakers.toml` **only if missing** (same rule as the other
   reprocess flows).

Mutually exclusive with `--reprocess-whisperx` (pass only one). Respects
`--num-speakers`, `--min-speakers`, `--max-speakers`, and
`--diarize-device` the same way as live `--diarize pyannote`.

### Expected performance

- **NVIDIA (Linux/Windows, e.g. 4070)**: ~50× realtime (10 min of audio
  → ~12 s) on CUDA.
- **Mac Apple Silicon (M1/M2/M3/M4) on CPU**: ~10–20× realtime (10 min
  → ~30–60 s). Conservative default — works out of the box without any
  Mac-specific install.
- **Mac Apple Silicon with `--whisper-backend mlx`** (**recommended on
  Mac**): transcription runs on the M-series GPU via unified memory.
  Several × the CPU speedup on `medium`; combine with
  `--diarize-device mps` to keep diarization on the GPU too. See the
  "Mac M-series and the GPU" section below for installation and the
  full opt-in flow.
- **Mac Apple Silicon with `--diarize-device mps`** (diarization
  acceleration in isolation): ~10× faster than CPU when it works, but
  there's an open bug on M4 + PyTorch 2.8 + pyannote 4.0.4 (the
  versions Jarvis pins in `requirements/base.in`) that crashes during
  embedding extraction ([pytorch/pytorch#181650](https://github.com/pytorch/pytorch/issues/181650)).
  Jarvis automatically enables `PYTORCH_ENABLE_MPS_FALLBACK=1` and
  **retries on CPU** if inference fails halfway — the session finishes
  but loses the speedup.
- **Mac Intel / modern CPU**: ~5–10× realtime (10 min → ~1–2 min).
- On every platform Whisper is unloaded from VRAM before pyannote is
  invoked to avoid OOM.

### Cross-platform compatibility

| Platform | Whisper | pyannote | Notes |
|---|---|---|---|
| Linux + NVIDIA | ✅ cuda + float16 | ✅ cuda | Recommended, ~50× realtime |
| Linux + AMD/Intel iGPU | ⚠️ cpu + int8 | ⚠️ cpu | CTranslate2 doesn't support ROCm |
| **macOS Apple Silicon (M1–M4)** | **✅ mlx** (opt-in) / ⚠️ cpu + int8 default | **⚠️ cpu** default, `mps` opt-in | `--whisper-backend mlx` runs on the GPU (unified memory) |
| macOS Intel | ⚠️ cpu | ⚠️ cpu | No GPU available |
| Windows + NVIDIA | ✅ cuda + float16 | ✅ cuda | Same flow as Linux |

### Mac M-series and the GPU: actual state (2026)

Important if you plan to run this on a MacBook:

- **`faster-whisper` / CTranslate2 still does NOT use the Mac GPU**,
  neither Metal nor MPS. CTranslate2 is CPU-only on Apple Silicon
  (there's an experimental PR
  [#1819](https://github.com/OpenNMT/CTranslate2/pull/1819) but it isn't
  merged). That's why Jarvis ships a **second backend**.
- In practice, `medium` on CPU on an M3/M4 still runs at 3-5× realtime,
  which is **enough to record and transcribe meetings live**. If you
  want to stay on the historical path, use `--cpu --model medium` and
  forget about it.
- **Recommended for Mac (everything on the GPU)**: enable the **`mlx`**
  backend — it runs
  [MLX-Whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper)
  on the M-series GPU via unified memory — and target **MPS** on
  pyannote so both transcription AND diarization stay on the Apple Silicon
  GPU. ``medium`` is the sweet spot for meetings on Mac: quality is
  indistinguishable from ``large-v3`` for conversational audio, and it
  halves the unified-memory footprint so MLX + pyannote MPS fit
  comfortably on a 16 GB Mac:

      uv pip install --python .venv/bin/python mlx-whisper   # macOS only
      ./jarvis-cli --whisper-backend mlx --diarize pyannote \
                   --diarize-device mps --model medium

  Or pin it in `~/.config/jarvis/config.toml` (no flags needed
  thereafter):

      [whisper]
      backend     = "mlx"     # "auto" picks it on macOS when mlx-whisper is installed
      model_size  = "medium"

      [diarize.pyannote]
      device      = "mps"     # transcription and diarization both on the GPU

  Notes:

    - Models come from the `mlx-community` Hugging Face org. Your `--model`
      name (`large-v3`, `medium`, `small`, ...) is mapped automatically to
      the corresponding `mlx-community/whisper-*` repo. You can also pass
      a full HF repo (e.g. `--model mlx-community/whisper-large-v3-turbo`).
    - `--compute-type` and `--cpu-threads` are **ignored** by this backend:
      precision is baked into the chosen MLX repo and inference runs on the GPU.
    - **pyannote on MPS has a known fallback path**: Jarvis sets
      ``PYTORCH_ENABLE_MPS_FALLBACK=1`` automatically and, if inference
      fails halfway on a quirky combo (e.g. M4 + torch 2.8 + pyannote
      4.0.4), retries on CPU without losing the session. If you see the
      ``⚠️  pyannote failed on `mps`...`` line, that's the fallback firing —
      the session still finishes, just slower. Pin
      ``[diarize.pyannote] device = "cpu"`` to skip MPS upfront if it
      keeps failing on your chip.
    - WhisperX still uses faster-whisper internally, so `--diarize whisperx`
      stays on the CPU path on Mac. Use `--diarize pyannote` for the
      Mac-friendly fast path.
    - Heuristics to push pyannote further: pass `--num-speakers N` when
      you know how many people are on the `others` side (skips cluster
      search) or `--max-speakers N` to cap it. Cuts both runtime and the
      ``1 speaker(s) detected`` false-mono case on short recordings.
- **Expected speedup of the recommended combo**: when pyannote works on
  MPS, diarization is roughly **~10× faster than CPU** on M-series, and
  MLX transcribes `medium` at several × realtime on the M4 GPU. Net
  result: near-instant session close on short meetings, and minutes
  instead of tens of minutes on long ones.
- `whisper.cpp + CoreML` would be a third option but is not wired into Jarvis.

> On Mac the installation of `pyannote.audio` is identical
> (`pip install 'pyannote.audio>=3.3,<5'`). The first
> `--diarize pyannote` downloads ~500 MB of models to
> `~/.cache/huggingface/`.

## Advanced diarization with WhisperX (`--diarize whisperx`)

Optional backend that **re-processes the entire session** (mic + others) on
close using [WhisperX](https://github.com/m-bain/whisperX). The live
streaming during recording is only visual feedback; the final output is
always produced by WhisperX over the master WAVs. This guarantees
**equivalent** output between `--diarize whisperx` (live) and
`--reprocess-whisperx <session>` (offline) over the same audio.

Unlike the default pipeline (faster-whisper + pyannote for maximum
overlap), WhisperX:

- Does **word-level forced alignment** with wav2vec2 (sub-100 ms
  timestamps per word).
- Assigns a speaker to each **individual word**, not to the whole
  segment. That avoids the "winner takes all" of the standard pyannote
  backend in cases of overlap or fast turn-taking.
- Produces transcriptions with **fewer spurious repetitions** than
  Whisper (because it uses VAD pre-processing before the batched
  inference).
- Processes **both WAVs** (mic and others): your side with
  `num_speakers=1` (it's you), the other with full diarization. Merged
  by timestamp into a single document.

Example case where the difference shows up:

- **pyannote pipeline (default)**: Whisper produces a segment
  `[10s-15s] "yeah no that's right exactly"` and pyannote sees
  `[10s-12s]=SPEAKER_00`, `[12s-15s]=SPEAKER_01`. By temporal majority
  everything is attributed to SPEAKER_01:
  `SPEAKER_01: "yeah no that's right exactly"`. SPEAKER_00's "yeah no"
  is lost.
- **WhisperX**: the same audio comes out as two separate turns:
  `SPEAKER_00: "yeah no"` + `SPEAKER_01: "that's right exactly"`.

### Trade-offs

| | Default (pyannote) | WhisperX |
|---|---|---|
| Closing cost (CPU) | ~10-30 s | **+~1.5-2× the audio duration** (10 min session → +20 min on CPU) |
| Closing cost (GPU) | ~2 s | ~30 s |
| Mac support (MPS) | Yes, opt-in | No (falls back to CPU) |
| Overlap improvement | Limited | Substantial |
| Transcript quality | Good | Marginally better (fewer repetitions, more natural grouping) |
| Deps | `pyannote.audio` | `whisperx + transformers + torchvision` (all in the same venv) |
| Live feedback | Identical | Identical (the substitution only happens on close) |

### Setup (one-time)

WhisperX is installed automatically by `./scripts/setup.sh` since
2026-05-17. It used to live in an isolated venv (`.venv-whisperx/`); now
everything unifies into `.venv` thanks to the `torch>=2.7,<2.9` pin that
matches the WhisperX 3.8 requirement.

```bash
# If you already ran setup.sh, WhisperX is already installed. Verify:
.venv/bin/python -c "import whisperx; print(whisperx.__version__)"
```

The first `--diarize whisperx` downloads the wav2vec2 alignment model
(~400 MB for English, different models per language) into
`~/.cache/torch/`.

> **Historical note**: until 2026-05-17 WhisperX lived in a separate
> `.venv-whisperx/` because it pinned `torch~=2.8` and Jarvis used
> `torch>=2.10`. By re-pinning Jarvis to torch 2.8 (compatible with
> CTranslate2/faster-whisper and unifiable with WhisperX), we removed
> the duplicated venv and saved ~7 GB.

### Usage

```bash
# Replaces the default pyannote pipeline. Same hint flags.
./jarvis-cli --diarize whisperx --max-speakers 3

# Combinable with CPU-only.
./jarvis-cli --cpu --diarize whisperx --max-speakers 3 --no-mic
```

When the session closes you'll see:

```
🗣️  Diarizing with backend 'whisperx'...
🔁 WhisperX: running re-pass (large-v3, cpu, int8) on session_*.others.wav ...
[whisperx-runner] audio=session_*.others.wav  model=large-v3  device=cpu
[whisperx-runner] audio_duration=324.6s
[whisperx-runner] transcribed in 73.0s (28 raw segs)
[whisperx-runner] aligned in 11.5s (878 words)
[whisperx-runner] diarized in 108.2s
[whisperx-runner] DONE total=192.7s
✓ WhisperX: 324.6s audio in 192.7s (whisper=73.0s align=11.5s diarize=108.2s).
```

If the subprocess fails (venv not created, HF_TOKEN not exported, OOM,
etc.), Jarvis **does NOT abort the session**: it logs a warning and
preserves the outputs of the live pipeline. The whisperx backend is
always an **optional improvement on close**, never a critical path.

### Fine-grained configuration

`[diarize.whisperx]` block in the TOML. The most useful settings:

```toml
[diarize.whisperx]
# If your CPU is tight, use a lighter model just for the re-pass.
model = "medium"

# To align with the diarization model of the standard pyannote backend
# (faster than the default community-1).
diar_model = "pyannote/speaker-diarization-3.1"

# If you have an NVIDIA GPU, this drops the re-pass from minutes to seconds.
device = "cuda"
```

### "Live snappy" auto-tune when WhisperX is active

When `--diarize whisperx` is detected, Jarvis automatically applies a
preset that prioritizes live transcription responsiveness, knowing the
final `.md` will be regenerated by WhisperX with `large-v3` on close. The
preset changes (only if the user has NOT overridden them):

| Field | Default | Auto-tune | Why |
|---|---|---|---|
| `whisper.model_size` | `large-v3` | **`medium`** | 3× faster on GPU; Jaccard 0.953 vs large-v3 (vocab nearly identical). |
| `audio.min_silence_ms` | 700 | **400** | Closes chunks 300 ms faster after pauses. |
| `audio.max_chunk_ms` | 30000 | **10000** | In monologues, show lines every 10 s instead of 30 s. |
| `diarize.whisperx.model` | `auto` (inherits) | **`large-v3`** | Force full quality on the re-pass even if live dropped to medium. |

Typical result: lines on screen **~1 s** after a pause (vs ~3 s with
defaults), while the final `.md` keeps `large-v3` quality thanks to the
re-pass.

**To disable the preset** and keep `large-v3` on live too, just set any
field explicitly in `~/.config/jarvis/config.toml`:

```toml
[whisper]
model_size = "large-v3"   # ← explicit override; auto-tune respects it
```

Or via CLI: `--model large-v3 --diarize whisperx`.

When the preset is applied, Jarvis reports it to stdout at startup:

```
⚡ WhisperX auto-tune: 'live snappy' preset (re-pass on close restores quality).
   • whisper.model_size: large-v3 → medium
   • audio.min_silence_ms: 700 → 400
   • audio.max_chunk_ms: 30000 → 10000
   • diarize.whisperx.model: auto → large-v3 (re-pass full quality)
```

## AI layer — provider-agnostic LLM client (`§5.17`)

Once a session is transcribed and the speakers are mapped, the next phase
is sending the `.md` to an LLM for a summary + decisions + action items +
topics (see §5.18 below). The infrastructure lives in `jarvis/llm/` and is
configured under `[llm]` in `config.toml`.

The MVP is **provider-agnostic by design**: instead of binding to a single
vendor SDK, Jarvis speaks the **OpenAI Chat Completions HTTP protocol**,
which is the de-facto lingua franca of LLM endpoints. The same client
talks to all of these by changing three fields (`base_url`,
`api_key_env`, `model`):

| Provider     | base_url                              | api_key_env          | example model                       |
|--------------|---------------------------------------|----------------------|-------------------------------------|
| OpenRouter   | `https://openrouter.ai/api/v1`        | `OPENROUTER_API_KEY` | `anthropic/claude-sonnet-4.5`       |
| OpenAI       | `https://api.openai.com/v1`           | `OPENAI_API_KEY`     | `gpt-4o`                            |
| Ollama       | `http://localhost:11434/v1`           | `OLLAMA_API_KEY` (any) | `llama3.1:8b`                     |
| vLLM         | `http://localhost:8000/v1`            | (any)                | `meta-llama/Llama-3.1-8B-Instruct`  |
| LM Studio    | `http://localhost:1234/v1`            | (any)                | (whatever you loaded)               |

> **OpenRouter is the default** because it gives you a single API key
> with access to 100+ models (Claude, GPT, Gemini, Llama, Mistral,
> Qwen, DeepSeek, etc.) — perfect for trying different models for the
> §5.18 summarization without juggling provider accounts.
>
> If you want to use your **Claude Pro/Max subscription** directly
> (no API key, no per-token cost), that path is **not currently
> supported** — Anthropic does not expose subscription billing through
> their REST API, only through their official Agent SDK / Claude Code
> CLI. A future `claude_subscription` backend can be plugged into the
> registry if you change your mind (see §7).

### Quick setup (OpenRouter, recommended)

```bash
# 1) Get a key at https://openrouter.ai/keys
export OPENROUTER_API_KEY=sk-or-...

# 2) Smoke test the stack
./jarvis-cli --llm-smoke
# or with a custom prompt:
./jarvis-cli --llm-smoke "What is the capital of France?"
```

Expected output:

```
🧠 LLM smoke test
   provider: openai_compat
   model:    anthropic/claude-sonnet-4.5
   url:      https://openrouter.ai/api/v1
   audit:    /home/<you>/Jarvis_Logs/llm_calls.jsonl
   prompt:   "Say 'hello world' and nothing else."

📝 Response:
   hello world

📊 Stats:
   tokens:    12 in  /  3 out
   latency:   1240 ms
   cost:      $0.000081 USD
   stop:      stop
   actual model: anthropic/claude-sonnet-4.5
```

`❌ Auth: No API key found in $OPENROUTER_API_KEY` → export the key first.
`❌ Config: Model 'foo/bar' not found` → check the model name on the provider.
`⚠️  Transport: ...` → the server is unreachable; check `base_url` / network.

### Switching to OpenAI directly

Add to `~/.config/jarvis/config.toml`:

```toml
[llm.openai_compat]
base_url    = "https://api.openai.com/v1"
api_key_env = "OPENAI_API_KEY"
model       = "gpt-4o"
```

And `export OPENAI_API_KEY=sk-...`.

### Switching to Ollama (local, free, offline)

```bash
ollama pull llama3.1:8b
ollama serve &
export OLLAMA_API_KEY=local   # any value; Ollama does not validate it
```

```toml
[llm.openai_compat]
base_url    = "http://localhost:11434/v1"
api_key_env = "OLLAMA_API_KEY"
model       = "llama3.1:8b"
```

For local URLs (`localhost` / `127.0.0.1`), the missing-key check is
silently bypassed: the client uses the stub `"local"` when the env var
is unset, because Ollama / vLLM / LM Studio do not validate it.

### Presets (`--llm-preset NAME`)

Editing the TOML for each model is tedious when you're comparing options.
The `--llm-preset` flag applies a named bundle of overrides on top of the
config, just for that run. List all available presets with:

```bash
./jarvis-cli --list-llm-presets
```

Built-in (16, abbreviated):

| Preset | Model | Why use it |
|---|---|---|
| `openrouter-claude` | `anthropic/claude-sonnet-4.5` | best balance, default |
| `openrouter-claude-haiku` | `anthropic/claude-3.5-haiku` | cheap & fast Claude |
| `openrouter-gpt` | `openai/gpt-4o` | GPT-4o via OpenRouter |
| `openrouter-gpt-mini` | `openai/gpt-4o-mini` | cheap GPT |
| `openrouter-gemini` | `google/gemini-2.5-pro` | Gemini Pro via OpenRouter |
| `openrouter-gemini-flash` | `google/gemini-2.5-flash` | cheap & fast Gemini |
| `openrouter-llama` | `meta-llama/llama-3.3-70b-instruct` | open-weight, hosted |
| `openrouter-deepseek` | `deepseek/deepseek-chat` | cheap, strong reasoning |
| `openai` | `gpt-4o` | OpenAI direct (no markup) |
| `openai-mini` | `gpt-4o-mini` | OpenAI direct, cheap |
| `gemini` | `gemini-2.5-pro` | Google AI Studio direct |
| `gemini-flash` | `gemini-2.5-flash` | **free tier**: 60 req/min |
| `ollama` | `llama3.1:8b` | local, no cost, offline |
| `ollama-qwen` | `qwen2.5:14b` | local, stronger if you have RAM |
| `lmstudio` | (whatever you loaded) | local via LM Studio |
| `vllm` | `meta-llama/Llama-3.1-8B-Instruct` | local via vLLM |

Examples:

```bash
# Try Gemini Flash (free tier) once, without changing the config
./jarvis-cli --llm-preset gemini-flash --llm-smoke "Tell me a joke"

# Compare two models on the same prompt
./jarvis-cli --llm-preset openrouter-claude    --llm-smoke "Summarize TCP/IP"
./jarvis-cli --llm-preset openrouter-deepseek  --llm-smoke "Summarize TCP/IP"

# Use a local Ollama model when you're offline
./jarvis-cli --llm-preset ollama --llm-smoke
```

#### Custom presets

Define your own under `[llm.presets.<name>]` in
`~/.config/jarvis/config.toml`. A custom preset with the same name as a
built-in **shadows it** (yours wins):

```toml
[llm.presets.my-jarvis]
description = "OpenRouter Sonnet with my fork attribution"
base_url    = "https://openrouter.ai/api/v1"
api_key_env = "OPENROUTER_API_KEY"
model       = "anthropic/claude-sonnet-4.5"
extra_headers = { "HTTP-Referer" = "https://github.com/me/fork", "X-Title" = "Jarvis (fork)" }

[llm.presets.corp]
description = "Internal LLM proxy in front of Azure OpenAI"
base_url    = "https://llm-proxy.internal.example.com/v1"
api_key_env = "CORP_LLM_TOKEN"
model       = "gpt-4o"
```

Then:

```bash
./jarvis-cli --llm-preset my-jarvis --llm-smoke
./jarvis-cli --llm-preset corp --llm-smoke
```

### Audit log

Every LLM call appends a single JSON line to
`~/Jarvis_Logs/llm_calls.jsonl` (path is configurable). Inspect with `jq`:

```bash
# Last 5 calls
tail -n 5 ~/Jarvis_Logs/llm_calls.jsonl | jq '{ts, model, input_tokens, output_tokens, cost_usd, latency_ms}'

# Total cost so far (only providers that report cost — OpenRouter does;
# OpenAI direct does not)
jq -s 'map(select(.cost_usd) | .cost_usd) | add' ~/Jarvis_Logs/llm_calls.jsonl
```

We only log token counts, cost, latency and prompt/response **sizes** —
not the prompt or response content itself. The full structured audit
(with sanitization + retention policies) lives in §5.23 of the roadmap.

### Programmatic usage

Callers stay provider-agnostic — they only see the `LLMClient` ABC:

```python
from jarvis.config import Config
from jarvis.configfile import load_config_file, apply_config_data
from jarvis.llm import make_client

cfg = Config()
apply_config_data(cfg, load_config_file()[0])

client = make_client(cfg)
response = client.complete(
    "Summarize this meeting transcript:\n\n" + open("session.md").read(),
    system="You are a meeting note-taker. Be concise and factual.",
    max_tokens=4096,
)
print(response.text)
```

The `MockLLMClient` (in `jarvis.llm.mock`) lets you script deterministic
responses for prompt iteration without hitting any provider.

### Adding a new provider

The registry lives in `jarvis/llm/__init__.py`:

```python
def _build_my_provider(cfg):
    from .my_provider import MyProviderClient
    return MyProviderClient(...)

_REGISTRY["my_provider"] = _build_my_provider
```

Plus a sub-config dataclass in `jarvis/config.py`, a schema in
`jarvis/configfile.py`, and the new provider becomes selectable via
`[llm] provider = "my_provider"`. No caller needs to be touched.

## Post-session summarization (`§5.18`)

Once a session finishes recording and transcribing, Jarvis sends the
`.md` transcript to the configured LLM and produces six new files in
the same session folder:

| File | Content |
|---|---|
| `<session>.summary.md` | Flowing narrative (200-400 words) in the same language as the transcript |
| `<session>.decisions.json` | `[{id, text, owner, context, source_ts}]` |
| `<session>.action_items.json` | `[{id, task, assignee, due, source_ts, source_speaker}]` |
| `<session>.topics.json` | List of 3-5 short topic strings (`["AWS migration", "Q3 roadmap", …]`) — used by the Obsidian exporter to build `Topics/<name>.md` nodes |
| `<session>.architecture.md` | Architecture-focused brief (topics, risks/trade-offs, decisions, open questions, tasks). Written only when the meeting has architecture-relevant content. See `[summarize.architecture]` |
| `<session>.architecture.json` | `{architecture_topics, architecture_decisions, architecture_tasks, risks, open_questions}` — each item tagged `evidence: explicit\|inferred` |
| `<session>.summary.metrics.json` | `{provider, model, tokens, cost, latency, retries, schema_errors, ...}` (combined summary + architecture pass) |
| `<session>.summary.hash` | sha256 of the transcript (for idempotency) |

> The architecture pass is a **second LLM call** that runs after the summary
> (enabled by default via `[summarize.architecture]`). It is best-effort — a
> failure or "no architecture content" never blocks the primary summary. It
> roughly doubles the tokens of a summarize run. Backfill older sessions with
> `./jarvis-cli --architecture <id>` or `--architecture-all` without touching
> their existing summaries.

### Trigger modes (default: manual)

By **default the pipeline is OFF** at session close. The recommended
workflow is:

```
record → label speakers → re-finalize → summarize
```

so the LLM sees real names (`Alice`, `Bob`) instead of `SPEAKER_01` /
`SPEAKER_02` from the diarizer — which makes
`decisions.json` / `action_items.json` actually useful (you get
`"owner": "Alice"` instead of `"owner": "SPEAKER_01"`).

Right after a normal recording ends, Jarvis prints exactly the 3
commands you need next:

```
➡️  Next steps (manual):
   1) Label speakers (interactive, recommended):
        ./jarvis-cli --label-speakers session_20260519_103000
   2) Regenerate transcript with real names:
        ./jarvis-cli --re-finalize session_20260519_103000
   3) Run AI summary (decisions + action items):
        ./jarvis-cli --summarize session_20260519_103000
```

#### Auto-trigger (opt-in)

If you don't care about per-speaker attribution (monologues, dictation,
quick test recordings) or you'd rather summarize first and re-summarize
later, you can enable auto:

- **Globally**, in `~/.config/jarvis/config.toml`:
  ```toml
  [summarize]
  auto = true
  ```
- **For one recording only**, pass `--auto-summarize` on the command:
  ```bash
  ./jarvis-cli --diarize whisperx --auto-summarize
  ```
- **Inverse**: disable auto for one run when it's globally enabled:
  ```bash
  ./jarvis-cli --diarize whisperx --no-summarize
  ```

> **Note**: `--summarize <id>` is a standalone command (it does NOT
> record — it takes an existing session ID and runs the pipeline). For
> opt-in DURING a recording, use `--auto-summarize`.

If the LLM call fails for any reason (no credentials, rate limit,
transport error, schema retries exhausted), Jarvis logs a warning with
the recovery command and exits cleanly. Your transcript and `.wav`s are
always preserved.

### Manual mode

Run on an existing session at any time:

```bash
# Skips if the transcript hasn't changed since last run
./jarvis-cli --summarize session_20260519_093222

# Force a fresh call even if the hash matches
./jarvis-cli --re-summarize session_20260519_093222

# Try a different model just for this run
./jarvis-cli --re-summarize session_20260519_093222 --llm-preset gemini-flash
```

### Output language

By default, the summary and JSON values are produced in the **same
language as the transcript** (detected from `metadata.language`). You can
force a different language in config:

```toml
[summarize]
language = "en"   # or "es", "fr", "Japanese", "formal English", ...
```

### Idempotency

Each successful run stores `sha256(transcript.md)` in
`<session>.summary.hash`. The next call compares — if it matches, the
pipeline skips and prints:

```
⏭️  Summary up-to-date for session_20260519_093222 (transcript hash matches).
   Use --re-summarize to force.
```

This is useful after `--re-finalize` (speaker name changes alter the
transcript, so the hash changes, so the next run re-summarizes
automatically). To force a fresh call without editing the transcript,
use `--re-summarize`.

### Size guardrail

If the transcript estimated tokens (`len(transcript) / 4`) exceed
`[llm].max_input_tokens` (default 180,000), the pipeline aborts with a
clear error pointing to the future map-reduce pipeline (§7.2). It does
NOT silently fall back. Typical 4-6 h meetings (≈60-90K tokens) fit
comfortably.

### Schema validation + retry

The LLM is asked to return a strict format: narrative summary, then the
literal separator `---JSON---` on its own line, then a JSON object.
Jarvis validates the JSON with `pydantic`; on schema failure it retries
up to `max_retries` times (default 2), each retry feeding the previous
error back to the model asking for correction. After
`max_retries + 1` failed attempts, the pipeline raises
`SummarySchemaError`.

### Inspecting outputs

```bash
ls -la ~/Jarvis_Logs/sessions/session_20260519_093222/
# session_20260519_093222.md
# session_20260519_093222.summary.md
# session_20260519_093222.decisions.json
# session_20260519_093222.action_items.json
# session_20260519_093222.topics.json
# session_20260519_093222.summary.metrics.json
# session_20260519_093222.summary.hash

cat ~/Jarvis_Logs/sessions/session_20260519_093222/session_20260519_093222.summary.md

jq '.[] | {task, assignee, due}' ~/Jarvis_Logs/sessions/session_20260519_093222/session_20260519_093222.action_items.json
```

### Programmatic use

```python
from jarvis.config import Config
from jarvis.configfile import load_config_file, apply_config_data
from jarvis.pipelines.summarize import summarize_session

cfg = Config()
apply_config_data(cfg, load_config_file()[0])

# Use any pre-built LLMClient (handy with MockLLMClient for prompt iteration)
result = summarize_session(cfg, "session_20260519_093222")
if result:
    print(result.summary_md)
    for d in result.decisions:
        print(f"  • DECISION: {d['text']} ({d['owner']})")
    for a in result.action_items:
        print(f"  • ACTION:   {a['task']} → {a['assignee']} (due {a['due']})")
```

## Obsidian export (`--export-obsidian`)

For users who already live in [Obsidian](https://obsidian.md/) and want
each meeting available as a properly-linked note in their vault.
Jarvis writes a self-contained markdown file per session, plus
auto-maintained per-person and per-day index notes that surface in
Obsidian's graph view.

The export is **strictly read-from-Jarvis, write-to-vault**: nothing
under `~/Jarvis_Logs` is ever modified, so you can run it as many
times as you want without risk.

### Usage

```bash
./jarvis-cli --export-obsidian <session_id>
./jarvis-cli --export-obsidian <session_id> --vault ~/scratch_vault   # one-off override
```

For the first export — or when you want to backfill the whole backlog
into a fresh vault — use the batch mode. It reuses the same flags
that `--list-sessions` uses for date scoping:

```bash
./jarvis-cli --export-obsidian-all                          # every session
./jarvis-cli --export-obsidian-all --since 2026-05-01       # date range
./jarvis-cli --export-obsidian-all --since 2026-05-01 --until 2026-05-21
./jarvis-cli --export-obsidian-all --limit 5                # only the 5 most recent
./jarvis-cli --export-obsidian-all --vault ~/scratch_vault  # write to a scratch vault
```

The batch driver walks the filesystem **once** to build the
cross-session people/daily index, so exporting 200 sessions costs
about the same as the first 5. Per-session failures are collected and
reported at the end (and exit code 3) without stopping the rest of the
run.

Configure the default vault path in `~/.config/jarvis/config.toml`:

```toml
[export.obsidian]
enabled           = true                # master switch (default: false)
vault_path        = "~/obsidian_vault"  # absolute or ~-prefixed
subfolder         = "Jarvis"            # parent under the vault root; "" → write at vault root
meetings_subdir   = "Meetings"          # one .md per session, all in here
people_subdir     = "People"            # one .md per canonical person from people.toml
daily_subdir      = "Daily"             # one .md per date (YYYY-MM-DD.md)
topics_subdir     = "Topics"            # set to "" to skip per-topic notes
transcript_mode   = "collapsed"         # "collapsed" | "full" | "summary_only" | "none"
auto_on_summarize = false               # see "Auto-export on summarize" below
```

The four `*_subdir` knobs let you reshape the vault layout to taste —
e.g. set `meetings_subdir = "Records/Meetings"` to nest them deeper,
or empty out `topics_subdir` to keep topics in the meeting frontmatter
only (no standalone topic nodes). `subfolder` wraps all of them; if
you set `subfolder = ""` the four directories land directly at the
vault root.

### Auto-export on summarize

Flip `auto_on_summarize = true` and every successful `--summarize`
(and `--re-summarize`) automatically writes the just-summarized
session into the vault before returning. The vault is exactly what
you'd get from running `--export-obsidian <id>` manually, so people
and daily notes refresh on each pass.

```toml
[export.obsidian]
enabled           = true
vault_path        = "~/obsidian_vault"
auto_on_summarize = true
```

Failures here NEVER fail the summarize — the summary is already on
disk and that's what matters. You'll see a single warning line if
something goes wrong, with the exact recovery command:

```
⚠️  Obsidian export failed for session_20260521_140028: <reason>
   Summary is saved. Retry with `./jarvis-cli --export-obsidian session_20260521_140028`.
```

### Layout produced

```
<vault>/Jarvis/
├── Meetings/
│   └── 2026-05-21 Benny catchup - order modifications.md
├── People/
│   └── Benny.md           ← refreshed automatically on every export
├── Topics/
│   └── AWS migration.md   ← refreshed automatically on every export
└── Daily/
    └── 2026-05-21.md      ← refreshed automatically on every export
```

The meeting note carries YAML frontmatter (date, duration,
participants, **topics**, source_app, session_id), a summary callout,
an inline `**Topics:**` line of wikilinks just under the summary, a
participants list with `[[wikilinks]]`, decisions, action items in
[Obsidian Tasks](https://publish.obsidian.md/tasks/) syntax,
bookmarks with `^bkN` block anchors (so you can deep-link a moment
from elsewhere in the vault: `[[2026-05-21 Benny catchup#^bk1]]`),
and the transcript embedded according to `transcript_mode` (folded
`> [!example]-` callout by default).

**Person names inside free-form text are auto-wikilinked.** Anywhere
a decision, action item, or bookmark mentions someone the catalog
knows — even if they weren't in *this* meeting — the exporter rewrites
the mention as `[[Canonical Name]]`. So "Add a comment to Benny" inside
an action item becomes `Add a comment to [[Benny]]`, and the same
text inside the daily note's "Your action items today" bucket links
too. Matching is case-insensitive, word-boundary-aware (no `Bob`
match inside `Benny`), and longest-match-wins (`Mary Ann Smith` links
as one node, not three). Mentions already inside `[[…]]` are left
alone, so re-running the export is idempotent.

### Daily stats — at-a-glance day review

Each `Daily/<YYYY-MM-DD>.md` carries a second managed block named
`stats` that aggregates every meeting of that day. The block is
refreshed atomically alongside the `meetings` list on every export:

```markdown
<!-- jarvis:managed:start:stats -->
## Stats

- **Total meeting time:** 01:35:22 (3 meetings)
- **Unique people:** 8 — [[Abdelkarim Ottmar]], [[Anton]], [[Benny]], ...
- **Decisions:** 10 made
- **Action items:** 26 total (3 assigned to you)
- **Top topics:** [[Topics/NetSuite Integration|NetSuite Integration]] (3) · ...

### Talk time per person

_Cumulative talk time across the day's meetings — actual minutes spoken, not meeting attendance._

- [[Abdelkarim Ottmar]] — 00:53:37
- [[Benny]] — 00:41:44
- ...

### Your action items today

- Finalize the design portion for everything related to timestamps... — in [[2026-05-21 Benny catchup - order modifications]]
- ...
<!-- jarvis:managed:end:stats -->
```

The "Talk time per person" bucket is built by joining the per-session
diarization output (`speakers[*].talk_time_s` from `<session>.json`)
with the `<session>.speakers.toml` mapping, then canonicalizing each
label through `people.toml`. So if the same person appears under
different aliases ("Bob" in one session, "Benny" in another), their
talk time merges into a single bucket. Speakers without a `.toml`
label (raw `SPEAKER_03`) are silently skipped — naming them in a
daily review is noise. The recorder (`role = "self"`) is never
listed: you always talk the most, so including yourself would bury
everyone else's signal.

The "Your action items today" bucket lists every action whose
`assignee` resolves to `you` (case-insensitive) and links back to the
source meeting note so checking it off Obsidian-Tasks-style happens
there (the Daily block refreshes on every export, so checkbox state
in the Daily itself wouldn't survive). Person names mentioned inside
the task text are auto-wikilinked the same way as in the source
meeting note — "Add a comment to Benny" becomes
"Add a comment to [[Benny]]" here too.

### Topics — auto-extracted from each meeting

When you `--summarize` a session, the LLM extracts 3-5 short topic
labels (noun phrases like `AWS migration`, `Q3 roadmap`,
`Intake process`) and writes them into `<session>.topics.json`. The
exporter then:

1. Adds a `topics: [...]` array to the meeting note frontmatter.
2. Inserts a `**Topics:** [[Topics/AWS migration|AWS migration]] · ...`
   line just below the summary callout, where it's instantly scannable.
3. Upserts one `Topics/<Topic>.md` note per topic with a managed
   block listing **every** meeting that touched it across your
   whole backlog. The graph view ends up showing the actual threads
   of work — months of "AWS migration" meetings as a single node
   you can click to see all the touchpoints.

To keep topics stable across sessions (so "AWS migration" and
"Migration to AWS" don't fork into two separate nodes), the summarize
prompt is fed the list of existing topic note filenames from your
vault and instructed to re-use them verbatim when applicable. Topics
are kept in English on purpose so cross-language meetings about the
same theme converge to the same node.

Disable topic notes (but keep frontmatter + inline links) by setting
`topics_subdir = ""` in `[export.obsidian]`. Backfill existing
sessions by running `./jarvis-cli --re-summarize <session_id>`
(needed for any session summarized before this feature shipped).

### Managed sections — you can write freely around them

`People/<name>.md` and `Daily/<date>.md` use HTML comment markers to
mark the auto-generated regions:

```markdown
<!-- jarvis:managed:start:meetings -->
## Meetings

- [[2026-05-21 Benny catchup - order modifications]] — 11 min — 2026-05-21
- [[2026-05-19 Daily Ops working session]] — 58 min — 2026-05-19
<!-- jarvis:managed:end:meetings -->

<!-- Add your own notes below — Jarvis only refreshes content between the `jarvis:managed:*` markers above. -->

## My private notes about Benny
- Lives in Portugal
- Prefers async over calls
```

Jarvis only ever rewrites what is **between** those markers; anything
outside them is left byte-for-byte intact. Feel free to add headings,
embed images, drop pictures, journal — the next `--export-obsidian`
will refresh the meeting list without touching your context.

If you accidentally delete the markers, Jarvis re-appends a fresh
managed block at the end of the file on the next export (your prior
content is preserved).

### Cross-session person identity

Wikilinks use the **canonical** name from `~/.config/jarvis/people.toml`,
so if you labeled the same person as "Bob" in one session and
"Robert" in another, both meetings link to a single `[[Bob]]` node
in the graph. Run `./jarvis-cli --list-people` to inspect the catalog
and `--recompute-people` after a bulk relabel.

The recorder themselves (the `you` pseudo-speaker) is rendered as
bold **You** in the body and is intentionally NOT wikilinked or
written as a `People/You.md` — you are not a node in your own graph.

## Cross-session Q&A — RAG with LEANN (`§5.19`)

Once you have a handful of summarized sessions, you can ask
**questions across all of them** instead of grepping through markdown
files. Jarvis ships with a [LEANN](https://github.com/yichuan-w/LEANN)-backed
semantic index that lives at `~/Jarvis_Logs/rag/<index_name>.leann*`.

### The 30-second mental model

```
                 ┌── summary.md ───────────┐
                 │     1 chunk             │
session #1  ─────┼── decisions.json ───────┤
                 │     1 chunk per item    │
                 │── action_items.json ────┤
                 │     1 chunk per item    │
                 └── transcript.md ────────┘
                       N speaker-grouped chunks
                                │
                                ▼  (embedded with multilingual-e5-large)
                       ┌────────────────────┐
                       │  HNSW index        │
                       │  ~/Jarvis_Logs/rag │
                       └────────────────────┘
                                ▲
session #2 / #3 / …  ───────────┤  appended incrementally at the
                                │  end of every `--summarize` call
```

At query time:

```
your question ─┐
               ▼
       LEANN top-K chunks ──► LLM (any preset) ──► answer + citations
```

### Day-to-day commands

```bash
# Cross-meeting Q&A (the flag you'll use 99% of the time):
./jarvis-cli --ask "what did we decide about the rollout?"

# Choose a model on the fly (uses the LLM preset system, §5.17):
./jarvis-cli --ask "summarize what Bob said about CI this month" \
             --llm-preset gemini-flash

# Retrieval only, no LLM (cheap, useful to validate before paying):
./jarvis-cli --search "rollout decision" --k 10

# Force a clean rebuild of the index from every session on disk:
./jarvis-cli --reindex --rebuild

# Cheap incremental scan (skips chunks already indexed):
./jarvis-cli --reindex
```

### Natural language → automatic filters (the LLM query planner)

The whole point of `--ask` is that you should be able to talk to it
the way you'd talk to a colleague. So before hitting LEANN, Jarvis
makes one cheap LLM call that reads your question and decides which
filters to apply.

```bash
# These two are equivalent — the planner infers
# `type=decision` and `since=today` from the verb + temporal hint:
./jarvis-cli --ask "qué decidimos hoy?"
./jarvis-cli --ask "qué decidimos" --type decision --since $(date +%F)

# Per-person, per-date queries:
./jarvis-cli --ask "qué dijo Benny ayer?"            # planner sets person + since
./jarvis-cli --ask "resumen de lo que dijo Alice el lunes"
./jarvis-cli --ask "what did Bob commit to this week"

# Other shapes:
./jarvis-cli --ask "list this week's action items"
./jarvis-cli --ask "what was the rollout decision yesterday?"
./jarvis-cli --ask "summarize the meeting with Bob"
```

The planner extracts:

- **type**: "decisions" / "action items" / "summary" / "recap" → maps
  to the matching `type` filter.
- **dates**: "today" / "yesterday" / "this week" / "el lunes" / etc.
  → resolves to ISO `since` / `until` against the current date.
- **person**: "qué dijo Bob" / "what Alice decided" → resolved to the
  canonical name (matched against the people known to the index from
  past sessions). Internally this becomes a virtual `_person` filter
  that matches `speaker` (transcripts), `assignee` (action items),
  `owner` (decisions), or as a substring in the chunk body — so it
  works for every chunk type.
- **session**: when you name a meeting by time, topic, or attendee
  and one indexed session matches, it gets pinned.
- **rewritten query**: temporal/type/person words are stripped from
  the query that goes to the embedding model, so semantics stay
  clean.

If the planner over-narrows (e.g. it thought you meant "yesterday"
but there are no sessions yesterday), retrieval falls back to an
unfiltered search so you still get *some* answer.

Inspect or disable it any time:

```bash
# Show the planner's reasoning + applied filters above the answer:
./jarvis-cli --ask "qué decidimos hoy?" --show-plan

# Skip the planner entirely (deterministic, ~150 ms faster):
./jarvis-cli --ask "qué decidimos" --no-plan --type decision
```

Explicit CLI filters (`--type`, `--since`, `--until`, `--session`)
ALWAYS win over what the planner suggested — they're a deterministic
escape hatch. Tune the defaults in `[rag] auto_plan` /
`[rag] plan_fallback_unfiltered`.

### Wide mode — full transcripts when chunks aren't enough

Chunked retrieval is great when the question has a clear semantic
anchor ("the rollout decision", "what Bob committed to"). It struggles
on **generic / synthetic questions** ("resumime todo lo de hoy", "qué
pasó esta semana") because cosine similarity surfaces shallow snippets.
For those cases, Jarvis can feed the LLM the FULL transcript(s) of the
session(s) you're asking about:

```bash
# Force wide mode for one call:
./jarvis-cli --ask "resumime todo lo de hoy con detalle" --wide
./jarvis-cli --ask "qué se habló esta semana" --wide --since 2026-05-13
./jarvis-cli --ask "lo que dijo Bob" --wide --speaker Bob
```

The same loader **also fires automatically** when normal chunked
retrieval — even after dropping all filters — returned zero chunks.
Rather than reply *"no encontré nada"*, Jarvis loads the most
plausible session(s) so the LLM can read them and give a real answer.
The CLI prints a `📜 Wide mode auto-fallback ...` banner when this
happens so you know why your token bill grew. Disable with
`[rag] wide_fallback = false`.

How wide mode selects sessions:

| If you passed... | Sessions loaded |
|---|---|
| `--session <id>` | Just that one session (always exactly one). |
| `--since X --until Y` | Sessions whose ISO date is in `[X, Y]`. |
| `--speaker NAME` | Sessions whose transcript contains NAME (substring, case-insensitive). |
| Nothing | The N most-recent sessions on disk. |

These are ANDed when combined. Defaults: max 5 sessions, max 200k
characters total (~50k tokens), max 80k characters per session
(~20k tokens). Tune via `[rag] wide_max_sessions`, `wide_max_chars`,
`wide_max_chars_per_session`.

When a transcript gets truncated to honor the budget, the prompt
includes a `[NOTE: transcript truncated ...]` marker so the LLM can
honestly say "I don't have the last 20 minutes" instead of
hallucinating.

### Automatic indexing

You don't need to run `--reindex` after every session — the
`--summarize` pipeline calls `rag.add_session()` inline at the end
(typically adds 5-15 chunks in 2-5 s). If the indexing step fails for
any reason (missing dep, corrupt index), Jarvis prints a warning and
keeps the summary; you can recover with `--reindex --rebuild`.

To turn this off entirely (e.g. for one-off recordings you won't query
later), set:

```toml
[rag]
enabled = false
```

### Where things live

| File | Content |
|------|---------|
| `<log_dir>/rag/<index_name>.leann` | The graph index (binary) |
| `<log_dir>/rag/<index_name>.leann.meta.json` | Config snapshot (model, backend, dims) |
| `<log_dir>/rag/<index_name>.leann.passages.jsonl` | Source text + metadata for every chunk |
| `<log_dir>/rag/<index_name>.leann.passages.idx` | Fast offset map (pickle) |

Default `<log_dir>` is `~/Jarvis_Logs` (override via
`[paths] log_dir = "..."` or `cfg.paths.log_dir`).

### Design choices and trade-offs

Three deliberate decisions are worth knowing about, because they
explain odd-looking knobs:

1. **No background process.** The searcher runs with `use_daemon=False`
   and the index stores embeddings directly (`is_recompute=False`).
   Result: zero residual ZMQ daemons after each query. Trade-off:
   the index uses ~200 MB more disk per 1000 sessions and the very
   first call after a fresh start pays a ~3-5 s cold start to load the
   embedding model. We accepted both because the project's hard
   requirement is "nothing running in the background".
2. **HNSW non-compact backend.** This is what enables append-only
   `update_index()` calls so a single new session does NOT trigger a
   full re-embed. The CSR-compact mode would save another ~30% disk
   but forbids in-place updates.
3. **Single multilingual index.** One index for everything, with a
   `type` metadata field (`summary` / `decision` / `action_item` /
   `transcript`). The embedding model is
   `intfloat/multilingual-e5-large` (1024 dims, ~2 GB on first
   download); it handles Spanish + English + 100 other languages in
   the same vector space, so a Spanish query can retrieve relevant
   chunks from an English meeting.

### Full `[rag]` config reference

Most of the knobs above were mentioned in context; this is the
exhaustive list (also documented inline in `config.example.toml`).
Every value below is the default — leave the key commented out to
inherit it.

| Key | Default | What it does |
|---|---|---|
| `enabled` | `true` | Master switch. Off → summarize skips indexing; `--ask` / `--search` / `--reindex` exit with a clear error. |
| `index_name` | `"meetings"` | Name (and filename) of the LEANN index under `<log_dir>/rag/`. Multi-index support exists but the MVP uses one. |
| `embedding_model` | `"intfloat/multilingual-e5-large"` | Sentence-transformer used to embed chunks. Changing it requires `--reindex --rebuild` (vectors are incompatible across models). |
| `graph_degree` | `32` | HNSW graph degree. Bump for >100k chunks. |
| `complexity` | `64` | HNSW build complexity. Higher = better recall, slower build. |
| `max_chunk_chars` | `1800` | Hard cap per chunk (~450 tokens at 4 chars/token). |
| `chunk_overlap_chars` | `150` | Sliding-window overlap between chunks to avoid context cliffs. |
| `top_k` | `12` | Default chunks fetched per `--ask` / `--search`. Override per-call with `--top-k N`. |
| `context_format` | `"metadata"` | What metadata travels with each chunk to the LLM. `"metadata"` inlines session_id + date + speakers (~+30 tokens/chunk, lets the LLM cite); `"plain"` sends just the text. |
| `ask_system_prompt` | `""` | Override for the `--ask` system prompt. Empty = built-in default in `jarvis.pipelines.ask`. |
| `auto_plan` | `true` | Use the LLM query planner to infer filters before searching. `--no-plan` opts out per-call. |
| `planner_system_prompt` | `""` | Override for the planner system prompt. Empty = built-in default in `jarvis.pipelines.query_planner`. |
| `plan_fallback_unfiltered` | `true` | When planned filters return 0 chunks, retry without filters before giving up. `--no-fallback` opts out per-call. |
| `wide_fallback` | `true` | When even unfiltered chunked retrieval finds nothing, load full session transcripts and let the LLM read them. `--wide` forces this mode. |
| `wide_max_sessions` | `5` | Max sessions loaded in one wide call. Recent first. |
| `wide_max_chars` | `200_000` | Cumulative character ceiling across all loaded transcripts (~50k tokens). |
| `wide_max_chars_per_session` | `80_000` | Per-session ceiling so one 6-hour standup can't monopolize the budget (~20k tokens). |

### Citing sources

When `--ask` runs, every retrieved chunk gets a one-line header that
the LLM is instructed to cite inline:

```
[#2 | type=decision | session_20260519_093222 | 2026-05-19 | speaker=Alice]
```

So an answer ends up looking like:

> The team chose a three-phase rollout
> [#2 | session_20260519_093222 | 2026-05-19], with Bob owning the
> feature flags by Friday [#3 | session_20260519_093222 | 2026-05-19].

Set `[rag] context_format = "plain"` to suppress the headers (saves
~30 tokens per chunk, in exchange for ungrounded answers).

### MCP / Cursor / Goose integration

LEANN ships with a [`leann_mcp`](https://github.com/yichuan-w/LEANN/tree/main/packages/leann-mcp)
server that exposes the same index to any MCP-compatible client
(Cursor, Claude Desktop, Cline). Jarvis does **not** wire this up by
default — it would mean a background process the user explicitly
asked to avoid. If you want it, you can opt in manually:

```jsonc
// ~/.cursor/mcp.json
{
  "mcpServers": {
    "jarvis-meetings": {
      "command": "leann",
      "args": ["mcp", "serve", "meetings"]
    }
  }
}
```

The roadmap (§5.21) plans to integrate this through Goose so the agent
runs on demand instead of permanently.

### Programmatic use

```python
from jarvis.config import Config
from jarvis.configfile import apply_config_data, load_config_file
from jarvis.pipelines.ask import ask
from jarvis.rag import search

cfg = Config()
config_data, _ = load_config_file()
apply_config_data(cfg, config_data)

# Retrieval only:
chunks = search(cfg, "what did we decide about the rollout", top_k=5)
for ch in chunks:
    print(f"{ch.score:.3f}  {ch.metadata.get('session_id')}: {ch.text[:80]}…")

# Full RAG → LLM → answer:
result = ask(cfg, "summarize what Bob said about CI this month")
print(result.answer)
print("Sources:", result.sources)
print("Metrics:", result.metrics)
```

## Configuration

Jarvis optionally reads `~/.config/jarvis/config.toml` (on Linux/macOS;
`%APPDATA%/jarvis/config.toml` on Windows). Anything not in there uses
the code's defaults. CLI flags always win over the file.

### Start from the example

The `config.example.toml` file (at the repo root) lists **every**
available field with its defaults and comments. Use it as a reference. To
create your own:

```bash
cp config.example.toml ~/.config/jarvis/config.toml
$EDITOR ~/.config/jarvis/config.toml
```

Or let Jarvis generate a briefer template for you:

```bash
./jarvis-cli --init-config       # creates ~/.config/jarvis/config.toml
./jarvis-cli --init-config --force   # overwrites if it already exists
```

And to use a TOML outside the canonical location:

```bash
./jarvis-cli --config /path/to/my-config.toml
```

When Jarvis loads a file it confirms it on startup with
`📄 Config: …`. If there are unknown keys or invalid types, it reports
them as `⚠️ Config: …` and keeps running with the defaults.

### What you almost always want to tweak

```toml
[whisper]
language = "es"               # or "en", or "auto"
proper_nouns = [
  "Jacobo",                   # names of your recurring team / clients
  # "María",
  # "BIZSYS",                  # internal products / jargon
]
```

### Tuning by symptom

| Symptom | What to tweak | How |
|---|---|---|
| Chunks fragmented at every micropause | `audio.silence_rms` | raise to 350-500 |
| Never cuts and always hits the ceiling | `audio.silence_rms` | lower to 150-200 |
| Beginnings of words are lost | `audio.pre_roll_ms` | raise to 500 |
| Mic sounds quiet (`lvl mic=<200`) | PulseAudio first, then `audio.mic_gain` | `pactl set-source-volume @DEFAULT_SOURCE@ 130%`, then raise gain to 2.0 |
| System audio low | `audio.system_gain` or `audio.dynaudnorm_g_system` | gain 1.3-1.5; dynaudnorm 18-20 |
| Accents introduce invented words | `whisper.compression_ratio_threshold` | lower to 2.4 (stricter) |
| Whisper drops valid speech | `whisper.no_speech_threshold` | lower to 0.5 |
| Whisper inserts "Subtitles by …" or similar | `whisper.hallucination_blacklist` | already covered by default; extend the list for new cases |

The full reference for every field is in `config.example.toml`.

## Non-Linux platforms

### macOS

#### One-command setup (recommended)

If you just want the same "one shortcut records a meeting" flow you get on
Linux (record → label speakers → summarize → export to Obsidian), run:

```bash
./scripts/setup-macos.sh
```

It installs the Homebrew audio stack (`ffmpeg`, keg-only `ffmpeg@7`,
`blackhole-2ch`, `uv`), creates the `.venv`, installs `mlx-whisper` on Apple
Silicon, drops a secrets template at `~/.config/jarvis/env`, symlinks the
launcher to `~/.local/bin/jarvis-record`, and prints copy-paste hotkey
config for **skhd**, **Shortcuts.app**, or **Raycast**. Device detection
and Multi-Output creation are handled by `./jarvis-cli --setup-macos-audio`
(no manual Audio MIDI Setup step needed anymore); run it after this script
if you use the launcher flow.

The launcher (`scripts/jarvis-record-macos`) is the Mac twin of the Linux
`~/.local/bin/jarvis-record`: bind it to a global hotkey and it opens a
terminal (Ghostty if installed, else Terminal.app), records with pre-set
flags (Ctrl+C to stop), then runs labeling + summary + Obsidian export. It
picks `--whisper-backend mlx` on Apple Silicon and `--cpu` on Intel, and
falls back to `--no-system` automatically if BlackHole isn't present.

> **System audio routing — now automatic:** during every session Jarvis
> switches the system output to the "Jarvis Multi-Output" device (so
> BlackHole hears the call while you keep hearing it through your
> speakers) and restores your original output at the end. Run
> `./jarvis-cli --setup-macos-audio` once to set this up; see the
> [macOS audio guide](#macos-pick-mic--system-audio-without-touching-indexes).

The rest of this section documents the manual/underlying details.

#### Manual setup

You need a virtual loopback device (BlackHole 2ch, Loopback, etc.) and to
route the system audio to it (multi-output in Audio MIDI Setup).

**pyannote / torchcodec:** `pyannote.audio` 4.x pulls in **torchcodec**, which
`dlopen`s **FFmpeg 7** shared libraries (WhisperX pins ``torchcodec<0.8`` on
macOS). Install the **keg-only** FFmpeg 7 libs (default ``brew install ffmpeg``
is often FFmpeg 8 and **will not** work)::

    brew install ffmpeg@7

Keep ``brew install ffmpeg`` for the **``ffmpeg``** / **``ffplay``** binaries
used by capture; that stays on PATH separately from the keg-only libs.

Use **`./jarvis-cli`**: it exports ``DYLD_LIBRARY_PATH`` and
``DYLD_FALLBACK_LIBRARY_PATH`` with ``…/opt/ffmpeg@7/lib`` (and generic Homebrew
``lib``) **before** ``exec`` Python — required because many macOS interpreters
strip ``DYLD_*`` that is only set from Python code. If you insist on
``python -m jarvis``, export the same variables in your shell first. WhisperX
subprocesses also receive these paths via ``merge_darwin_dyld_for_subprocess``.
Disable with ``JARVIS_NO_DARWIN_DYLD_PATCH=1``.

**Console noise you can ignore:** macOS may print *"Class AVFFrameReceiver is
implemented in both …"* comparing PyAV's bundled ``libavdevice`` (from
faster-whisper) and Homebrew's ``libavdevice`` (from the same ``DYLD_*`` path
torchcodec needs). Both stacks load in one process by design; the warning is
cosmetic unless you actually crash. A separate **PyTorch** ``UserWarning`` about
``std(): degrees of freedom`` from pyannote's pooling is also benign; Jarvis
suppresses it during the diarize call.

```bash
./jarvis-cli --list-sources                        # devices by name + index
./jarvis-cli --mic-source "MacBook Air Microphone" --monitor-source "BlackHole 2ch"
./jarvis-cli --pick-devices                        # interactive, saved for future runs
```

### Windows

```cmd
ffmpeg -f dshow -list_devices true -i dummy
set JARVIS_MIC=audio=Microphone (Realtek)
set JARVIS_MONITOR=audio=Stereo Mix (Realtek)
.venv\Scripts\python.exe -m jarvis
```

## Command summary (GPU & CPU)

Condensed cheat sheet of the commands you'll reach for 95% of the time,
shown side-by-side for a CUDA-capable box and a CPU-only / Mac setup.
Everything here is documented in detail in the sections above; this is
the panel to keep in a tmux split.

Two shorthands repeated everywhere below:

- **GPU column** (Linux + NVIDIA): no special flags needed; auto-detects
  `cuda` + `float16` + `large-v3`.
- **CPU column** (Mac, GPU-less PC, fallback): `--cpu` expands to
  `--device cpu --compute-type int8 --cpu-threads <auto>`. Pair it with
  `--model medium` on 4-8 core boxes; `large-v3` is viable on 12+ cores
  or M3/M4.

### Recording a meeting

| Goal | GPU | CPU / Mac |
|---|---|---|
| Standard live recording (no diarization at close) | `./jarvis-cli` | `./jarvis-cli --cpu --model medium` |
| Recording + word-level diarization at close (**recommended**) | `./jarvis-cli --diarize whisperx` | `./jarvis-cli --cpu --model medium --diarize whisperx` |
| 1:1 you already know the count | `./jarvis-cli --diarize whisperx --num-speakers 1` | `./jarvis-cli --cpu --model medium --diarize whisperx --num-speakers 1` |
| Team meeting with bounded headcount | `./jarvis-cli --diarize whisperx --max-speakers 6` | `./jarvis-cli --cpu --model medium --diarize whisperx --max-speakers 6` |
| Only your mic (no system audio) | `./jarvis-cli --no-system --diarize whisperx` | `./jarvis-cli --cpu --model medium --no-system --diarize whisperx` |
| Only system audio (no mic) | `./jarvis-cli --no-mic --diarize whisperx` | `./jarvis-cli --cpu --model medium --no-mic --diarize whisperx` |
| Standalone pyannote backend (no re-transcribe) | `./jarvis-cli --diarize pyannote` | `./jarvis-cli --cpu --model medium --diarize pyannote` |
| Whisper on CPU, pyannote on GPU (Mac + eGPU trick) | — | `./jarvis-cli --cpu --diarize pyannote --diarize-device cuda` |
| Mac Apple Silicon — Whisper + pyannote both on the GPU (**recommended**) | — | `./jarvis-cli --whisper-backend mlx --diarize pyannote --diarize-device mps --model medium` |

Notes:

- Without `--diarize`, every "others" segment ends up with
  `speaker_id = None` and the labeler will only see a single
  `SPEAKER_UNKNOWN`. If you forgot the flag, use `--reprocess-whisperx`
  (full ASR + diarization) or `--reprocess-pyannote` (diarization only,
  if the transcript in JSON is already fine) instead of re-recording.
- WhisperX re-pass costs ~1.5-2× audio duration on CPU and is
  near-instant on a modern NVIDIA GPU.

### Post-processing an existing session

These do **not** re-record — they work on the WAVs already in
`~/Jarvis_Logs/sessions/<id>/`.

| Goal | GPU | CPU |
|---|---|---|
| Re-diarize a session originally recorded with `noop` | `./jarvis-cli --reprocess-whisperx <id>` | `./jarvis-cli --reprocess-whisperx <id> --cpu --model medium` |
| Re-diarize **only** `others` (keep JSON transcript) | `./jarvis-cli --reprocess-pyannote <id>` | `./jarvis-cli --reprocess-pyannote <id> --cpu --model medium` |
| Re-diarize with a known speaker count | `./jarvis-cli --reprocess-whisperx <id> --num-speakers 2` | `./jarvis-cli --reprocess-whisperx <id> --cpu --model medium --num-speakers 2` |
| Pyannote-only with a known speaker count | `./jarvis-cli --reprocess-pyannote <id> --num-speakers 2` | `./jarvis-cli --reprocess-pyannote <id> --cpu --model medium --num-speakers 2` |
| Re-diarize with an upper bound | `./jarvis-cli --reprocess-whisperx <id> --max-speakers 8` | `./jarvis-cli --reprocess-whisperx <id> --cpu --model medium --max-speakers 8` |
| Pyannote-only with an upper bound | `./jarvis-cli --reprocess-pyannote <id> --max-speakers 8` | `./jarvis-cli --reprocess-pyannote <id> --cpu --model medium --max-speakers 8` |
| Open the TUI to assign real names | `./jarvis-cli --label-speakers <id>` | same (no model load) |
| Regenerate MD/TXT/SRT after editing `.speakers.toml` | `./jarvis-cli --re-finalize <id>` | same (no model load) |
| Rename a session (sets `meeting_title`) | `./jarvis-cli --set-title <id> --title "Sprint Retro Q3"` | same (no model load) |
| List sessions with status flags | `./jarvis-cli --list-sessions` | same (no model load) |
| Triage what's still pending | `./jarvis-cli --list-sessions --untitled --unlabeled` | same (no model load) |
| Filter sessions by participant (aliases resolved) | `./jarvis-cli --list-sessions --with ana` | same (no model load) |
| Inspect the cross-session people catalog | `./jarvis-cli --list-people` | same (no model load) |
| Recompute people-catalog counters from session data | `./jarvis-cli --recompute-people` | same (no model load) |
| Learn voice fingerprints from labeled sessions | `./jarvis-cli --learn-voices` | same (embedding model runs on CPU by default) |
| List / forget enrolled voices | `./jarvis-cli --list-voices` / `--forget-voice <name>` | same (no model load) |
| Move legacy flat sessions into per-folder layout | `./jarvis-cli --migrate-sessions` | same (no model load) |
| Export one session to an Obsidian vault | `./jarvis-cli --export-obsidian <id>` | same (no model load) |
| Export to a scratch / non-default vault | `./jarvis-cli --export-obsidian <id> --vault ~/scratch_vault` | same (no model load) |
| Batch-export every session to the vault | `./jarvis-cli --export-obsidian-all` | same — one shared filesystem walk |
| Batch-export a date range | `./jarvis-cli --export-obsidian-all --since 2026-05-01 --until 2026-05-21` | same |
| Batch-export the 5 most recent | `./jarvis-cli --export-obsidian-all --limit 5` | same |

### LLM summaries and Q&A

Everything in this block runs in the LLM provider, so GPU/CPU on your
machine doesn't matter. Make sure your API key is exported (see
"AI layer" section above) and pick a preset:

```bash
./jarvis-cli --list-llm-presets                        # what's available
./jarvis-cli --llm-preset gemini-flash --llm-smoke     # sanity check key + provider
./jarvis-cli --summarize <id>                          # respects cache, skips if unchanged
./jarvis-cli --re-summarize <id>                       # force re-run

./jarvis-cli --ask "qué decidimos hoy?"                # cross-session Q&A (RAG)
./jarvis-cli --ask "qué dijo Bob?" --speaker Bob       # filtered by person
./jarvis-cli --ask "resumime todo lo de hoy" --wide    # full-transcript synthesis
./jarvis-cli --search "rollout" --k 10                 # semantic search, no LLM call

./jarvis-cli --reindex                                 # incremental: pick up new sessions
./jarvis-cli --reindex --rebuild                       # nuclear: rebuild from scratch
```

### Sanity and maintenance

```bash
.venv/bin/python tools/doctor.py        # Python / CUDA / deps health check
./jarvis-cli --list-sources             # mic + monitor indices for capture
./jarvis-cli --init-config              # bootstrap ~/.config/jarvis/config.toml
```

### Running tests

The exporter ships with a pytest suite. Tests are fast (~100 ms) and
hermetic — they only touch `tmp_path` and never read your real
sessions or vault, so they're safe to run anytime.

```bash
# Install the dev extras once (adds pytest, nothing else).
.venv/bin/python -m pip install -r requirements-dev.txt

# Full suite (197 tests: Obsidian exporter end-to-end, voice ID,
# macOS device detection/routing, LLM pipelines).
.venv/bin/pytest

# Subsets via markers (see pytest.ini).
.venv/bin/pytest -m e2e             # only end-to-end exporter tests
.venv/bin/pytest -m 'not slow'      # skip slow tests when iterating
```

### "I just want it to work" presets

```bash
# Linux box with NVIDIA (8+ GB VRAM): best quality, automatic everything.
./jarvis-cli --diarize whisperx

# Mac M-series or any GPU-less PC with 8+ cores: sane CPU defaults.
./jarvis-cli --cpu --model medium --diarize whisperx

# Old laptop (4 cores): stay alive, accept the quality drop.
./jarvis-cli --cpu --model small --cpu-threads 3 --diarize whisperx
```

## Roadmap

See [`JARVIS_ROADMAP.md`](./JARVIS_ROADMAP.md) for the full plan. The
big AI items — LLM summaries (`§5.18`), cross-meeting RAG with LEANN
(`§5.19`), Obsidian knowledge-graph export (`§5.20`), and the MLX
backend on Apple Silicon (`§7.4`) — are already shipped. The roadmap
file tracks what's next (e.g. richer query planning, multi-vault
export, Whisper.cpp + CoreML as a third Mac backend).
