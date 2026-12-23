> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Zoom-Out Review: PLAN-cliente-servidor.md (v3)

Reviewer: Skeptical Architect (Zoom Out Goldfish). Mode: REVIEW.
Inputs: `docs/adr/PLAN-cliente-servidor.md`, `docs/adr/ADR-001-cliente-servidor.md`, and the code in `jarvis/`.
Fixed constraints (from the user): Docker server, the app's own HTTP, a web UI to see and re-run every step, web speaker labeling, port as a parameter, a deadline of 2026-12-26 (code freeze 12-23).

## Verdict

**The objective is clear and the core direction is sound.** The plan runs existing `jarvis-cli` commands in subprocesses, keeps files in `~/Jarvis_Logs`, and keeps the local flow as a fallback (`JARVIS_LOCAL=1`). That is the right backbone.

**But the plan is about 3x bigger than the trip needs, and three of its parts copy things the codebase or the platform already does.** The ADR estimated about 350 new lines. The plan now has about 2,000 lines plus tests, to be written in 20 days. The "must have" set (tasks 1-9) includes the most complex parts: priority, pause, two parallel workers, seven step states with staleness rules, and a step-state table. The cut order only removes the cheap items (vault viewer, Mac agent).

Pass with changes. Blockers: B1 and B2. Majors: M1 to M6.

---

## Blockers

### B1. The client records with a new recorder, but the existing CLI already records without a model
- **Severity:** Blocker
- **Scope:** §3.6, §4 (table row "Grabar"), §6 (`client.py` "record", "No se toca `cli.py`"), task 8.
- **Rationale:** `jarvis-cli --mode single` with `diarize.backend = "whisperx"` already records with no live model (`_skip_live_whisper`, `jarvis/cli.py:740`). That path already handles device selection and checks, macOS audio routing (`macos_audio`), the bookmark FIFO and `SIGUSR1` (`BookmarkListener`), the silence watchdog, `recording_state`, the title prompt at close, and `SessionWriter` metadata. All of that lives in `cli.py` (2,350 lines). The rule "do not touch `cli.py`" forces `client.py record` to build all of it again in a 250-line budget, or to lose features the user relies on. This is the biggest reinvention risk in the plan, and it sits on the trip's critical path.
- **Simpler:** add one branch to the close path of `cli.py`. When `[client] server_url` is set, stop after capture stops and the metadata is finalized. Skip diarize, summarize and export, put the session folder in the outbox, and return. `jarvis-client` then only needs `push`, `status` and `open`. Recording code stays in one place, and the macOS recording that "is already tested" (ADR) stays tested.

### B2. The manifest and `retranscribe_session(meta=…)` copy what `--reprocess-whisperx` already keeps
- **Severity:** Blocker (together with B1, it decides what the client sends)
- **Scope:** §2 step 2, §6 (`recovery.py` change, `protocol.py`), §7, task 5.
- **Rationale:** `reprocess_session_with_whisperx` (`jarvis/reprocess.py:197`) already reads `<id>.json` and keeps `metadata` (title, language, started_at, devices) and `bookmarks`. It also makes a `.json.bak`. With B1, the client already writes that `<id>.json` at close. So the server can run `jarvis-cli --reprocess-whisperx <id>` with no change to `recovery.py`. The manifest then shrinks to a list of files with their size and sha256. Title, language, bookmarks, devices and capture metrics already travel in `<id>.json`. One schema fewer, one code change fewer, and one fewer place where metadata can drift. The plan's step 2 names both `retranscribe_session` and `--reprocess-whisperx`. Choose `--reprocess-whisperx`.
- **Gap found while checking this:** the plan never says who decodes FLAC to WAV on the server. `retranscribe_session` and `reprocess` both look for `<id>.mic.wav` and `<id>.others.wav`. ADR v1 had this step ("Descomprimir FLAC → WAV"); the plan v3 dropped it. Add it to the commit step (one `ffmpeg` call per track, the same pattern as `handle_restore_audio` in `commands/sessions.py:423`).

