#!/usr/bin/env bash
# setup-macos.sh — one-shot bootstrap so Jarvis works on a Mac the same way
# it does on Linux: a single keyboard shortcut that records a meeting, then
# labels speakers + summarizes + exports to Obsidian.
#
# What it does (idempotent — safe to re-run):
#   1. Verifies Homebrew, installs the audio stack:
#        ffmpeg          (ffmpeg/ffplay binaries used for capture + playback)
#        ffmpeg@7        (keg-only FFmpeg 7 libs required by torchcodec/pyannote)
#        blackhole-2ch   (virtual loopback device to capture system audio)
#        uv              (Python env manager used by scripts/setup.sh)
#   2. Runs scripts/setup.sh to create/sync the .venv.
#   3. On Apple Silicon, installs mlx-whisper (GPU transcription via MLX).
#   4. Detects the avfoundation indices of your mic + BlackHole and writes
#        ~/.config/jarvis/macos-devices.env   (JARVIS_MIC / JARVIS_MONITOR)
#      plus a secrets template at ~/.config/jarvis/env (HF_TOKEN, API keys).
#   5. Symlinks the recording launcher to ~/.local/bin/jarvis-record.
#   6. Opens Audio MIDI Setup and walks you through the one-time Multi-Output
#      Device so you can BOTH hear and capture call audio.
#   7. Prints ready-to-paste hotkey config for skhd / Shortcuts.app / Raycast.
#
# Usage:
#   ./scripts/setup-macos.sh
#   ./scripts/setup-macos.sh --skip-audio-midi   # don't open Audio MIDI Setup
#   ./scripts/setup-macos.sh --client            # light recording client only
#                                                # (no torch/models: jarvis-server
#                                                # on the GPU PC does the processing)
#   ./scripts/setup-macos.sh --help

set -euo pipefail

# ---------- Paths ----------
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LAUNCHER_SRC="$REPO_ROOT/scripts/jarvis-record-macos"
CONFIG_DIR="$HOME/.config/jarvis"
DEVICES_ENV="$CONFIG_DIR/macos-devices.env"
SECRETS_ENV="$CONFIG_DIR/env"
BIN_DIR="$HOME/.local/bin"
LAUNCHER_LINK="$BIN_DIR/jarvis-record"
OPEN_AUDIO_MIDI=1
CLIENT_ONLY=0

# ---------- Arguments ----------
while [[ $# -gt 0 ]]; do
    case "$1" in
        --skip-audio-midi) OPEN_AUDIO_MIDI=0; shift ;;
        --client) CLIENT_ONLY=1; shift ;;
        --help|-h) sed -n '2,38p' "$0"; exit 0 ;;
        *) echo "❌ Unknown argument: $1"; exit 2 ;;
    esac
done

# ---------- Output helpers ----------
say()  { printf "\033[1;36m▶\033[0m %s\n" "$*"; }
ok()   { printf "  \033[1;32m✓\033[0m %s\n" "$*"; }
warn() { printf "  \033[1;33m⚠\033[0m %s\n" "$*"; }
err()  { printf "  \033[1;31m✗\033[0m %s\n" "$*" >&2; }

# ---------- OS guard ----------
if [[ "$(uname -s)" != "Darwin" ]]; then
    err "This installer is macOS-only. On Linux use ./scripts/setup.sh."
    exit 1
fi
ARCH="$(uname -m)"
say "macOS detected ($ARCH)"

# ---------- Homebrew ----------
if ! command -v brew >/dev/null 2>&1; then
    err "Homebrew is not installed."
    echo "    Install it first (then re-run this script):"
    echo '    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'
    exit 1
fi
ok "Homebrew available"

brew_ensure_formula() {
    local name="$1"
    if brew list --formula --versions "$name" >/dev/null 2>&1; then
        ok "$name already installed"
    else
        say "Installing $name"
        brew install "$name"
        ok "$name installed"
    fi
}

brew_ensure_cask() {
    local name="$1"
    if brew list --cask --versions "$name" >/dev/null 2>&1; then
        ok "$name (cask) already installed"
    else
        say "Installing $name (may ask for your password — it installs an audio driver)"
        brew install "$name"
        ok "$name installed"
    fi
}

say "Installing the audio + Python toolchain via Homebrew"
brew_ensure_formula uv
brew_ensure_formula ffmpeg
[[ "$CLIENT_ONLY" == "1" ]] || brew_ensure_formula ffmpeg@7
brew_ensure_cask blackhole-2ch

