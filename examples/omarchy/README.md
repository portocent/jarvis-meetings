# Omarchy integration (example)

How the author starts and watches recordings on [Omarchy](https://omarchy.org)
(Hyprland). Nothing here is needed to run Jarvis; copy what fits your desktop.

## Start a recording with a key

Link the launcher once, from the repo root:

```sh
ln -s "$PWD/scripts/jarvis-record-linux" ~/.local/bin/jarvis-record
```

Then bind a key in `~/.config/hypr/bindings.conf`:

```ini
bindd = SUPER, R, Jarvis record, exec, ~/.local/bin/jarvis-record
```

The launcher opens a terminal window that records and, at the end, labels
speakers and summarizes. It reads these optional variables, for example from
`~/.config/environment.d/jarvis.conf`:

| Variable | Meaning |
|---|---|
| `JARVIS_PREFERRED_MIC`, `JARVIS_PREFERRED_MONITOR` | PipeWire names of a headset's mic and output (`pactl list short sources`). Used only while that mic is plugged in. |
| `JARVIS_TERMINAL` | The terminal command, ending with its "run this" flag, e.g. `kitty -e`. Default: Ghostty through `uwsm-app`, else `$TERMINAL -e`, else `xterm -e`. |
| `JARVIS_PYTHON` | The Python to use, when the repo has no `.venv`. |

## A bar indicator

`jarvis_status.sh` prints the recording state for the bar (a mic icon and the
elapsed time while recording, a spinner while processing) and starts or stops
a recording on click. Copy it to `~/.config/omarchy/bar/scripts/` and add a
command widget to `~/.config/omarchy/shell.json`:

```json
{
  "exec": "~/.config/omarchy/bar/scripts/jarvis_status.sh",
  "id": "jarvis",
  "interval": 1,
  "onClick": "~/.config/omarchy/bar/scripts/jarvis_status.sh toggle",
  "onRightClick": "~/.config/omarchy/bar/scripts/jarvis_status.sh stop",
  "type": "command"
}
```

## Record when you join a meeting from the calendar

The next-event bar widget (`tobiasz-p.next-event`) runs its `browserCommand`
as `<command> '<url>' '<title>'` when you join a meeting. Point it at a small
script of your own that opens the URL in the browser and then starts the
recording with the event's title:

```sh
JARVIS_TITLE="$2" setsid ~/.local/bin/jarvis-record >/dev/null 2>&1 &
```

```sh
omarchy bar set tobiasz-p.next-event browserCommand ~/.local/bin/jarvis-join-meeting
```

With a title set, Jarvis does not ask for one when the recording ends.