---

## Major

### M1. Step state is stored twice: in SQLite and in the session files
- **Severity:** Major
- **Scope:** §3.1 ("Sesiones antiguas" import), §5 (`steps` table), §2 (staleness table), `store.py` (220 lines).
- **Rationale:** the session files already show the truth. `storage.list_sessions` (`jarvis/storage.py:834`) already works out `labeled` (`_session_is_labeled`) and `summarized`, and `--list-sessions` prints them. The `steps` table copies that state. It goes wrong as soon as anything acts outside the server: the terminal labeler, an agent running `jarvis-cli` on the PC, a manual `--re-finalize`, or a restored backup. The one-time "import history on first start" exists only because of this copy, and it is not one-time in practice: the copy drifts again every time.
- **Simpler:** keep SQLite only for **jobs** (queue, log path, pid, result, history). Work out each step's state from the files each time a page loads, plus the job table for `en_cola`, `en_curso` and `fallido`. "Desactualizado" is a file-age check (the transcript is newer than the summary, the summary is newer than the note). The summarize step already skips work through `summary.hash` (`pipelines/summarize.py:13`). This deletes the history import, most of `pipeline.py`'s staleness rules, and a whole class of drift bugs.

### M2. Two parallel workers, priority and pause: speed work with no proven need, and it adds write races
- **Severity:** Major
- **Scope:** §2 ("Tres colas"), §3.3, §5 (`queues`, `prioridad`), §13 ("Prioridad y pausa: antes del viaje"), tasks 4 and 6, the worker tests.
- **Rationale:** one user makes about 1-4 meetings a day. A 1-hour WhisperX run on an RTX 4070 takes minutes, and a summary waits a few minutes at most. The "Ligera" worker saves minutes on a flow where the human labeling step already waits hours. It also lets two jobs and the web labeler touch the same files at once: `people.toml` (`save_people`: read, change, then atomic replace, so the last writer wins and the other change is lost), the voice store (`_enroll_voice` vs `--learn-voices`), and shared vault notes written by `--export-obsidian`. Priority up/down and pause are features nobody needs for a queue that usually holds 0-2 jobs. "Pause because I need the GPU" is rare, and `docker compose stop` does it.
- **Simpler:** one FIFO worker and one queue, with cancel kept (it is just ending the subprocess). Add a second worker after the trip only if waiting turns out to be a real problem. If the user insists on keeping pause, it is one flag the worker checks. Drop priority.

### M3. Two auth systems plus a socket mount, when Tailscale already provides this
- **Severity:** Major
- **Scope:** §5b ("Red", "Identidad"), §6 `server.py`, §8, §9 (`bind`, `allowed_logins`), the Web tests.
- **Rationale:** the plan builds a bearer token for the API, a `whois` lookup over the tailscaled socket mounted into the container, a check against `allowed_logins`, `Origin` checks, binding to the `tailscale0` IP, and `network_mode: host` (whose stated reason is that `whois` needs the real client IP). The only threat named is one device from another user (`phone`).
- **Simpler (pick one):**
  - (a) A **Tailscale ACL** in the admin console that blocks `phone` (or that user) from `pc`. No code. Keep the bearer token for the API.
  - (b) **`tailscale serve`** on the host, proxying to `127.0.0.1:<port>`. It adds the `Tailscale-User-Login` header and gives HTTPS. The server reads one header and never needs the socket, `whois` code, interface binding, or host networking for identity.
  - Either way, keep a CSRF defence on POSTs (Origin or SameSite), because the panel triggers GPU jobs.

