# Client-server: install and use

A machine with a GPU (called `pc` here) does the processing. Any other
machine in your Tailscale network (a MacBook, a Linux laptop, or the GPU
machine itself) only records and sends.

- **Design and decisions** (in Spanish): [adr/ADR-001-cliente-servidor.md](adr/ADR-001-cliente-servidor.md),
  [adr/PLAN-cliente-servidor.md](adr/PLAN-cliente-servidor.md) and
  [adr/review/RESOLUCION.md](adr/review/RESOLUCION.md) (the last one prevails).
- **Diagram:** [adr/arquitectura-cliente-servidor.html](adr/arquitectura-cliente-servidor.html).

## How it works

1. **Record.** The usual shortcut runs `jarvis-cli --record-only`. It records
   as always (microphone, system audio, bookmarks and title) but loads no
   model.
2. **Send.** When you stop, the client converts the audio to FLAC (lossless,
   35–50 % of the size), writes a `manifest.json` with the sha256 of each file
   and uploads it. Without a network, the recording waits in `~/Jarvis_Outbox`
   and the agent sends it later by itself.
3. **Queue.** The server checks every sha256 and only then accepts the session
   and queues it. There is **one worker**: one job at a time, highest priority
   first and, at equal priority, the oldest first.
4. **Steps:**

| Step | What it does | What comes next |
|---|---|---|
| Transcription | FLAC → WAV, then speech recognition, word timings, diarization and voice ID (the same as `--reprocess-whisperx`) | If voice ID recognized everyone → summary. If not → the labeling inbox |
| Labeling | You, on the web (`/label`) | "Guardar y resumir" (save and summarize) → summary, ahead in the queue |
| Summary | `re-finalize` with the names, then the LLM summary | → Obsidian |
| Obsidian | Exports the note to the vault | — |

Every step shows in the panel and can be run again. If you re-run the
transcription, the old names are kept in `*.speakers.toml.bak-<date>` and
voice ID fills in the known voices again.

## 1. The server (the GPU machine)

Once. The README's "Install (server)" has the same steps in short.

```bash
cd jarvis                      # the repo
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # → JARVIS_TOKEN
$EDITOR .env                   # JARVIS_TOKEN, JARVIS_HOME, JARVIS_UID/GID, JARVIS_PORT

docker compose build           # the image is about 13.5 GB (CUDA, torch, the ML stack)
docker compose up -d
docker compose logs -f         # should show "listening on http://<tailscale-ip>:<port>/"
```

Then open **http://pc:\<port\>/** from any browser in your Tailscale network.

- **Port:** `JARVIS_PORT` in `.env` (default 8765), or `--port`. If another
  program uses 8765, pick another, and use the same in the clients'
  `server_url`.
- **Starting by itself after a power cut.** The container has
  `restart: unless-stopped`, but it only comes back if the Docker daemon
  starts. See [../examples/unattended-boot.md](../examples/unattended-boot.md)
  for one machine's setup (BIOS, `docker.service`, disk unlock with TPM2).
- **Who can open the web panel:** the machine itself (`127.0.0.1`), always.
  From Tailscale, only the owner of the node, checked with `whois`. To let
  another user in, add them to `allowed_logins` in `[server]` of
  `config.toml`.
- **A busy GPU:** if another program (a game, a local LLM) leaves less than
  6 GB free on the GPU, transcriptions wait in the queue and start by
  themselves when it frees up. The other steps (summaries, labels, Obsidian)
  go on. The panel shows it at the top. The threshold is `gpu_min_free_gb` in
  `[server]` (0 = never wait).
- **Updating the code:** `docker compose build && docker compose up -d`. Only
  the code layer is rebuilt. Jobs that were running go back to the queue at
  start.
- **Volumes** are mounted **at the same path** as on the host (`~/Jarvis_Logs`,
  `~/.config/jarvis`, the vault, the model caches, the audio archive), with
  `HOME` pointing at your home, so the paths in `config.toml` mean the same
  inside and outside the container.
