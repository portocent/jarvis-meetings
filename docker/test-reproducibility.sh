#!/usr/bin/env bash
# test-reproducibility.sh — orchestrates the reproducibility tests in containers.
#
# Usage from the repo root:
#     ./docker/test-reproducibility.sh [cpu|gpu|both]
#
# Default: both (cpu first, then gpu if nvidia-container-toolkit is present).
#
# What it does:
#   1. Verifies the lockfiles exist (without them there's nothing to test).
#   2. Creates a clean copy of the repo at /tmp/jarvis-reproducibility-test
#      (without .venv*, without __pycache__) to simulate a fresh clone.
#   3. Builds the image(s).
#   4. Runs the container mounting the clean copy.
#   5. Reports success/failure of each variant.
#
# Why copy to /tmp instead of mounting the repo directly:
#   - If you mount the repo directly, the container reuses your existing
#     .venv and is NOT testing "fresh install" — it's testing "venv already
#     built". With the copy we guarantee setup.sh runs from scratch, the
#     same as a colleague who just cloned.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TEST_DIR="/tmp/jarvis-reproducibility-test"
MODE="${1:-both}"

# Readable colors.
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
# 0. Pre-flight: lockfiles + docker + (if gpu) nvidia-container-toolkit
# ─────────────────────────────────────────────────────────────────────────────
log "Pre-flight checks"

cd "$REPO_ROOT"

if [[ ! -f requirements/base.lock ]]; then
    fail "Missing requirements/base.lock"
    echo "  Generate it first:"
    echo "    uv pip compile --python-version 3.13 requirements/base.in -o requirements/base.lock"
    exit 1
fi
ok "requirements/base.lock found ($(wc -l < requirements/base.lock) lines)"

if ! command -v docker >/dev/null 2>&1; then
    fail "docker is not installed or not in PATH"
    exit 1
fi
ok "docker available: $(docker --version)"

# If GPU was requested, validate the NVIDIA runtime before wasting time on the build.
need_gpu=false
case "$MODE" in
    gpu|both) need_gpu=true ;;
esac

if $need_gpu; then
    if ! docker info 2>/dev/null | grep -qi "nvidia"; then
        warn "Docker doesn't detect the 'nvidia' runtime. Install nvidia-container-toolkit:"
        echo "  Arch:   sudo pacman -S nvidia-container-toolkit && sudo systemctl restart docker"
        echo "  Ubuntu: https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/"
        if [[ "$MODE" == "gpu" ]]; then
            exit 1
        else
            warn "Continuing with only the CPU test (both mode)."
            MODE="cpu"
        fi
    else
        ok "Docker nvidia runtime available"
    fi
fi

# ─────────────────────────────────────────────────────────────────────────────
# 1. Create a clean copy of the repo in /tmp (simulating a fresh git clone)
# ─────────────────────────────────────────────────────────────────────────────
log "Preparing clean copy at $TEST_DIR"
rm -rf "$TEST_DIR"
mkdir -p "$TEST_DIR"

# rsync with excludes: we do NOT copy venvs or caches (that's what we want
# the container to generate from scratch).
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
ok "Clean copy ready ($(du -sh "$TEST_DIR" | cut -f1))"

# Sanity check: confirm we did NOT copy any venvs.
if compgen -G "$TEST_DIR/.venv*" > /dev/null; then
    fail "rsync included venvs by mistake. Aborting."
    exit 1
fi
ok "Confirmed: copy does NOT contain .venv (valid fresh simulation)"

# ─────────────────────────────────────────────────────────────────────────────
# 2. Run the tests
# ─────────────────────────────────────────────────────────────────────────────
run_cpu_test() {
    log "CPU TEST: build + run in Ubuntu 24.04 container without GPU"
    docker build -f "$REPO_ROOT/docker/Dockerfile.test-cpu" -t jarvis-test:cpu "$REPO_ROOT"
    docker run --rm \
        -v "$TEST_DIR":/workspace \
        -e HF_TOKEN="${HF_TOKEN:-}" \
        jarvis-test:cpu
}

run_gpu_test() {
    log "GPU TEST: build + run in container with CUDA 12.6 + --gpus all"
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
        fail "Unknown mode: $MODE. Use cpu, gpu or both."
        exit 1
        ;;
esac

# ─────────────────────────────────────────────────────────────────────────────
# 3. Final report
# ─────────────────────────────────────────────────────────────────────────────
echo
log "Summary"
[[ -n "$cpu_result" ]] && {
    if [[ "$cpu_result" == "ok" ]]; then ok "CPU test passed"; else fail "CPU test failed"; fi
}
[[ -n "$gpu_result" ]] && {
    if [[ "$gpu_result" == "ok" ]]; then ok "GPU test passed"; else fail "GPU test failed"; fi
}

# Cleanup of the test workspace (the .venv files left inside the container
# are anonymous volumes that were already removed with --rm; the only thing
# left is the /tmp directory with the copy and the venvs the container
# created in there).
log "Optional cleanup: rm -rf $TEST_DIR  (not removed automatically; check it if you want to inspect)"

# Exit code based on whether any of them failed.
if [[ "$cpu_result" == "fail" ]] || [[ "$gpu_result" == "fail" ]]; then
    exit 1
fi
