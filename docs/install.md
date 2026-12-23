# Installing Jarvis

The short path is in the [README](../README.md). This page has the details for each platform.

## Quick Start

> Requires **Python 3.13** (pinned by `scripts/setup.sh` and `tools/doctor.py`).
> `uv` will install the right interpreter for you if your system doesn't have it.

### macOS (Apple Silicon or Intel)

```bash
# 1. Install uv (Python/venv manager) and Homebrew if you don't have them.
curl -LsSf https://astral.sh/uv/install.sh | sh          # uv
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"  # brew

# 2. Clone the repo.
git clone https://github.com/portocent/jarvis-meetings jarvis && cd jarvis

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
git clone https://github.com/portocent/jarvis-meetings jarvis && cd jarvis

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

- https://hf.co/pyannote/speaker-diarization-community-1
- https://hf.co/pyannote/embedding (voice fingerprints)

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
| Linux | x86_64 | NVIDIA, 12 GB | ✅ Tested | The measured setup. RTX 4070 (12 GB): a 39-minute meeting in about 91 s, peak VRAM 8.2 GB (7.4 GB when less than 8.5 GB is free and the steps run one after another). A fresh Docker install: 7 min to build the image, 6.7 GB of models on the first transcription. |
| Linux | x86_64 | No GPU | ✅ Supported | Server: `docker-compose.cpu.yml` with `asr = "whisper"`; on an i7-13700K (24 threads), 1.5× real time, in Docker too, WER 22.7 % on AMI validation (README, "Without a GPU"). Live mode: `medium` at ~3× realtime. `setup.sh` skips CUDA libs. |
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

## Validate reproducibility before sharing (optional)

If you're handing the repo to someone else or publishing it, it's worth
validating that the setup works on a fresh machine. The project ships a
Docker orchestrator that simulates exactly that:

```bash
# Prerequisite: lockfile generated (already committed in the repo; only
# recompile if you changed base.in). WhisperX lives in the same venv as Jarvis.
uv pip compile --python-version 3.13 requirements/base.in -o requirements/base.lock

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