- **Secrets:** `HF_TOKEN` and the LLM key are read from
  `~/.config/environment.d/jarvis.conf` (or `JARVIS_SECRETS_FILE`).

## 2. A client on the GPU machine itself

Add this to `~/.config/jarvis/config.toml`:

```toml
[client]
server_url = "http://127.0.0.1:8765"
token = "<the same JARVIS_TOKEN>"
```

Point your shortcut at the repo's launcher, which already has the client mode:

```bash
ln -sf "$PWD/scripts/jarvis-record-linux" ~/.local/bin/jarvis-record
```

- When you stop recording, instead of opening the terminal labeler it sends
  the recording and tells you where to follow it.
- `JARVIS_LOCAL=1 jarvis-record` forces the all-local flow. **Careful:** that
  mode uses the GPU outside the queue.
- Optional: `scripts/install-client-agent.sh` installs the agent, which
  notifies you (`notify-send`) when a meeting is ready to label or done.
  It also asks «¿Grabar esta reunión?» when another program keeps the
  microphone open for 3 s and Jarvis is not recording, with a «Grabar»
  button that runs `jarvis-record`. It asks once per call, and never records
  by itself. Dictation tools (voxtype) and recorders do not count. A
  browser counts only while a meeting window is open (Meet, Teams, Zoom,
  Webex, Jitsi, Whereby, a Slack huddle); the window's title, without the
  browser's name, becomes the meeting's title, so Jarvis does not ask for one
  at the end. For another platform, add a word of its window title or its
  web app's address to `[client] meeting_windows = ["meet.example.com"]`.

### Another Linux machine (a laptop)

The same launcher works on any Linux with PipeWire. It uses the headset in
`JARVIS_PREFERRED_MIC` / `JARVIS_PREFERRED_MONITOR` when it is plugged in;
otherwise `[audio] mic_device_name` / `monitor_device_name` from
`config.toml`, or the default devices. The terminal comes from
`JARVIS_TERMINAL` (see [../examples/omarchy/README.md](../examples/omarchy/README.md)).

```bash
git clone https://github.com/portocent/jarvis-meetings jarvis && cd jarvis
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e .
# a light environment: numpy + httpx + rich, no torch. Needs ffmpeg and pactl.
ln -sf "$PWD/scripts/jarvis-record-linux" ~/.local/bin/jarvis-record
scripts/install-client-agent.sh       # journalctl --user -u jarvis-client-agent -f
```

In `~/.config/jarvis/config.toml`:

```toml
[client]
server_url = "http://pc:8765"
token = "<the same JARVIS_TOKEN>"
```

## 3. A client on a Mac

```bash
git clone https://github.com/portocent/jarvis-meetings jarvis && cd jarvis
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e .
ln -s "$PWD/scripts/jarvis-record-macos" ~/.local/bin/jarvis-record
```

`scripts/setup-macos.sh --client` does the same and also installs
`ffmpeg` and BlackHole. Add to `~/.config/jarvis/config.toml`:

```toml
[client]
server_url = "http://pc:8765"
token = "<the same JARVIS_TOKEN>"
# outbox_dir = "~/Jarvis_Outbox"   # where unsent recordings wait
# keep_days = 7                    # days the FLACs are kept after processing
# ask_to_record = true             # the agent asks to record when the mic is in use
```

Install the agent (a LaunchAgent: it sends what is pending, follows the
status, notifies, and deletes old copies and those of sessions deleted in the
panel). It also shows a «¿Grabar esta reunión?» dialog when a program keeps
the microphone open and Jarvis is not recording. The Mac does not say which
program it is, and «Grabar» runs `~/.local/bin/jarvis-record`:

```bash
scripts/install-client-agent.sh       # log in ~/Library/Logs/jarvis-client.log
```

**When recording, the launcher:**
- Enters the repo before its checks (the terminal opens in `$HOME`, where
  `jarvis` cannot be imported).
