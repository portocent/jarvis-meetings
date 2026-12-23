# One Mac as a recording client (example)

How the author's MacBook (no GPU) was set up to record meetings and send them
to the GPU machine at home (`pc`, Linux). The general guide is
[../docs/client-server.md](../docs/client-server.md); this page adds the
order of the steps on a Mac that already has a local Jarvis, and the global
shortcut.

## 0. First, do not break what works

If the Mac has scripts that **detect meetings and start a recording by
themselves**, find them before changing anything:

```bash
ls -la ~/.local/bin | grep -i jarvis
grep -rl "jarvis" ~/Library/LaunchAgents ~/.hammerspoon ~/.config/skhd ~/.skhdrc ~/.config/raycast 2>/dev/null
crontab -l 2>/dev/null | grep -i jarvis
readlink ~/.local/bin/jarvis-record
```

Write down what each one runs (the launcher path, variables such as
`JARVIS_TITLE`, how they stop the recording) and **leave them alone**. They
keep calling `~/.local/bin/jarvis-record`; only the target of that link
changes, and that is undone in a second.

## 1. A separate clone

```bash
git clone https://github.com/portocent/jarvis-meetings jarvis-client && cd jarvis-client
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e .
.venv/bin/python -c "import jarvis.remote.client, httpx, rich; print('ok')"
```

A light venv of its own (numpy, httpx, rich, no torch); it shares nothing
with a local Jarvis.

## 2. Configuration

Add to `~/.config/jarvis/config.toml` (an older local Jarvis only says
"unknown section ignored"):

```toml
[client]
server_url = "http://pc:8765"
token = "<JARVIS_TOKEN from the server's .env>"
```

Check it: `.venv/bin/python -m jarvis.remote.client status`.

## 3. A manual test before changing the shortcut

```bash
./jarvis-cli --no-confirm --record-only --title "mac test"     # 1-2 min; talk, play audio; Ctrl+C
```

It should compress to FLAC, upload and print the URL. Open
`http://pc:8765/` and follow the session: transcription, labeling, summary.

## 4. Switch the launcher (reversible)

```bash
ls -la ~/.local/bin/jarvis-record        # where it points today
ln -sf "$PWD/scripts/jarvis-record-macos" ~/.local/bin/jarvis-record
```

- The shortcut and any automatic scripts now use the client mode unchanged.
- To go back, point the link at the old launcher again.
- `JARVIS_LOCAL=1` forces the local flow (MLX on the Mac) if the server does
  not answer.

Check that the launcher keeps `JARVIS_TITLE` and whatever your automatic
scripts pass. If they pass the title another way, adapt
`scripts/jarvis-record-macos`, not the automatic script.

## 5. The background agent

```bash
scripts/install-client-agent.sh       # a LaunchAgent; log in ~/Library/Logs/jarvis-client.log
```

## 6. A global shortcut (Option+R)

The author's window manager, OmniWM, has a hotkey
(`~/.config/omniwm/settings.luau`) that opens `~/Applications/Jarvis
Grabar.app`, a tiny app that runs `~/.local/bin/jarvis-record`. Terminal
opens, and Ctrl+C stops the recording. Cmd+R is avoided because it is
"reload" in browsers and "Reply" in Outlook. Any launcher that can run a
command works the same (skhd, Raycast, Hammerspoon).

## 7. Tests before relying on it

1. A real meeting on the home network → label from the Mac's browser → the
   summary has the right owners.
2. The same with the Mac on a **phone hotspot**.
3. Record with no network → the session waits in `~/Jarvis_Outbox` → when the
   network is back, the agent sends it.
4. A meeting started **by the automatic scripts**, not by hand.

## The client-server code

| File | What it does |
|---|---|
| `jarvis/cli.py` | The `--record-only` flag and `_apply_record_only()`; at close it calls `remote.client.hand_off` |
| `jarvis/remote/protocol.py` | The manifest, sha256, allowed file names |
| `jarvis/remote/settings.py` | `[server]` / `[client]` in `config.toml`, plus `JARVIS_*` environment variables |
| `jarvis/remote/client.py` | Packing, uploading, `push` / `status` / `open` / `agent`, notifications |
| `jarvis/remote/server.py` | HTTP, authentication (token, Host, Origin, `whois`), routes |
| `jarvis/remote/store.py` | SQLite: the jobs and where each session came from |
| `jarvis/remote/pipeline.py` | What comes next, and each step's status derived from the files |
| `jarvis/remote/worker.py` | One worker; each job is a subprocess in its own process group |
| `jarvis/remote/tasks.py` | The actions: transcribe, apply_labels, summarize, export, set_title, learn_voices |
| `jarvis/remote/web/` | Jinja2 templates, the labeler, the vault viewer, CSS/JS |
| `docker/Dockerfile.server`, `docker-compose.yml` | The GPU container, volumes at the same path as on the host |
| `scripts/jarvis-record-macos`, `scripts/jarvis-record-linux` | Launchers with the client mode when `[client] server_url` is set |
| `scripts/install-client-agent.sh` | A LaunchAgent (Mac) or a systemd user service (Linux) |
| `tests/remote/` | Tests of the queue, the worker, the server and the viewer |
