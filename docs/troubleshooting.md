# Troubleshooting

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
