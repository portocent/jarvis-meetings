#!/usr/bin/env bash
# Bootstrap reproducible de Jarvis. Cross-platform (Linux + macOS).
# Windows no soportado nativamente (usar WSL2).
#
# Lee el lockfile base.lock y crea/sincroniza un único venv:
#   .venv/    Python 3.13 + faster-whisper + pyannote + whisperx (todo unificado)
#
# NOTA HISTÓRICA: hasta 2026-05-17 había un .venv-whisperx aparte por
# incompatibilidad de versiones de torch. Con torch pineado a >=2.7,<2.9 en
# base.in, todo unifica en un solo venv. Si tenés .venv-whisperx/ legacy
# de una versión previa, podés borrarlo (`rm -rf .venv-whisperx/`).
#
# Es IDEMPOTENTE: si el venv ya está sincronizado con el lock, no hace nada.
# Detecta automáticamente OS.
#
# Uso:
#   ./scripts/setup.sh                # Crea/sincroniza .venv desde base.lock
#   ./scripts/setup.sh --recreate     # Borra .venv y reinstala de cero
#   ./scripts/setup.sh --help

set -euo pipefail

# ---------- Defaults ----------
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_VERSION="3.13"
VENV_MAIN="${REPO_ROOT}/.venv"
VENV_WHISPERX_LEGACY="${REPO_ROOT}/.venv-whisperx"
RECREATE=0

# ---------- Argumentos ----------
while [[ $# -gt 0 ]]; do
    case "$1" in
        --skip-whisperx)
            # Flag legacy, ya no hace nada (WhisperX vive en .venv ahora).
            shift ;;
        --recreate) RECREATE=1; shift ;;
        --help|-h)
            sed -n '2,21p' "$0"
            exit 0
            ;;
        *) echo "❌ Argumento desconocido: $1"; exit 2 ;;
    esac
done

# ---------- Output helpers ----------
say()  { printf "\033[1;36m▶\033[0m %s\n" "$*"; }
ok()   { printf "  \033[1;32m✓\033[0m %s\n" "$*"; }
warn() { printf "  \033[1;33m⚠\033[0m %s\n" "$*"; }
err()  { printf "  \033[1;31m✗\033[0m %s\n" "$*" >&2; }

# ---------- Detección de OS ----------
detect_os() {
    case "$(uname -s)" in
        Linux*)  echo "linux" ;;
        Darwin*) echo "macos" ;;
        MINGW*|MSYS*|CYGWIN*)
            err "Windows no soportado nativamente. Usá WSL2."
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

say "Sistema detectado: $OS ($ARCH)$([ $HAS_NVIDIA -eq 1 ] && echo ' + NVIDIA GPU' || echo ' sin GPU NVIDIA')"

# ---------- Verificar uv ----------
if ! command -v uv >/dev/null 2>&1; then
    err "uv no está instalado."
    echo "    Instalalo con: curl -LsSf https://astral.sh/uv/install.sh | sh"
    exit 1
fi
ok "uv $(uv --version | cut -d' ' -f2) disponible"

# ---------- Verificar lockfiles ----------
REQ_DIR="${REPO_ROOT}/requirements"
for f in base.lock; do
    if [[ ! -f "${REQ_DIR}/${f}" ]]; then
        err "Falta ${REQ_DIR}/${f}"
        echo "    Generalo primero con:"
        echo "    uv pip compile --python-version ${PYTHON_VERSION} ${REQ_DIR}/base.in -o ${REQ_DIR}/base.lock"
        exit 1
    fi
done
# ---------- Recreate si se pidió ----------
if [[ $RECREATE -eq 1 ]]; then
    say "Modo --recreate: borrando .venv existente"
    rm -rf "$VENV_MAIN"
    ok ".venv eliminado"
fi

# ---------- Cleanup de venv legacy ----------
if [[ -d "$VENV_WHISPERX_LEGACY" ]]; then
    warn "Detectado .venv-whisperx/ legacy (ya no es necesario, WhisperX vive en .venv)"
    echo "    Borralo manualmente para recuperar ~7 GB: rm -rf $VENV_WHISPERX_LEGACY"
fi

# ---------- Setup .venv principal ----------
say "Sincronizando .venv (Jarvis core)"
if [[ ! -d "$VENV_MAIN" ]]; then
    uv venv --python "$PYTHON_VERSION" "$VENV_MAIN"
    ok "Venv creado: $VENV_MAIN"
else
    ok "Venv ya existe: $VENV_MAIN"
fi

uv pip sync --python "$VENV_MAIN/bin/python" "${REQ_DIR}/base.lock"
ok "Sincronizado contra base.lock"

# NOTA: torch >=2.7,<2.9 ya trae nvidia-cublas-cu12 y nvidia-cudnn-cu12
# bundled como deps transitivas. faster-whisper/ctranslate2 las encuentra
# automáticamente. NO se aplica cuda.lock por default porque:
#   1. Sobreescribir a versiones más nuevas (12.9.x) rompía la convergencia
#      con whisperx.lock (12.8.x) → bloqueaba los hardlinks de uv → más disco.
#   2. Las versiones bundled (12.8.4.1) son ABI-compatibles y suficientes.
# Si querés versiones más nuevas (caso edge), instalalas manualmente:
#   uv pip install --python "$VENV_MAIN/bin/python" -r "${REQ_DIR}/cuda.lock"

# ---------- Cierre ----------
echo
say "Bootstrap completo"
echo
echo "Próximos pasos:"
echo "  1. Exportá HF_TOKEN si vas a usar diarización:"
echo "       export HF_TOKEN=hf_xxx   # https://hf.co/settings/tokens"
echo
echo "  2. Aceptá términos de los modelos de pyannote (gratis, 1 click cada uno):"
echo "       https://hf.co/pyannote/segmentation-3.0"
echo "       https://hf.co/pyannote/speaker-diarization-3.1"
echo "       https://hf.co/pyannote/speaker-diarization-community-1"
echo
echo "  3. Validá la instalación:"
echo "       .venv/bin/python tools/doctor.py"
echo
echo "  4. Corré Jarvis:"
echo "       .venv/bin/python jarvis_dual.py --diarize whisperx"
