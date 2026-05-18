#!/usr/bin/env bash
# test-reproducibility.sh — orquesta los tests de reproducibilidad en containers.
#
# Uso desde la raíz del repo:
#     ./docker/test-reproducibility.sh [cpu|gpu|both]
#
# Default: both (cpu primero, después gpu si nvidia-container-toolkit está).
#
# Lo que hace:
#   1. Verifica que los lockfiles existen (sin ellos no tiene sentido testear).
#   2. Crea una copia limpia del repo en /tmp/jarvis-reproducibility-test
#      (sin .venv*, sin __pycache__) para simular un clone fresh.
#   3. Builda la(s) imagen(es).
#   4. Corre el container montando la copia limpia.
#   5. Reporta éxito/fallo de cada variante.
#
# Por qué copiar a /tmp en vez de montar el repo directo:
#   - Si montás el repo directo, el container reutiliza tu .venv existente
#     y NO está testeando "instalación fresh" — está testeando "venv ya hecho".
#   - Con la copia, garantizamos que setup.sh corre desde cero, igual que
#     un colega que recién clonó.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TEST_DIR="/tmp/jarvis-reproducibility-test"
MODE="${1:-both}"

# Colores legibles.
if [[ -t 1 ]]; then
    BOLD=$'\033[1m'; GREEN=$'\033[32m'; RED=$'\033[31m'; YELLOW=$'\033[33m'; RESET=$'\033[0m'
else
    BOLD=""; GREEN=""; RED=""; YELLOW=""; RESET=""
fi

log()  { printf "%s▶%s %s\n" "$BOLD" "$RESET" "$*"; }
ok()   { printf "%s✓%s %s\n" "$GREEN" "$RESET" "$*"; }
fail() { printf "%s✗%s %s\n" "$RED" "$RESET" "$*"; }
warn() { printf "%s!%s %s\n" "$YELLOW" "$RESET" "$*"; }

# ─────────────────────────────────────────────────────────────────────────────
# 0. Pre-flight: lockfiles + docker + (si gpu) nvidia-container-toolkit
# ─────────────────────────────────────────────────────────────────────────────
log "Pre-flight checks"

cd "$REPO_ROOT"

if [[ ! -f requirements/base.lock ]]; then
    fail "Falta requirements/base.lock"
    echo "  Generalo primero:"
    echo "    uv pip compile --python-version 3.13 requirements/base.in -o requirements/base.lock"
    exit 1
fi
ok "requirements/base.lock encontrado ($(wc -l < requirements/base.lock) líneas)"

if ! command -v docker >/dev/null 2>&1; then
    fail "docker no está instalado o no está en PATH"
    exit 1
fi
ok "docker disponible: $(docker --version)"

# Si se pidió GPU, validar runtime NVIDIA antes de gastar tiempo en el build.
need_gpu=false
case "$MODE" in
    gpu|both) need_gpu=true ;;
esac

if $need_gpu; then
    if ! docker info 2>/dev/null | grep -qi "nvidia"; then
        warn "Docker no detecta runtime 'nvidia'. Instalá nvidia-container-toolkit:"
        echo "  Arch:   sudo pacman -S nvidia-container-toolkit && sudo systemctl restart docker"
        echo "  Ubuntu: https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/"
        if [[ "$MODE" == "gpu" ]]; then
            exit 1
        else
            warn "Continúo solo con el test CPU (modo both)."
            MODE="cpu"
        fi
    else
        ok "Docker runtime nvidia disponible"
    fi
fi

# ─────────────────────────────────────────────────────────────────────────────
# 1. Crear copia limpia del repo en /tmp (simulando git clone fresh)
# ─────────────────────────────────────────────────────────────────────────────
log "Preparando copia limpia en $TEST_DIR"
rm -rf "$TEST_DIR"
mkdir -p "$TEST_DIR"

# rsync con excludes: NO copiamos venvs ni cache (eso es lo que queremos
# que el container genere desde cero).
rsync -a \
    --exclude='.venv/' \
    --exclude='.venv-*/' \
    --exclude='__pycache__/' \
    --exclude='*.pyc' \
    --exclude='.pytest_cache/' \
    --exclude='node_modules/' \
    --exclude='.cache/' \
    --exclude='build/' \
    --exclude='dist/' \
    --exclude='*.egg-info/' \
    "$REPO_ROOT/" "$TEST_DIR/"
ok "Copia limpia preparada ($(du -sh "$TEST_DIR" | cut -f1))"

# Sanity check: confirmar que NO copiamos venvs.
if compgen -G "$TEST_DIR/.venv*" > /dev/null; then
    fail "rsync incluyó venvs por error. Abortando."
    exit 1
fi
ok "Confirmado: copia NO contiene .venv (simulación fresh válida)"

# ─────────────────────────────────────────────────────────────────────────────
# 2. Run de los tests
# ─────────────────────────────────────────────────────────────────────────────
run_cpu_test() {
    log "TEST CPU: build + run en container Ubuntu 24.04 sin GPU"
    docker build -f "$REPO_ROOT/docker/Dockerfile.test-cpu" -t jarvis-test:cpu "$REPO_ROOT"
    docker run --rm \
        -v "$TEST_DIR":/workspace \
        -e HF_TOKEN="${HF_TOKEN:-}" \
        jarvis-test:cpu
}

run_gpu_test() {
    log "TEST GPU: build + run en container con CUDA 12.6 + --gpus all"
    docker build -f "$REPO_ROOT/docker/Dockerfile.test-gpu" -t jarvis-test:gpu "$REPO_ROOT"
    docker run --rm --gpus all \
        -v "$TEST_DIR":/workspace \
        -e HF_TOKEN="${HF_TOKEN:-}" \
        jarvis-test:gpu
}

cpu_result=""
gpu_result=""

case "$MODE" in
    cpu)
        if run_cpu_test; then cpu_result="ok"; else cpu_result="fail"; fi
        ;;
    gpu)
        if run_gpu_test; then gpu_result="ok"; else gpu_result="fail"; fi
        ;;
    both)
        if run_cpu_test; then cpu_result="ok"; else cpu_result="fail"; fi
        echo
        if run_gpu_test; then gpu_result="ok"; else gpu_result="fail"; fi
        ;;
    *)
        fail "Modo desconocido: $MODE. Usá cpu, gpu o both."
        exit 1
        ;;
esac

# ─────────────────────────────────────────────────────────────────────────────
# 3. Reporte final
# ─────────────────────────────────────────────────────────────────────────────
echo
log "Resumen"
[[ -n "$cpu_result" ]] && {
    if [[ "$cpu_result" == "ok" ]]; then ok "CPU test pasó"; else fail "CPU test falló"; fi
}
[[ -n "$gpu_result" ]] && {
    if [[ "$gpu_result" == "ok" ]]; then ok "GPU test pasó"; else fail "GPU test falló"; fi
}

# Cleanup del workspace de test (los .venv que quedaron dentro del container
# son volúmenes anónimos, ya se borraron con --rm; lo único que sobra es
# el directorio /tmp con la copia y los venvs que el container creó ahí).
log "Cleanup opcional: rm -rf $TEST_DIR  (no se borra automáticamente; revisalo si quieres inspeccionar)"

# Exit code basado en si alguno falló.
if [[ "$cpu_result" == "fail" ]] || [[ "$gpu_result" == "fail" ]]; then
    exit 1
fi
