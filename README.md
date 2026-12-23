# Jarvis

Jarvis records your meetings and turns each one into notes in an Obsidian
vault: a transcript with a name on every word, a summary, decisions, action
items and topics. It runs on your own machines. Only the summary step calls
an LLM, and you pick which one (a cloud API or a local model).

## What it does

1. **Records** your microphone and the system audio as two tracks, so your
   words and everyone else's never mix.
2. **Transcribes** on a GPU server: speech recognition (Qwen3-ASR), word
   timings (wav2vec2), and who spoke when (pyannote).
3. **Names the speakers.** Voices you named once are recognized in later
   meetings; you name the rest in a web panel.
4. **Summarizes** with an LLM: summary, decisions, action items, topics, and
   a living synthesis per topic across meetings.
5. **Exports** to Obsidian: a note per meeting, linked to its day, people,
   topics, projects and recurring meeting series.

Recording works on Linux and macOS, with no GPU and no torch. The heavy
work runs in one Docker container on a Linux machine with an NVIDIA GPU. The
two talk over [Tailscale](https://tailscale.com), a private network between
your machines: the client API needs a token, and the web panel checks who
you are.

## Requirements

| | Server | Client |
|---|---|---|
| OS | Linux with Docker (Compose 2.24 or newer) and the NVIDIA Container Toolkit | Linux (PipeWire or PulseAudio) or macOS |
| Hardware | An NVIDIA GPU with 12 GB of VRAM (peak use on a 39-minute meeting: 8.2 GB), or the CPU, slowly ([below](#without-a-gpu)) | Any |
| Disk | 13.5 GB for the image and 6.7 GB for the models | A few MB per meeting until it is sent |
| Other | A Hugging Face account (free), an LLM API key or a local model, and Tailscale for clients on other machines | `ffmpeg` (and `pactl` on Linux); on macOS, BlackHole (`scripts/setup-macos.sh` installs both) |

## Install the server

```bash
# 1. Get the code.
git clone https://github.com/portocent/jarvis-meetings jarvis && cd jarvis

# 2. Create the folders the container mounts (Docker would create them as root).
mkdir -p ~/Jarvis_Logs ~/Jarvis_Queue ~/Jarvis_Audio ~/obsidian_vault \
         ~/.config/jarvis ~/.config/environment.d \
         ~/.cache/huggingface ~/.cache/torch ~/.cache/jarvis

# 3. Secrets: a Hugging Face token and your LLM key (OpenRouter by default).
cat >> ~/.config/environment.d/jarvis.conf <<'KEYS'
HF_TOKEN=hf_...
OPENROUTER_API_KEY=sk-or-...
KEYS
chmod 600 ~/.config/environment.d/jarvis.conf

# 4. Settings for compose.
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # put it in JARVIS_TOKEN
$EDITOR .env                   # JARVIS_TOKEN, JARVIS_HOME (absolute), JARVIS_UID/GID

# 5. Accept the terms of the gated models (one click each, same HF account):
#    https://hf.co/pyannote/speaker-diarization-community-1
#    https://hf.co/pyannote/embedding

# 6. Build and start.
docker compose up -d --build
docker compose logs -f         # "listening on http://...:8765/"
```

Open **http://localhost:8765/**. The first transcription downloads the models
(6.7 GB). On a fresh install here, the build took 7 minutes, and the first
transcription of the 2-minute sample took 3, downloads included.

- **Another LLM** (OpenAI, a local Ollama, any OpenAI-compatible server):
  set `base_url`, `api_key_env` and `model` under `[llm.openai_compat]` in
  `~/.config/jarvis/config.toml`. See [docs/configuration.md](docs/configuration.md).
- **Clients on other machines need Tailscale.** Uncomment `COMPOSE_FILE` in
  `.env`: the server then listens on its Tailscale address too, and checks
  who each browser is. Only the owner of the machine gets into the panel;
  `allowed_logins` in `[server]` adds others. Without Tailscale the server
  listens only on `127.0.0.1`.
- **Updating:** `git pull && docker compose up -d --build`. Jobs that were
  running go back to the queue.

### Without a GPU

Add `docker-compose.cpu.yml` to `COMPOSE_FILE` in `.env` (the line is in
`.env.example`), and set `asr = "whisper"` under `[diarize.whisperx]` in
`~/.config/jarvis/config.toml`: Qwen3-ASR on the CPU is not measured. It is
slow. On a 24-thread Intel i7-13700K, the bench's 108 minutes of audio took
71 minutes (1.5× real time; two thirds of it is the diarization), so a
one-hour meeting takes about 40 minutes. Its quality is that of Whisper
turbo on the GPU: WER 22.7 %, DER 13.5 % on the AMI validation meetings.
In Docker with this overlay, one 33-minute meeting took 22 minutes, 2 % more
than outside it.

## Install a client

On each machine you record on:

```bash
git clone https://github.com/portocent/jarvis-meetings jarvis && cd jarvis
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e .
```

Then point it at the server in `~/.config/jarvis/config.toml`:

```toml
[client]
server_url = "http://<server>:8765"
token = "<the same JARVIS_TOKEN>"
```

Record with `./jarvis-cli --record-only --title "Weekly sync"`, and stop
with Ctrl+C: the client compresses the audio, sends it, and prints the link
to follow it. Without a network it keeps the recording in `~/Jarvis_Outbox`
and sends it later.

With the client agent installed (`scripts/install-client-agent.sh`), Jarvis
also asks «¿Grabar esta reunión?» when another program keeps the microphone
open, as a call does, and Jarvis is not recording. Its «Grabar» button starts
`jarvis-record`; it never records by itself. On Hyprland, a browser counts
only while a meeting window (Meet, Teams, Zoom, Webex, Jitsi...) is open, and
that window's title becomes the meeting's title. `ask_to_record = false` under
`[client]` turns it off.

[docs/client-server.md](docs/client-server.md) covers the rest: a global
shortcut, the background agent that notifies you, macOS audio routing, and
daily use of the panel. [examples/](examples/) has one person's setups
(a Mac client, an Omarchy desktop, a server that boots unattended).

## Your first meeting

No microphone needed: the repo has a two-minute clip of a public meeting
recording, with four speakers ([its source and license](examples/sample/ATTRIBUTION.md)).

1. Open the panel, expand **«Importar una grabación»** (the panel is in
   Spanish), pick `examples/sample/ami-IB4003-2min.flac`, set the language
   to English, and press **Importar**.
2. The meeting appears with its transcription step running. The first
   time, it waits for the model download.
3. Open **Etiquetar** (label), listen to each speaker's clips, give them
   names, and press **«Guardar y resumir»** (save and summarize).
4. The summary and the Obsidian notes appear in `~/obsidian_vault/Jarvis/`.

Next time those voices speak, Jarvis names them by itself.

## Models and licenses

The server downloads these from Hugging Face on first use:

| Model | Used for | Size | License |
|---|---|---|---|
| [Qwen3-ASR-1.7B](https://hf.co/Qwen/Qwen3-ASR-1.7B) | Speech recognition (default) | 4.4 GB | Apache 2.0 |
| [faster-whisper large-v3-turbo](https://hf.co/dropbox-dash/faster-whisper-large-v3-turbo) | Speech recognition (fallback) | 1.6 GB | MIT |
| wav2vec2 English (torchaudio `WAV2VEC2_ASR_BASE_960H`) | Word timings, English | 0.4 GB | MIT |
| wav2vec2 VoxPopuli (torchaudio, Spanish, French, German, Italian) | Word timings, those languages | 0.4 GB each | **CC BY-NC 4.0: non-commercial use only** |
| [pyannote speaker-diarization-community-1](https://hf.co/pyannote/speaker-diarization-community-1) | Who spoke when | 32 MB | CC BY 4.0 (gated) |
| [pyannote embedding](https://hf.co/pyannote/embedding) | Voice fingerprints | 92 MB | MIT (gated) |

Jarvis's own code is under the [MIT license](LICENSE).

## Quality

Measured on the [AMI meeting corpus](https://groups.inf.ed.ac.uk/ami/corpus/)
(English, four people in a room), test split, 13 meetings, 6.9 hours, with
the same word timings and diarization for every row. Lower is better:

| Speech recognition | WER (wrong words) | DER (wrong speaker time) | WDER (words with the wrong speaker) |
|---|---|---|---|
| **Qwen3-ASR (default)** | **21.1 %** | **15.6 %** | 10.9 % |
| Parakeet TDT 0.6B v3 (its own environment, not in the image) | 22.8 % | 15.6 % | 10.4 % |
| Whisper large-v3-turbo | 25.0 % | 15.6 % | 10.6 % |

Two limits:

- **Only English was measured.** Jarvis also transcribes Spanish, French,
  German and Italian, but no figure here covers them.
- **Only the server path was measured**: record on the client, transcribe on
  the server. The other modes are published as they are, without
  measurements: live transcription while recording (`--mode batch`), Whisper
  with MLX on a Mac, and `--diarize pyannote`.

The bench is in `tools/eval_bench.py`, and every run is a row in
[docs/bench/results.tsv](docs/bench/results.tsv).

## Where to go next

| To… | Read |
|---|---|
| Install on one machine without the server, or on macOS | [docs/install.md](docs/install.md) |
| Use the CLI: recording, bookmarks, outputs, every command | [docs/usage.md](docs/usage.md) |
| Configure: `config.toml`, the LLM, summaries | [docs/configuration.md](docs/configuration.md) |
| Understand diarization and voice fingerprints | [docs/diarization.md](docs/diarization.md) |
| Set up the Obsidian export and meeting series | [docs/obsidian.md](docs/obsidian.md) |
| Run the server and the clients | [docs/client-server.md](docs/client-server.md) |
| Fix a problem | [docs/troubleshooting.md](docs/troubleshooting.md) |
| Read the code: the flow of a meeting, module by module | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Contribute | [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) |

The design records under `docs/adr/` and `docs/designs/` are in Spanish.
