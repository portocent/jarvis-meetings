# Jarvis dependencies

This directory holds the Python dependencies under an **inputs + lockfiles**
scheme to guarantee cross-OS reproducibility.

## Structure

| File | Type | Purpose |
|---|---|---|
| `base.in` | input | High-level deps for the single Jarvis venv (includes WhisperX). Editable. |
| `base.lock` | generated | EXACT resolved versions (including transitive). Committed. |
| `cuda.in` | input | **OPTIONAL / deprecated in the default flow.** Override of cublas/cudnn >12.9. `setup.sh` no longer installs it (torch <2.9 ships CU12 bundled). |
| `cuda.lock` | generated | — (only if used manually). |
| `whisperx.in` | **DEPRECATED** | Stub. WhisperX was merged into `base.in` (2026-05-17). |
| `whisperx.lock` | — | Removed (2026-05-17). |

## Normal flow (install)

If you just want to install the project, **don't edit these files**: run
from the repo root:

```bash
./scripts/setup.sh
```

That reads the `.lock` files and creates the venv deterministically. If the
venv already exists, it runs `uv pip sync` (idempotent: installs what's
missing, removes what's extra).

**macOS:** `base.lock` pins Linux CUDA wheels (`nvidia-cublas-cu12`, …) that
have no macOS builds. `setup.sh` therefore installs from `base.in` on Darwin
(platform-specific resolution) instead of syncing `base.lock`.

**macOS + pyannote / WhisperX:** install **FFmpeg 7** shared libs for ``torchcodec``
(``brew install ffmpeg@7``, keg-only) in addition to **``ffmpeg``** for capture
(``brew install ffmpeg``). See ``jarvis/runtime_env.py`` and ``./jarvis-cli``.

## Updating dependencies (maintenance)

When you want to bump a dep or add a new one:

1. Edit `requirements/base.in` (the only active source; `cuda.in` only for edge cases).
2. Regenerate the lockfile:

   ```bash
   uv pip compile --python-version 3.13 requirements/base.in -o requirements/base.lock \
       --overrides requirements/overrides.txt   # keeps qwen-asr's web demo deps out
   ```

3. Apply to the venv: `./scripts/setup.sh` (re-syncs against the new lock).
4. Validate: `.venv/bin/python tools/doctor.py` should still be green.
5. Commit `base.in` AND `base.lock` together.

## Why this scheme?

Lockfiles capture EXACT versions of every transitive dep (not just the
ones you put in the `.in`). That guarantees your machine, a colleague's
machine, and CI all get **exactly** the same version resolution.

Without lockfiles, `uv pip install -r requirements.txt` resolves "latest
compatible version" each time, which can introduce silent breaking
changes (the torch 2.12 + CUDA 13 bug we hit in 2026-05 is exactly that
kind of case).