### M4. Hand-written HTTP framework when better options are already installed
- **Severity:** Major
- **Scope:** §3 ("HTML generado en el servidor"), §6 (`server.py` 250, `web/*` 970 lines), §10 ("HTML… se escapa siempre").
- **Rationale:** `ThreadingHTTPServer` gives no routing, no form or multipart parsing, no streaming of a 2 GB `PUT`, no `Range` support for the audio players, and no templates. All of that becomes custom code. The "no new dependency" argument came from ADR v1, when the server ran on the bare host. In a Docker image of about 7 GB that already contains torch, one more small library costs nothing. **Jinja2 is already in the server environment** (torch depends on it), and its autoescape replaces "escape everything by hand" with "escaped by default". `aiohttp` is also present in the current venv (pulled in by another package). If you use either one, declare it in `[server]` and do not rely on it arriving through another package.
- **Simpler:** keep the stdlib server if you want, but at minimum render with Jinja2 (autoescape on). Or use one small declared web library and delete the hand-written routing and parsing.

### M5. Reuse more of `label_speakers.py` than just the save function
- **Severity:** Major
- **Scope:** §3.4, §6 (`label_speakers.py` change, `web/labeler.py` 220 lines).
- **Rationale:** the web labeler needs exactly what these functions already compute: `load_session`, `aggregate_speakers`, `select_top_fragments(n=10)`, `read_speakers_toml` / `write_speakers_toml`, the voice scores (`_voice_scores_for`, `_auto_prefill_unassigned`), `_assign_name` + `_enroll_voice` + `_flush_people`, and `_run_refinalize`. Most of these are methods on the terminal UI class. The refactor should move the **non-UI logic** (scores, assigning, enrolling, saving) into plain functions that both UIs call. Pulling out only "save one name" will copy the suggestion and voice-score logic into the web code, and the two copies will drift apart.
- **"Skip labeling when voiceid knows everyone"** needs no new rule: `auto_match_session` already writes high-confidence names to `speakers.toml` (threshold `voiceid.threshold = 0.80`), and `_session_is_labeled` already says whether anything is still unknown. The plan's §14 says the same thing; make sure the code reuses these functions.

