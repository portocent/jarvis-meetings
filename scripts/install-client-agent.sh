#!/usr/bin/env bash
# Install the jarvis-client background agent (push pending sessions, watch
# their state on the server, notify, purge old local copies).
#   macOS → ~/Library/LaunchAgents/com.jarvis.client.plist (launchd)
#   Linux → ~/.config/systemd/user/jarvis-client-agent.service
# Usage: scripts/install-client-agent.sh [--uninstall]
set -euo pipefail
REPO_ROOT="$(cd -P "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="$REPO_ROOT/.venv/bin/python"
[[ -x "$PY" ]] || { echo "❌ $PY not found (create the venv first, see README: Cliente-servidor)"; exit 1; }

if [[ "$(uname)" == "Darwin" ]]; then
    PLIST="$HOME/Library/LaunchAgents/com.jarvis.client.plist"
    launchctl unload "$PLIST" 2>/dev/null || true
    if [[ "${1:-}" == "--uninstall" ]]; then rm -f "$PLIST"; echo "✓ removed"; exit 0; fi
    mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
    cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.jarvis.client</string>
  <key>ProgramArguments</key><array>
    <string>$PY</string><string>-m</string><string>jarvis.remote.client</string><string>agent</string>
  </array>
  <key>WorkingDirectory</key><string>$REPO_ROOT</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/jarvis-client.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/jarvis-client.log</string>
</dict></plist>
PL
    launchctl load "$PLIST"
    echo "✓ agent loaded (log: ~/Library/Logs/jarvis-client.log)"
else
    UNIT="$HOME/.config/systemd/user/jarvis-client-agent.service"
    if [[ "${1:-}" == "--uninstall" ]]; then
        systemctl --user disable --now jarvis-client-agent.service 2>/dev/null || true
        rm -f "$UNIT"; systemctl --user daemon-reload; echo "✓ removed"; exit 0
    fi
    mkdir -p "$(dirname "$UNIT")"
    cat > "$UNIT" <<UN
[Unit]
Description=Jarvis client agent (send recordings, follow them, notify)
After=network-online.target

[Service]
WorkingDirectory=$REPO_ROOT
ExecStart=$PY -m jarvis.remote.client agent
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
UN
    systemctl --user daemon-reload
    systemctl --user enable --now jarvis-client-agent.service
    echo "✓ agent running (journalctl --user -u jarvis-client-agent -f)"
fi
