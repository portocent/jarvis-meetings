# Architecture

Jarvis has two halves that share one package, `jarvis/`:

- **The recording client** (`jarvis-cli --record-only`, `jarvis-client`):
  records your microphone and the system audio into two WAV files and sends
  the session to the server. It needs no GPU and no torch.
- **The server** (`jarvis-server`, in Docker on a machine with a GPU): a
  queue that transcribes, labels speakers, summarizes and exports each
  session, and a web panel to follow and label them.

`jarvis-cli` without `--record-only` can also run the whole pipeline on one
machine, without the server.

## The flow of a meeting

| Step | What happens | Where |
|---|---|---|
| Record | Two `ffmpeg` processes write the mic and the system audio (`<id>.mic.wav`, `<id>.others.wav`). | `record_session.py`, `capture.py`, `detect.py`, `macos_audio.py` |
| Send | The client uploads the session; the server stores it and queues `transcribe`. | `remote/client.py`, `remote/server.py`, `remote/store.py` |
| Transcribe | One subprocess per WAV: speech recognition (Qwen3-ASR by default), word timings (wav2vec2), speaker diarization (pyannote) and a speaker per word. | `diarize_whisperx.py` → `tools/run_whisperx.py`, `tools/asr_qwen3.py` |
| Recognize voices | Each speaker's voice is compared with the voices you already named; known ones get their name. | `voiceid.py`, `people.py` |
| Label | You name the remaining speakers, in the web panel or the terminal. | `remote/web/labeler.py`, `label_speakers.py` |
| Summarize | An LLM writes the summary, decisions, action items and topics, then updates each topic's synthesis and picks the meeting's workstream. | `pipelines/summarize.py`, `pipelines/topic_synthesis.py`, `pipelines/workstream.py`, `llm/` |
| Export | Notes for the meeting, its day, people, topics, projects and workstream in the Obsidian vault. | `export_obsidian.py`, `obsidian/` |

The server runs one job at a time (`remote/worker.py`), each in its own
process (`remote/tasks.py`). `remote/pipeline.py` decides what comes next:
`transcribe` → `summarize` when every voice was recognized, otherwise it
waits for labels; `apply_labels` → `summarize` → `export`.

## Where the time goes

A 39-minute meeting on the author's GPU PC, measured on 2026-12-22
(`docs/bench/results.tsv`, the baseline rows):

| Phase | Time |
|---|---|
| Speech recognition (Qwen3-ASR) | ~47 s |
| Speaker diarization | ~41 s |
| Word alignment | ~12 s |
| Loading Python libraries and the rest | ~4 s |
| **Total** | **~104 s** |

Almost all of it is GPU work. When the GPU has 8.5 GB free, the diarization
runs while Qwen3-ASR transcribes, in its own process: the meeting then takes
about 91 s instead of 97 s (bench rows "3e"). Otherwise the phases run one
after another.

## The package

| Path | What it holds |
|---|---|
| `cli.py`, `cli_args.py`, `cli_modes.py`, `record_session.py` | The `jarvis-cli` entry point, its argument parser, the modes that run and exit, and a recording session (prepare, wait, close). |
| `commands/` | One module per group of CLI commands (sessions, people, voices, Obsidian, AI, diarization). |
| `config.py`, `configfile.py` | The configuration dataclasses with their defaults, and the loader of `config.toml`. |
| `capture.py`, `detect.py`, `macos_audio.py`, `mic_watch.py` | Recording: the `ffmpeg` processes, audio devices, macOS routing, and the "record this meeting?" question that the client agent asks (Linux and macOS). |
| `transcribe.py`, `whisper_backends/` | Live transcription during recording (`--mode batch`), with faster-whisper or MLX. |
| `diarize.py`, `diarize_whisperx.py`, `diarize_pyannote.py`, `reprocess.py` | Transcription and diarization at close, and re-running them on an old session. |
| `voiceid.py`, `people.py`, `label_speakers.py` | Voice fingerprints, the people catalog, and the terminal labeler. |
| `storage.py`, `recovery.py`, `recording_state.py` | Session files (JSON, TXT, SRT, MD), recovery of crashed sessions, and the "recording now" flag for status bars. |
| `llm/`, `skills/`, `pipelines/` | The LLM client, the Markdown prompts, and the post-session passes. |
| `export_obsidian.py`, `obsidian/` | The vault exporter: `export_obsidian.py` exports a session or all of them; `obsidian/` has one module per note type (`meeting`, `person`, `daily`, `topic`, `project`, `architecture`, `ledger`, `index`). |
| `remote/` | The server, the client, the job queue and the web panel. |

`tools/` holds the transcription runner and the bench (see
[`tools/README.md`](../tools/README.md)).

## The large files

Ten files pass 800 lines and stay whole, because each does one job:

| File | Its one job |
|---|---|
| `label_speakers.py` | The terminal labeler: plays each speaker's clips, takes names, writes `<id>.speakers.toml`. |
| `voiceid.py` | Voice fingerprints: the store of named voices, matching new speakers against it, and `--learn-voices`. |
| `pipelines/summarize.py` | The summary pass: builds the prompt from the transcript, calls the LLM, validates and writes the JSON outputs. |
| `storage.py` | Writing and reading a session's files, and migrating old layouts. |
| `configfile.py` | Reading `config.toml` onto the dataclasses, with a warning for each unknown or invalid key. |
| `config.py` | Every setting with its default and the reason for it. |
| `capture.py` | Two parallel `ffmpeg` recordings with voice detection per stream. |
| `remote/server.py` | The HTTP server: the client API, the web panel, the access rules. |
| `record_session.py` | A recording session: the prompts and devices, the capture, and the close (transcribe, diarize, finalize, hand off or summarize). |
| `export_obsidian.py` | Exporting one session, or all of them, to the vault; the note types live in `obsidian/`. |