# ---------- Python venv (delegates to the cross-platform setup) ----------
if [[ "$CLIENT_ONLY" == "1" ]]; then
    say "Creating the light client environment (.venv, no torch)"
    [[ -x "$REPO_ROOT/.venv/bin/python" ]] || uv venv --python 3.13 "$REPO_ROOT/.venv"
    uv pip install --python "$REPO_ROOT/.venv/bin/python" -r "$REPO_ROOT/requirements/client.in"
    ok "Client environment ready (jarvis-cli --record-only, jarvis-client)"
else
    say "Creating/syncing the Python environment (.venv)"
    "$REPO_ROOT/scripts/setup.sh"
fi

# ---------- MLX (Apple Silicon GPU transcription) ----------
if [[ "$CLIENT_ONLY" == "1" ]]; then
    :
elif [[ "$ARCH" == "arm64" ]]; then
    say "Apple Silicon: installing mlx-whisper (GPU transcription backend)"
    if uv pip install --python "$REPO_ROOT/.venv/bin/python" mlx-whisper >/dev/null 2>&1; then
        ok "mlx-whisper installed (use --whisper-backend mlx)"
    else
        warn "mlx-whisper install failed; Jarvis will fall back to CPU transcription"
    fi
else
    warn "Intel Mac: no MLX GPU path; transcription runs on CPU (--cpu)"
fi

# ---------- Detect avfoundation audio devices ----------
# `ffmpeg -list_devices true` prints the device table to stderr and exits
# non-zero on purpose (it never opens an input), so guard it.
avf_audio_list() {
    ffmpeg -hide_banner -f avfoundation -list_devices true -i "" 2>&1 || true
}

# Emits "<index>\t<name>" for each audio input device.
avf_parse_audio() {
    avf_audio_list | awk '
        /AVFoundation audio devices:/ { a=1; next }
        /AVFoundation video devices:/ { a=0 }
        a && /\] \[[0-9]+\]/ {
            idx=$0; sub(/.*\] \[/, "", idx); sub(/\].*/, "", idx)
            name=$0; sub(/.*\] \[[0-9]+\] /, "", name)
            print idx "\t" name
        }'
}

say "Detecting audio devices (avfoundation)"
AUDIO_TABLE="$(avf_parse_audio)"
if [[ -z "$AUDIO_TABLE" ]]; then
    warn "Could not read the avfoundation audio device list."
    warn "Grant microphone access to your terminal, then re-run, or set"
    warn "JARVIS_MIC / JARVIS_MONITOR by hand in $DEVICES_ENV."
else
    printf '%s\n' "$AUDIO_TABLE" | while IFS=$'\t' read -r i n; do
        printf "     [%s] %s\n" "$i" "$n"
    done
fi

pick_index() {
    # $1 = case-insensitive regex to match a device name; echoes its index.
    printf '%s\n' "$AUDIO_TABLE" | awk -F'\t' -v re="$1" '
        tolower($2) ~ tolower(re) { print $1; exit }'
}

BLACKHOLE_IDX="$(pick_index 'blackhole')"
MIC_IDX="$(pick_index 'microphone')"
if [[ -z "$MIC_IDX" ]]; then
    # Fall back to the first audio input that is NOT BlackHole.
    MIC_IDX="$(printf '%s\n' "$AUDIO_TABLE" | awk -F'\t' '
        tolower($2) !~ /blackhole/ { print $1; exit }')"
fi
[[ -z "$MIC_IDX" ]] && MIC_IDX="0"

# ---------- Write device + secrets config ----------
mkdir -p "$CONFIG_DIR"

{
    echo "# Auto-generated by scripts/setup-macos.sh — avfoundation device overrides."
    echo "# Re-run the installer after plugging/unplugging devices to refresh indices,"
    echo "# or edit these by hand. The launcher re-detects by name at runtime and only"
    echo "# uses these as a fallback/override."
    echo "export JARVIS_MIC=\":${MIC_IDX}\""
    if [[ -n "$BLACKHOLE_IDX" ]]; then
        echo "export JARVIS_MONITOR=\":${BLACKHOLE_IDX}\""
    else
        echo "# JARVIS_MONITOR unset: BlackHole was not detected. Install it and re-run,"
        echo "# or record mic-only (the launcher will add --no-system automatically)."
    fi
} > "$DEVICES_ENV"
ok "Wrote $DEVICES_ENV"

if [[ -n "$BLACKHOLE_IDX" ]]; then
    ok "Mic → :$MIC_IDX   ·   System (BlackHole) → :$BLACKHOLE_IDX"