- If the saved microphone (`mic_device_name`) is not connected, records with
  the built-in one and says so, instead of aborting.
- Switches the system output to "Jarvis Multi-Output", **rebuilt on every
  session** around the active output (speakers, headphones or AirPods), and
  restores it at the end.

[../examples/mac-client.md](../examples/mac-client.md) shows one Mac's setup,
with a global shortcut.

**Echo:** without a headset, the microphone picks up what the speakers play,
so the others' voices land on your track too. Use a headset; Jarvis does no
echo cancellation.

## 4. Daily use

The panel is in Spanish; the button names are quoted as they appear.

| I want to… | Where |
|---|---|
| See every meeting and its step | `http://pc:<port>/` (filters: to label, running, failed) |
| Name the speakers | **Etiquetar** → the meeting → listen to clips → "Guardar y resumir" (or "Guardar para luego"). **Unknown** marks someone who cannot be identified |
| Rebuild the voice fingerprints (after fixing old labels) | **Etiquetar** → "Reconstruir huellas de voz". Uses the archived audio too; if someone would lose their fingerprint it saves nothing, and before saving it leaves `voices.bak-<date>` |
| Assign meetings without a workstream | **Organizar** → "Asignar automáticamente" (it assigns only if the model gives the same hub 3 times) or each meeting's drop-down |
| Create a workstream the automatic pass suggests | **Organizar** → "Workstreams nuevos sugeridos": every field is editable; the people come from `people.toml` |
| Delete a meeting (a test, say) | The meeting's page → "Borrar sesión". It goes to `sessions/.trash/` (recoverable); the Obsidian note is not touched |
| Run a step again | The meeting's page → the step's button |
| See what is running and its live log | **Cola** |
| Raise or lower a priority, remove a job, pause the queue | **Cola** |
| Read the vault from a phone, a tablet or a machine without the vault | **Vault** (read-only, with wikilinks and backlinks) |
| Fix a line said by someone else, a wrong word, or noise | The session's page, **Corregir líneas**: change who said it, its text, or hide it, then **Aplicar** to redo the summary and the note. The transcript as transcribed is kept |
| Ask a meeting something (what was decided on X, who owns Y) | The session's page, **Preguntar a esta reunión**: the summary's model answers from the transcript and your notes, citing the minute of each point; click a minute to hear it. Questions and answers stay in `<id>.asks.json` (the last 20). The transcript goes to the same model as the summary, nowhere else |
| Send a meeting's summary to someone | The session's page, **Compartir**: title, date, attendees, summary, decisions and action items, formatted as the mail will look; you can edit it in place. **Copiar** copies it with its format; **Correo** copies it and opens a draft with the subject, where you paste it (a `mailto:` link cannot carry formatting). The transcript only if you tick it |
| Listen to a moment of a meeting | **Vault**, the meeting's note: a click on a transcript time plays both tracks from there, while the server still has the audio |
| See my meetings' status from a terminal | `jarvis-client status` |
| Open the panel | `jarvis-client open [session_id]` |
| Send what is pending now | `jarvis-client push` |

## 5. Common problems

| Symptom | Cause and fix |
|---|---|
| "Server not reachable" when recording ends | The server is off or not on Tailscale. The recording stays in `~/Jarvis_Outbox` and the agent sends it when the connection is back. |
| Transcription fails with "no speech found" | The audio is silent. Check that BlackHole or the monitor are routed. |
| The panel answers 403 | You come from a Tailscale user who is not in `allowed_logins`. |
| The panel answers 421 | You use a host name the server does not know. Use the machine's Tailscale name or IP, or add the name to `JARVIS_ALLOWED_HOSTS`. |
| The Mac's audio is silent while recording | "Jarvis Multi-Output" was built around another output. It is rebuilt each session; if it happens again, check its devices in Audio MIDI Setup. |
| An old meeting's clips do not play | Its audio is in the archive (`audio_archive_dir`): check that the disk is mounted on the server. |
