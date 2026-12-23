# Using Jarvis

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
./jarvis-cli --names "Mateo, María, BIZSYS"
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
14.4+) is researched in `docs/ROADMAP.md` §8.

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
kill -USR1 $(pgrep -f "python.* -m jarvis( |$)")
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
# The `( |$)` keeps it off `python -m jarvis.remote.client agent`, which
# SIGUSR1 would stop.
bind = SUPER, B, exec, pkill -USR1 -f "python.* -m jarvis( |$)"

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
bindsym $mod+b exec pkill -USR1 -f "python.* -m jarvis( |$)"
bindsym $mod+Alt+b exec sh -c 'label=$(printf "" | walker -d -I -p "bookmark") && [ -n "$label" ] && echo "$label" > /tmp/jarvis.fifo'
```

After adding the bindings, validate with:

```bash
hyprctl reload && hyprctl configerrors
```

If `configerrors` reports something, review the snippet and retry.

## Pause and resume

For a break, or a part of the meeting that must not be recorded:

```bash
jarvis-record pause    # pauses the running recording; again to resume
```

While paused, nothing is recorded: both ffmpeg processes stop. Resuming
starts new ones, and the parts are joined into one `mic` and one `others`
track when the recording closes, with the pause cut out. The transcript
marks the spot with a `⏸️ paused 12 min` bookmark, and `paused_s` in the
session JSON holds the total. The status line shows the pause, and a
notification reminds you every 10 minutes that you are still paused.
Ctrl+C while paused stops as usual.

- **The last 1–3 seconds before a pause are lost.** The noise filters
  hold that much audio, and ffmpeg drops it when it stops. The end of
  every recording loses the same amount.
- `jarvis-record pause` sends `SIGUSR2` to the recorder whose pid is in
  the recording flag, so it never reaches another Jarvis process. From a
  script, `echo /pause > /tmp/jarvis.fifo` and `echo /resume > /tmp/jarvis.fifo`
  do one or the other.
- If the recorder dies after a pause, `jarvis-client push` (client mode)
  and `--recover-transcribe` join the parts before sending or
  transcribing.

A key next to `SUPER+R` (record) on Omarchy, in `~/.config/hypr/bindings.lua`:

```lua
o.bind("SUPER + ALT + R", "Jarvis pause or resume", "~/.local/bin/jarvis-record pause")
```

(Older Omarchy, `bindings.conf`:
`bindd = SUPER ALT, R, Jarvis pause or resume, exec, ~/.local/bin/jarvis-record pause`.)

On macOS, bind `jarvis-record-macos pause` in skhd or Raycast.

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

## Command summary (GPU & CPU)

Condensed cheat sheet of the commands you'll reach for 95% of the time,
shown side-by-side for a CUDA-capable box and a CPU-only / Mac setup.
Everything here is documented in detail in the sections above; this is
the panel to keep in a tmux split.

Two shorthands repeated everywhere below:

- **GPU column** (Linux + NVIDIA): no special flags needed; auto-detects
  `cuda` + `float16` + `large-v3-turbo`.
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
```

### Sanity and maintenance

```bash
.venv/bin/python tools/doctor.py        # Python / CUDA / deps health check
./jarvis-cli --list-sources             # mic + monitor indices for capture
./jarvis-cli --init-config              # bootstrap ~/.config/jarvis/config.toml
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