else
    warn "BlackHole not detected yet (a reboot/login is sometimes needed after install)."
fi

if [[ ! -f "$SECRETS_ENV" ]]; then
    cat > "$SECRETS_ENV" <<'EOF'
# Jarvis secrets, sourced by the macOS launcher (jarvis-record).
# Uncomment and fill in what you use. On Linux these usually come from
# systemd/environment.d; on macOS this file is the simplest equivalent.
# export HF_TOKEN=hf_xxx              # diarization (pyannote/whisperx)
# export GEMINI_API_KEY=...           # summaries (if you use Gemini)
# export OPENAI_API_KEY=...           # summaries (if you use OpenAI-compatible)
EOF
    ok "Created secrets template $SECRETS_ENV (fill in HF_TOKEN / API keys)"
else
    ok "Secrets file already exists: $SECRETS_ENV"
fi

# ---------- Install the launcher ----------
if [[ ! -f "$LAUNCHER_SRC" ]]; then
    err "Launcher not found at $LAUNCHER_SRC (did the repo sync fully?)."
    exit 1
fi
chmod +x "$LAUNCHER_SRC"
mkdir -p "$BIN_DIR"
ln -sfn "$LAUNCHER_SRC" "$LAUNCHER_LINK"
ok "Launcher installed: $LAUNCHER_LINK → $LAUNCHER_SRC"

# ---------- Multi-Output Device guidance ----------
say "System audio routing (one-time manual step)"
cat <<EOF
  To BOTH hear a call and capture the other participants, macOS needs a
  Multi-Output Device that fans your output to your speakers AND BlackHole:

    1. In Audio MIDI Setup, click the '+' (bottom-left) → "Create Multi-Output Device".
    2. Tick BOTH your normal output (MacBook Speakers / headphones) and "BlackHole 2ch".
    3. Set your real output as the "Primary/Master" (so volume keys keep working).
    4. During a meeting, set macOS System Output (menu bar / Sound settings) to that
       Multi-Output Device. Jarvis reads the call audio from BlackHole.

  Your microphone stays untouched — the meeting app keeps using it directly.
EOF
if [[ $OPEN_AUDIO_MIDI -eq 1 ]]; then
    open -a "Audio MIDI Setup" 2>/dev/null || warn "Could not open Audio MIDI Setup automatically."
fi

# ---------- Hotkey instructions ----------
say "Bind a global shortcut (pick ONE)"
cat <<EOF

  The launcher opens a terminal window, records (Ctrl+C to stop), then runs
  speaker-labeling + summary + Obsidian export — same flow as Linux SUPER+R.
  Path to bind:  $LAUNCHER_LINK

  ── Option A · skhd (closest to your Hyprland config) ──────────────────────
    brew install koekeishiya/formulae/skhd
    mkdir -p ~/.config/skhd
    printf '%s\n' 'cmd + shift - r : $LAUNCHER_LINK' >> ~/.config/skhd/skhdrc
    skhd --start-service
    # Then: System Settings → Privacy & Security → Accessibility → enable skhd.

  ── Option B · Shortcuts.app (no extra install) ───────────────────────────
    1. Open Shortcuts.app → New Shortcut → add action "Run Shell Script".
    2. Shell: /bin/bash    Script:  $LAUNCHER_LINK
    3. Name it "Jarvis Record".
    4. Shortcut Details (ⓘ) → add a keyboard shortcut, e.g. ⌘⇧R.

  ── Option C · Raycast ─────────────────────────────────────────────────────
    1. Create a Script Command (bash) whose body is:  $LAUNCHER_LINK
    2. In Raycast, assign it a Hotkey (e.g. ⌘⇧R).

EOF

# ---------- Closing ----------
say "Bootstrap complete"
echo
echo "Next steps:"
echo "  1. Fill in secrets:            \$EDITOR $SECRETS_ENV"
echo "  2. Accept the pyannote terms (1 click each, free):"
echo "       https://hf.co/pyannote/segmentation-3.0"
echo "       https://hf.co/pyannote/speaker-diarization-3.1"
echo "       https://hf.co/pyannote/speaker-diarization-community-1"
echo "  3. Validate the install:       $REPO_ROOT/.venv/bin/python tools/doctor.py"
echo "  4. Test a recording by hand:   $LAUNCHER_LINK"
echo "     (the first run will ask macOS for Microphone permission)"
echo "  5. Bind the hotkey from one of the options above."