### M6. Container paths: `Path.home()` and the mount targets are not specified
- **Severity:** Major (a real risk under the user's Docker decision)
- **Scope:** §5b ("Volúmenes", "Usuario").
- **Rationale:** `jarvis/config.py:15` sets `HOME = Path.home()`, and the config uses `~/...` paths. In the container, UID 1000 with no home of its own resolves `~` to something other than `/home/<user>`. Then session paths, vault paths, `.bak` files, and any absolute path written into JSON or notes differ between the host (labeler, agents, the PC client) and the container. The plan lists the volumes but not where they mount.
- **Fix (one line in the plan):** mount every volume at **the same absolute path** as on the host, and set `HOME=/home/<user>` in the compose file. Add to the container test that a path written inside the container opens on the host.
- **Related risk:** §5b says the host's 7.3 GB `.venv` is replaced by a light client venv. Then every GPU or summarize command on the host, including the terminal labeler, `--learn-voices` and any skill or agent that calls `jarvis-cli` on the PC, must go through `docker compose exec`. Say so in the README, or keep the full venv until after the trip.

---

## Nits

### N1. Extra on-demand actions nobody asked for
- **Scope:** §2 ("Acciones extra").
- `--reprocess-pyannote`: the configured backend is WhisperX, and pyannote-only re-diarization is a side path. `--learn-voices`: the labeler already enrolls a voice each time a name is confirmed (`_enroll_voice`). Keep "Relanzar transcripción", "Restaurar audio" and "Cambiar título". Drop the other two from the web for now; the CLI still has them.

### N2. Vault viewer (250 lines: backlinks, search, wikilinks)
- **Scope:** §3.5, task 11.
- The Mac already has a local copy through rsync plus Obsidian, which is better than any viewer you can build in 3 weeks. The only reason left is the iPhone or iPad. The plan already puts it first in the cut order. Treat it as "after the trip" from the start, and spend those 3 days of margin on B1, M5 and M6.

### N3. Mac LaunchAgent with polling, `changed_since` and notifications
- **Scope:** §3.6, §8 (`GET /api/sessions?changed_since`), task 10.
- Nice to have. `push` at the end of each recording plus a retry when the next recording starts covers "no network". `status` and the panel cover visibility. The plan already marks it as optional; keep the `changed_since` endpoint out until the agent exists.

### N4. PC recordings upload over HTTP to the same disk
- **Scope:** §4 ("En el PC también").
- This is acceptable for one uniform path. Just note that the PC copies about 90 MB through loopback with sha256 checks for a file that is already on the disk. An option to save time: the PC client calls `commit` on a folder it already wrote into `incoming/`. Not worth more code before the trip.

### N5. Seven step states
- **Scope:** §2 ("Estados de cada paso").
- With M1 (state worked out from the files) and M2 (one queue), `pendiente / en_cola / en_curso / hecho / fallido / desactualizado` is enough. `cancelado` can show as `fallido` with the reason "cancelado".

### N6. The ADR is now out of date with the plan
- **Scope:** ADR-001 (as a whole).
- The ADR still says: systemd user service (not Docker), a queue in folders, "Todo dentro de la app… sin rsync" (but the plan uses rsync for the vault), `http.server` with "no new dependency", about 350 lines, and its own calendar. Only one note points to the plan. A new reader cannot tell which document is the decision. Update the "Decisión propuesta" and "Calendario" sections of the ADR (or mark them as replaced, with a short list of v3 decisions), so the ADR records the Docker, SQLite-jobs and web-labeling decisions.

### N7. Base image
- **Scope:** §5b ("Imagen"), `docker/Dockerfile.server`.
- The Dockerfile already uses the `-base` CUDA image, and the torch wheels bring their own CUDA libraries, so this is fine. The plan text says "the same base as `Dockerfile.test-gpu`"; check that it does not pull the much larger `runtime` or `cudnn` variant. Low impact.

---

## Proposed trip-critical scope (MVP)

The goal for the trip is: record on the Mac → it arrives → it is processed on the GPU → I label it from a browser → the note is in the vault. The smallest build that does this:

1. `[server]` extra and lock (already started), and the Docker image with **same-path mounts and HOME** (M6).
2. Record with the existing `cli.py` single+whisperx mode, plus a "client close" branch that puts the session in the outbox (B1).
3. `jarvis-client push / status / open`: upload the files + `<id>.json` + sha256, then commit. The server decodes FLAC to WAV and queues `--reprocess-whisperx` (B2).
4. SQLite **jobs only**, one FIFO worker running subprocesses, cancel, and a restart that puts jobs back in the queue (M1, M2).
5. Panel built from `storage.list_sessions` + jobs: status, log tail, re-run buttons, Jinja2 templates (M4).
6. Web labeler built on functions pulled out of `label_speakers.py`, with auto-skip from `_session_is_labeled` (M5).
7. Access with a Tailscale ACL or `tailscale serve` + the API token (M3).
8. BIOS + TPM2 + the unplug test, and an end-to-end test from a phone hotspot.

Rough size: about 900-1,100 lines instead of about 2,000, with the same user-visible result for the trip. After the trip: priority and pause, the second worker, the vault viewer, the Mac agent, and extra actions.

---

## What the plan gets right (keep these)

- Runs each step as an existing `jarvis-cli` subprocess: no copied logic, GPU memory freed after each job, cancel means ending the process, and a crash does not take down the server.
- Upload as `.part` files, sha256 check, commit that can be repeated safely, and the outbox on the client: simple and correct.
- The local flow stays as a fallback (`JARVIS_LOCAL=1`, no `server_url`).
- Container scope is right: only the server goes in the container, models are mounted volumes, and the dependency layer is separate from the code layer.
- It found real risks: Docker not enabled at boot, and LUKS needing TPM2.
