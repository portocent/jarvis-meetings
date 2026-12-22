#!/usr/bin/env bash
# Reproducible Jarvis bootstrap. Cross-platform (Linux + macOS).
# Windows not supported natively (use WSL2).
#
# Reads the base.lock lockfile and creates/syncs a single venv:
#   .venv/    Python 3.13 + faster-whisper + pyannote + whisperx (all unified)
#
# HISTORICAL NOTE: until 2026-05-17 there was a separate .venv-whisperx due
# to torch version incompatibility. With torch pinned to >=2.7,<2.9 in
# base.in, everything unifies into a single venv. If you still have a legacy
# .venv-whisperx/ from a previous version, you can delete it
# (`rm -rf .venv-whisperx/`).
#
# It is IDEMPOTENT: if the venv is already in sync with the lock, it does nothing.
# OS is auto-detected.
#
# Usage:
#   ./scripts/setup.sh                # Creates/syncs .venv from base.lock
#   ./scripts/setup.sh --recreate     # Wipes .venv and reinstalls from scratch
#   ./scripts/setup.sh --help

set -euo pipefail

# ---------- Defaults ----------
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_VERSION="3.13"
VENV_MAIN="${REPO_ROOT}/.venv"
VENV_WHISPERX_LEGACY="${REPO_ROOT}/.venv-whisperx"
RECREATE=0

# ---------- Arguments ----------
while [[ $# -gt 0 ]]; do
    case "$1" in
        --skip-whisperx)
            # Legacy flag, no-op now (WhisperX lives in .venv).
            shift ;;
        --recreate) RECREATE=1; shift ;;
        --help|-h)
            sed -n '2,21p' "$0"
            exit 0
            ;;
        *) echo "❌ Unknown argument: $1"; exit 2 ;;
    esac
done

# ---------- Output helpers ----------
say()  { printf "\033[1;36m▶\033[0m %s\n" "$*"; }
ok()   { printf "  \033[1;32m✓\033[0m %s\n" "$*"; }
warn() { printf "  \033[1;33m⚠\033[0m %s\n" "$*"; }
err()  { printf "  \033[1;31m✗\033[0m %s\n" "$*" >&2; }

# ---------- OS detection ----------
detect_os() {
    case "$(uname -s)" in
        Linux*)  echo "linux" ;;
        Darwin*) echo "macos" ;;
        MINGW*|MSYS*|CYGWIN*)
            err "Windows not supported natively. Use WSL2."
            exit 1
            ;;
        *) echo "unknown" ;;
    esac
}

detect_arch() {
    case "$(uname -m)" in
        x86_64|amd64) echo "x86_64" ;;
        arm64|aarch64) echo "arm64" ;;
        *) echo "unknown" ;;
    esac
}

detect_gpu_nvidia() {
    if command -v nvidia-smi >/dev/null 2>&1; then
        if nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | grep -q .; then
            return 0
        fi
    fi
    return 1
}

OS="$(detect_os)"
ARCH="$(detect_arch)"
HAS_NVIDIA=0
if [[ "$OS" == "linux" ]] && detect_gpu_nvidia; then
    HAS_NVIDIA=1
fi

say "System detected: $OS ($ARCH)$([ $HAS_NVIDIA -eq 1 ] && echo ' + NVIDIA GPU' || echo ' without NVIDIA GPU')"

# ---------- Verify uv ----------
if ! command -v uv >/dev/null 2>&1; then
    err "uv is not installed."
    echo "    Install with: curl -LsSf https://astral.sh/uv/install.sh | sh"
    exit 1
fi
ok "uv $(uv --version | cut -d' ' -f2) available"

# ---------- Verify lockfiles ----------
REQ_DIR="${REPO_ROOT}/requirements"
for f in base.lock; do
    if [[ ! -f "${REQ_DIR}/${f}" ]]; then
        err "Missing ${REQ_DIR}/${f}"
        echo "    Generate it first with:"
        echo "    uv pip compile --python-version ${PYTHON_VERSION} ${REQ_DIR}/base.in -o ${REQ_DIR}/base.lock --overrides ${REQ_DIR}/overrides.txt"
        exit 1
    fi
done
# ---------- Recreate if requested ----------
if [[ $RECREATE -eq 1 ]]; then
    say "Mode --recreate: removing existing .venv"
    rm -rf "$VENV_MAIN"
    ok ".venv removed"
fi

# ---------- Cleanup of legacy venv ----------
if [[ -d "$VENV_WHISPERX_LEGACY" ]]; then
    warn "Detected legacy .venv-whisperx/ (no longer needed, WhisperX lives in .venv)"
    echo "    Delete it manually to reclaim ~7 GB: rm -rf $VENV_WHISPERX_LEGACY"
fi

# ---------- Setup main .venv ----------
say "Syncing .venv (Jarvis core)"
if [[ ! -d "$VENV_MAIN" ]]; then
    uv venv --python "$PYTHON_VERSION" "$VENV_MAIN"
    ok "Venv created: $VENV_MAIN"
else
    ok "Venv already exists: $VENV_MAIN"
fi

# base.lock is resolved for Linux (+ CUDA wheels). macOS has no nvidia-*-cu12
# wheels, so `uv pip sync base.lock` fails there. Install from base.in instead
# (same version bands; resolution is platform-specific).
if [[ "$OS" == "macos" ]]; then
    warn "macOS: installing from base.in (base.lock pins Linux CUDA wheels)."
    uv pip install --python "$VENV_MAIN/bin/python" -r "${REQ_DIR}/base.in" \
        --overrides "${REQ_DIR}/overrides.txt"
    ok "Installed from base.in"
else
    uv pip sync --python "$VENV_MAIN/bin/python" "${REQ_DIR}/base.lock"
    ok "Synced against base.lock"
fi

# NOTE (Linux + NVIDIA): torch >=2.7,<2.9 ships nvidia-cublas-cu12 and
# nvidia-cudnn-cu12 as transitive deps. faster-whisper / ctranslate2 find them
# automatically. cuda.lock is NOT applied by default because:
#   1. Overwriting to newer versions (12.9.x) broke convergence with the old
#      whisperx.lock (12.8.x) → blocked uv hardlinks → more disk.
#   2. The bundled versions (12.8.4.1) are ABI-compatible and sufficient.
# If you want newer versions (edge case), install them manually:
#   uv pip install --python "$VENV_MAIN/bin/python" -r "${REQ_DIR}/cuda.lock"

# ---------- Closing ----------
echo
say "Bootstrap complete"
echo
echo "Next steps:"
echo "  1. Export HF_TOKEN if you're going to use diarization:"
echo "       export HF_TOKEN=hf_xxx   # https://hf.co/settings/tokens"
echo
echo "  2. Accept the pyannote model terms (free, 1 click each):"
echo "       https://hf.co/pyannote/segmentation-3.0"
echo "       https://hf.co/pyannote/speaker-diarization-3.1"
echo "       https://hf.co/pyannote/speaker-diarization-community-1"
echo
echo "  3. Validate the install:"
echo "       .venv/bin/python tools/doctor.py"
echo
echo "  4. Run Jarvis:"
echo "       ./jarvis-cli --diarize whisperx"
