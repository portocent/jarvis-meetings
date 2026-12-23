#!/bin/bash
# Waybar indicator + controller for Jarvis.
#
#   jarvis_status.sh          → print JSON for Waybar (default).
#   jarvis_status.sh start    → start a recording in a terminal.
#   jarvis_status.sh stop     → stop the current recording (graceful).
#   jarvis_status.sh toggle   → start if idle, stop if recording.
#
# While recording it shows a mic icon + elapsed time; while Jarvis is
# post-processing it shows a spinner icon; otherwise it prints empty text
# (the module hides itself). State is the JSON written by
# jarvis.recording_state.

if [[ -n "${XDG_RUNTIME_DIR:-}" ]]; then
  state_file="$XDG_RUNTIME_DIR/jarvis/recording.json"
else
  state_file="${XDG_CACHE_HOME:-$HOME/.cache}/jarvis/recording.json"
fi

# --- read state ------------------------------------------------------------
read_state() {
  state=""; pid=""; started_at=""; session_id=""; mode=""
  [[ -f "$state_file" ]] || return
  local json
  json="$(cat "$state_file" 2>/dev/null)" || return
  state="$(jq -r '.state // empty' <<<"$json" 2>/dev/null)"
  pid="$(jq -r '.pid // empty' <<<"$json" 2>/dev/null)"
  started_at="$(jq -r '.started_at // empty' <<<"$json" 2>/dev/null)"
  session_id="$(jq -r '.session_id // empty' <<<"$json" 2>/dev/null)"
  mode="$(jq -r '.mode // empty' <<<"$json" 2>/dev/null)"
  # Ignore a stale flag left behind by a crash.
  if [[ -n "$pid" ]] && ! kill -0 "$pid" 2>/dev/null; then
    state=""
  fi
}

fmt_elapsed() {
  local now start secs h m s
  now="$(date +%s)"
  start="${1%.*}"
  secs=$(( now - start ))
  (( secs < 0 )) && secs=0
  h=$(( secs / 3600 )); m=$(( (secs % 3600) / 60 )); s=$(( secs % 60 ))
  if (( h > 0 )); then
    printf '%d:%02d:%02d' "$h" "$m" "$s"
  else
    printf '%d:%02d' "$m" "$s"
  fi
}

# --- actions ---------------------------------------------------------------
do_start() {
  read_state
  [[ -n "$state" ]] && exit 0  # already running/processing
  # Reuse the same launcher as the Super+R keybinding so devices, diarize
  # backend, env import and post-processing stay in a single place.
  setsid "$HOME/.local/bin/jarvis-record" >/dev/null 2>&1 &
  disown 2>/dev/null
}

do_stop() {
  read_state
  [[ -n "$pid" ]] && kill -INT "$pid" 2>/dev/null
}

case "${1:-}" in
  start) do_start; exit 0 ;;
  stop)  do_stop;  exit 0 ;;
  toggle)
    read_state
    if [[ -n "$state" ]]; then do_stop; else do_start; fi
    exit 0
    ;;
esac

# --- default: print JSON for Waybar ---------------------------------------
read_state

case "$state" in
  recording)
    elapsed="$(fmt_elapsed "${started_at:-0}")"
    tip="Jarvis grabando"
    [[ -n "$session_id" ]] && tip="$tip\n$session_id"
    [[ -n "$mode" ]] && tip="$tip\nmodo: $mode"
    tip="$tip\n$elapsed transcurrido\n\nClick der.: detener"
    printf '{"text": "󰍬 %s", "tooltip": "%s", "class": "recording"}\n' "$elapsed" "$tip"
    ;;
  processing)
    tip="Jarvis procesando (transcribiendo / diarizando)…"
    [[ -n "$session_id" ]] && tip="$tip\n$session_id"
    printf '{"text": "󰔟", "tooltip": "%s", "class": "processing"}\n' "$tip"
    ;;
  *)
    echo ""
    ;;
esac
