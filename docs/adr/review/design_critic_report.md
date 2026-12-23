> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Design Critic Report: PLAN-cliente-servidor.md (v3)

**Reviewer:** Design Critic Goldfish (no prior context)
**Mode:** REVIEW
**Target:** `docs/adr/PLAN-cliente-servidor.md` §1–11 (feature spec), §12 (work plan), §13–14 (decisions)
**Baseline:** `docs/adr/ADR-001-cliente-servidor.md`, code at `jarvis/` (HEAD `66fd923` plus uncommitted `pyproject.toml` / `configfile.py` and the started `jarvis/remote/`, `docker/Dockerfile.server`)
**Standard:** Feature Specification Standard (problem, goals/non-goals, architecture, mandatory alternatives, risks and mitigations)

## Verdict

The plan is clear and concrete, and it reuses the existing commands well. It does not yet pass the standard. There are two reasons:

1. It has no alternatives for any of the v2/v3 decisions, and it has no explicit risks section.
2. Several claims about reusing existing code are wrong when checked against the code. Three of them cause **silent data corruption or data loss**:
   - Stale speaker labels survive a re-transcription.
   - FLAC files are never decoded to WAV.
   - A `rename` is called "atomic" across two Docker bind mounts.

The concurrency model has no rule that serializes work on the same session across the two queues and the HTTP threads. The web security model has two gaps: the Host header and requests from localhost.

Counts: **4 Blocker, 15 Major, 9 Nit.**

---

## A. Standard compliance

### A1. No alternatives for the v2/v3 decisions
- **Severity:** Major
- **Scope:** PLAN §5, §5b, §3, §8; ADR "Opciones consideradas"
- **Finding:** The Alternatives Rule is met only for the v1 transport (ADR options A/B/C), the vault-viewing options and the language choice. The decisions that shape the build have no rejected alternatives:
  - SQLite instead of folders. There is one sentence of rationale and no alternatives.
  - Subprocess per action instead of in-process calls.
  - Docker instead of a pinned host venv with a systemd user service, which was the ADR's own v1 plan.
  - `ThreadingHTTPServer` instead of a small ASGI stack.
  - Server-rendered HTML instead of anything else.
  - `tailscale whois` identity instead of a token, a cookie or `tailscale serve` with HTTPS.
  - `network_mode: host` instead of published ports.
  - Auto-skipping labeling instead of always confirming.

  Docker, own HTTP, web UI and the port parameter are fixed user decisions. The standard still wants the trade-off written down.
- **Recommendation:** Add an "Alternativas" table to the PLAN, or a v3 section in the ADR. Give one row per decision, with the rejected option and a concrete reason such as "uvicorn adds a dependency and an event loop; the load is one user" or "host venv breaks on Arch Python/CUDA upgrades". For the fixed decisions, write "decisión del usuario" plus the technical rationale.

### A2. No explicit risks section; known risks are spread out or missing
- **Severity:** Major
- **Scope:** PLAN as a whole
- **Finding:** §10 lists edge cases, but no section covers:
  - the security model and its threats
  - GPU and RAM limits
  - schedule risk
  - the single point of failure: the PC while the user travels
  - backups of `jarvis.db`, `people.toml` and the voice store
  - TPM2 caveats (these are only in the ADR)
  - how the user recovers remotely if the container crash-loops while they are abroad

  Most of the findings below belong in that section.
- **Recommendation:** Add "§10b Riesgos y mitigaciones". It should cover security, data integrity, concurrency, GPU, schedule, and an operations runbook. The runbook needs `ssh pc` → `docker compose logs/restart`, plus how to run `jarvis-cli` inside the container.

### A3. The ADR's decision text is stale and contradicts the plan
- **Severity:** Major
- **Scope:** ADR §"Decisión propuesta", §"Protocolo de subida", §"Lenguaje", §"Calendario", line 141
- **Finding:** The ADR (status "Propuesto") still describes the v1 design:
  - one worker process
  - a systemd user service ("arranca sin iniciar sesión"; with Docker, what matters is `docker.service`)
  - "4 endpoints", "ninguna dependencia nueva" and "~350 lines"
  - `/queue`, `/vault/index` and app-side vault sync
  - the worker waits on `recording_state`

  Only a one-line note points to the plan. A fresh reader cannot tell which design is current. Also, `recording_state` gating was dropped without saying why (see C6).
- **Recommendation:** Replace the ADR's decision section with the v3 decision, or mark each v1 item "Sustituido por PLAN v3 §x". Keep v1 under "Historial". State on purpose that the recording-state gate was removed.

### A4. Problem statement and success criteria live only in the ADR
- **Severity:** Nit
- **Scope:** PLAN §1
- **Recommendation:** Add a 3-line problem statement and measurable acceptance criteria to §1. Example: "a 60-min meeting recorded abroad is labeled-ready within X min of upload; no session is lost if the PC is off for N days."

---

## B. Blockers

### B1. Re-transcription and re-diarization silently keep the old speaker names, mapped to new speaker IDs
- **Severity:** Blocker (silent data corruption: wrong people own action items in the vault)
- **Scope:** PLAN §2 (the "desactualizado" table), §3.4, §2 auto-skip; code: `jarvis/diarize.py:79` (`write_speakers_template(overwrite=False)`), `jarvis/reprocess.py:339,510`, `jarvis/recovery.py:205`, `jarvis/voiceid.py:963–998` (`_merge_auto_names_into_toml`: "Never overwrites a SPEAKER_XX the user has already named")
- **Finding:** The plan says a re-transcription makes labeling "desactualizado" because the SPEAKER_xx numbers can change. The code never resets `<id>.speakers.toml`:
  - The template is written only if the file is missing.
  - voiceid merges and gives priority to existing names.

  So after "Relanzar transcripción" or "Rediarizar solo", the old mapping (old `SPEAKER_01` = Calen) is applied to the new `SPEAKER_01`, which may be someone else. The labeler shows these names already filled in. `_session_is_labeled()` (`storage.py:828`) reports the session as labeled. If the auto-skip rule reads the toml, the session goes straight to summary and export with wrong owners. `--learn-voices` then folds the wrong voice into that person's centroid, so the error spreads to future sessions.
- **Recommendation:** Before any GPU action that re-diarizes, the pipeline must move `speakers.toml` and `voiceid.json` to `<id>.speakers.toml.bak-<ts>`. A fresh template is written after that. Add a test: label → re-diarize → the toml contains no names except those from voiceid's fresh matches. Say this in §2 and §10.

### B2. Nothing decodes FLAC to WAV, but every reused command needs WAV
- **Severity:** Blocker
- **Scope:** PLAN §2 step 1–2, §5, §7, §6 (`protocol.py`, `server.py`); code: `jarvis/recovery.py:113–121` (reads `<id>.mic.wav` / `<id>.others.wav`, raises `FileNotFoundError` otherwise), `reprocess.py:230–231`, `voiceid` embedding, the labeler's clips, `--learn-voices` (needs `others.wav`)
- **Finding:** The client uploads `<id>.(mic|others).flac` (§7). The ADR v1 had an explicit step "Descomprimir FLAC → WAV". It disappeared from the plan. Nobody owns this step: not step 1 "Recepción" and not the worker. As written, every uploaded session fails transcription. The plan also does not say:
  - whether the FLAC files are kept after decode, which is ~1.5× the disk use
  - whether `min_free_gb` takes the decoded size into account (about 2× the FLAC size)
- **Recommendation:** Make the decode part of the commit, or the first sub-step of transcription, in the GPU job, before `--recover-transcribe`. Write to `<id>.mic.wav.tmp` and then `os.replace`. Delete the FLAC files after the WAV sha/duration check, or keep them and say so. Include the decoded size in the 507 check. Add a test: upload FLAC → commit → WAVs exist → transcription runs.

### B3. The "atomic rename" from `incoming/` to `sessions/` crosses two bind mounts and will fail with EXDEV
- **Severity:** Blocker (the commit path breaks, or loses atomicity)
- **Scope:** PLAN §5 ("La subida usa `~/Jarvis_Queue/incoming/<id>/` hasta que se verifica"), §5b volumes (`~/Jarvis_Logs` and `~/Jarvis_Queue` are separate mounts), ADR "rename atómico"
- **Finding:** Inside the container, `~/Jarvis_Queue` and `~/Jarvis_Logs` are two different bind mounts. Linux `rename(2)` across two vfsmounts returns `EXDEV`, even when both are on the same host filesystem. `os.rename` raises. `shutil.move` silently falls back to copy-then-delete, which is not atomic. A crash in the middle leaves a half-copied session dir. Retranscribe then treats that dir as a valid ghost, and the incoming copy may already be partly deleted.
- **Recommendation:** Put `incoming/` on the same mount as the sessions, for example `~/Jarvis_Logs/.incoming/<id>/`. Or mount a common parent once. Rename the whole directory with `os.rename` and assert there is no EXDEV fallback. Add a container test for the commit rename.

### B4. Cancel and crash can truncate the session's source-of-truth JSON
- **Severity:** Blocker (data loss on a user-triggered action)
- **Scope:** PLAN §10 ("Cancelar… los archivos de la sesión no se tocan"), §5 (restart → re-queue); code: `jarvis/storage.py:437,455,470,480,490,772` (plain `open(path, "w")`, no tmp+replace)
- **Finding:** `SessionWriter.finalize()` and `re_finalize_session()` write `<id>.json`, `.md`, `.txt` and `.srt` in place. If SIGTERM/SIGKILL arrives during "Rediarizar solo", "Relanzar transcripción", "re-finalize" or a container restart while these files are being written, `<id>.json` can be left truncated. That JSON is the raw-ID source of truth, and the original segments are lost. The §10 claim that files "no se tocan" is false.
- **Recommendation:** Two options:
  - (a) Make these writes atomic in `storage.py` (tmp + `os.replace`, a ~10-line change), and add `storage.py` to §6 "Modificados".
  - (b) Copy the session's JSON/MD to `<id>.json.bak` before each GPU or re-finalize job, and restore it on cancel or failure.

  Kill the whole process group (see C4). Add a test: cancel during finalize → JSON still parses.

---

## C. Major: concurrency and state

### C1. No per-session mutual exclusion across the GPU queue, the Light queue and the HTTP threads
- **Severity:** Major
- **Scope:** PLAN §2 (two parallel workers), §3.4 (web save), §10 ("Doble clic… no se duplica")
- **Finding:** Deduplication covers only "the same job". Nothing stops these from overlapping on the same session:
  - `--summarize X` (Light) running while `--reprocess-pyannote X` (GPU) rewrites `X.json/.md`
  - a web label save (HTTP thread: `speakers.toml`, `people.toml`, voice store, then re-finalize) running while summary or export reads them
  - export reading while re-finalize writes

  Results: a summary built from a half-written MD, or a step marked `hecho` on stale input.
- **Recommendation:** Add a rule to `pipeline.py`: **one active job per session, across all queues**. The web label save must enqueue a job, or take the same per-session lock (a `sessions.locked_by_job` column, checked inside the dequeue transaction). The dequeue must skip jobs whose session is busy. Add a worker test for it.

### C2. A late completion can overwrite a newer "desactualizado"
- **Severity:** Major
- **Scope:** PLAN §2 (chaining and invalidation), §5 (`steps` table)
- **Finding:** The steps table has no version or generation column. Example: the summary is running, and the user re-runs transcription, which marks the summary `desactualizado`. The summary then finishes and writes `hecho`. Chaining then enqueues the export of a summary from the old transcript. C1 reduces this but does not remove it, because invalidation can come from an HTTP thread at any moment.
- **Recommendation:** Add `steps.generation` (or a `sessions.epoch` counter that every invalidation increments). Jobs record the epoch they started with. A completion whose epoch is stale is written as `desactualizado`, not `hecho`, and does not chain. Add a test.

### C3. SQLite use from many threads is not specified
- **Severity:** Major
- **Scope:** PLAN §5, `store.py`
- **Finding:** `ThreadingHTTPServer` starts one thread per request: the 5 s polling, log tails, clips and uploads. Two worker threads run alongside. Python `sqlite3` connections are not shared across threads by default (`check_same_thread`). Deferred transactions that later upgrade to writes return `SQLITE_BUSY` at once if no `busy_timeout` is set. "The worker takes work with a transaction" is only correct with `BEGIN IMMEDIATE`.
- **Recommendation:** State it in the spec:
  - one connection per thread (or per request)
  - `PRAGMA journal_mode=WAL; busy_timeout=5000; foreign_keys=ON`
  - `BEGIN IMMEDIATE` for dequeue and for state transitions
  - a unique partial index for "one active job per (session, action)", so deduplication is enforced by the database and not by a check-then-insert

### C4. Cancel and restart semantics with subprocess trees and PID 1
- **Severity:** Major
- **Scope:** PLAN §5 ("cancelar es terminar ese proceso"), §10, `docker/Dockerfile.server` (`CMD ["jarvis-server"]`, no init)
- **Finding:**
  - SIGTERM to the `jarvis-cli` PID does not reach its children: ffmpeg decoders and the whisperx/pyannote loaders. Orphans can hold VRAM while the next GPU job starts, which causes an OOM on a 12 GB card.
  - `jarvis-server` runs as PID 1 with no init. It will not reap zombies, and it ignores SIGTERM unless it installs a handler, so `docker compose down` waits 10 s and then SIGKILLs everything mid-write (see B4).
  - "en_curso → en_cola at startup" assumes the old process is dead. That is true for a container restart. It is false if only the server thread crashed.
- **Recommendation:**
  - Start subprocesses with `start_new_session=True` and `stdin=DEVNULL`. Cancel with `os.killpg`.
  - Add `init: true` to the compose file, and a SIGTERM handler that stops dequeuing and lets the current job finish or cancels it cleanly.
  - Set `stop_grace_period` (for example 60 s).
  - At startup, verify that `pid` is not alive before re-queueing.

### C5. Re-running a job after a restart is not idempotent for the first transcription
- **Severity:** Major
- **Scope:** PLAN §5 / §10 ("PC reiniciado… vuelven a en_cola"), §2 step 2; code: `cli.py:1163–1166` (`--recover-transcribe` refuses a session that already has `<id>.json`: "is not a ghost session", exit 1)
- **Finding:** Jobs run at least once. Suppose the server dies after `finalize()` wrote `<id>.json` but before the database recorded `hecho`. The retry of `--recover-transcribe` then fails for good, and `auto_retries` cannot help. The table in §2 also says step 2 "reuses `retranscribe_session` / `--reprocess-whisperx`" without saying which is used when. `--reprocess-whisperx` does not apply the manifest metadata.
- **Recommendation:** Specify one command for step 2 that is idempotent:
  - If `<id>.json` exists, use the re-transcription path.
  - Otherwise, use recovery.

  Write down the idempotency of every action. Add a "kill after finalize, restart" test.

### C6. GPU exclusivity ignores GPU users outside the queue
- **Severity:** Major
- **Scope:** PLAN §2 ("Nunca hay dos trabajos de GPU a la vez"), §4 (`JARVIS_LOCAL=1`), §3.4
- **Finding:**
  - `JARVIS_LOCAL=1` on the PC brings back the local flow, which loads a live Whisper model on the GPU. The queue does not know about it. ADR v1 gated on `recording_state`, and the plan dropped that.
  - The web labeler's voice enrollment (§3.4 "registro de huella de voz") calls `_session_embeddings()` → pyannote `VoiceEmbedder` (`label_speakers.py:856`, `voiceid.py:512`). Done in an HTTP thread, this imports torch and pyannote into the long-lived server and uses 1–2 GB of RAM. It runs on CPU by default, or on CUDA if `[diarize.voiceid] device` is set, which bypasses the GPU queue. It also calls `_force_offline()`, which changes process-global `huggingface_hub` constants while other threads run.
- **Recommendation:**
  - Run the label save as a short job (Light queue on CPU, or GPU if the device is CUDA): write the toml, save people, enroll the voice, re-finalize, then chain the summary. HTTP threads stay torch-free. Add a test: "after a label save, `torch` is not in the server's `sys.modules`".
  - Keep the `recording_state` check: the GPU worker waits while a local GPU recording is active.

### C7. The database and the filesystem drift apart: edits made outside the panel are invisible
- **Severity:** Major
- **Scope:** PLAN §3.1 (history import "al arrancar por primera vez"), §5
- **Finding:** Sessions can change outside the server:
  - `jarvis-cli --label-speakers` via `docker exec`
  - a hand edit of `speakers.toml`
  - `JARVIS_LOCAL=1` recordings on the PC or the reserve laptop
  - `--archive-audio`
  - the `organize-vault` skill

  None of this updates `jarvis.db`. The import runs only once. The panel will show wrong states, and auto-chaining can run on stale assumptions.
- **Recommendation:** Say that **files are the source of truth and the database is a cache of state plus a job queue**. Run the import as a reconciliation: at every start, and on demand ("Rescan" button or `jarvis-server --rescan`). Reuse `storage.list_sessions()`, which already handles the nested and flat layouts and the labeled/summarized status.

### C8. The history import rules are wrong
- **Severity:** Major
- **Scope:** PLAN §3.1 ("hay `speakers.toml` → etiquetada")
- **Finding:**
  - `speakers.toml` is written as an **empty template** at every transcription (`diarize.write_speakers_template`). Its presence does not mean the session is labeled.
  - The correct check already exists: `storage._session_is_labeled()` (`storage.py:828`). Even that returns true for voiceid auto entries that nobody verified.
  - There is no rule for the export step.
  - Legacy flat-layout sessions (`sessions_dir/<id>.json`, before 2026-05-19) are not mentioned.
- **Recommendation:** Derive the state from `list_sessions()` entries. Detect the export with `export_obsidian._find_existing_meeting()`. Treat auto-only labels as "por confirmar". Add tests with flat and nested fixtures.

---

## D. Major: auto-skip of labeling

### D1. The "all speakers recognized" rule is vacuous in failure cases and reverses the existing "verify" design
- **Severity:** Major
- **Scope:** PLAN §2, §13, §14 ("el mismo umbral que ya usa voiceid"); code: `recovery.py:240–241` (diarization failure is swallowed and the exit code is 0), `voiceid.py:831–836` (auto names are annotated "verify"), `voiceid.learn_from_sessions` (folds every named mapping, auto ones included)
- **Finding:**
  - If diarization fails, voiceid is skipped, or a speaker has too little audio to embed, the session has zero unmatched speakers. "Todos reconocidos" is then true and the session skips labeling.
  - The current design writes auto names as "verify", and the documented flow is label → re-finalize → summarize. Skipping removes the only human check.
  - `--learn-voices` later turns the unverified guesses into training data.
- **Recommendation:** Auto-skip only when all of these are true:
  - diarization succeeded
  - every non-`you` SPEAKER_xx in the session JSON (not only the voiceid matches) has `applied=True`
  - n_speakers ≥ 1

  Keep the "auto" marker. `learn_from_sessions` must skip entries still marked auto. Add tests for the zero-speaker case and the diarization-failed case.

---

## E. Major: security of the web UI

### E1. DNS rebinding and Host header; how localhost is authenticated
- **Severity:** Major
- **Scope:** PLAN §8 (web auth = whois; binds 127.0.0.1), §5b
- **Finding:**
  - `whois` cannot identify `127.0.0.1`. The plan does not say whether localhost web requests are allowed or refused. If they are allowed, any local process, and any website open in the PC's browser through DNS rebinding to `127.0.0.1:<port>`, can read the vault, logs, transcripts and audio clips with GETs. With rebinding the page is same-origin, so the `Origin` check does not help on GETs.
  - The same applies to the Tailscale IP when a malicious page is open in the Mac's browser. The attacker cannot read cross-origin responses without rebinding, but with rebinding the whois identity is the user's own device.
- **Recommendation:**
  - Reject any request whose `Host` is not in an allowlist: `pc[:port]`, the MagicDNS FQDN, `<tailscale-ip>[:port]`, `127.0.0.1[:port]`, `localhost[:port]`.
  - Decide on localhost web access and write it down. Recommended: the API token only, or the web only on the Tailscale IP.
  - For POST, reject when `Origin` is missing (fail closed), and also check `Sec-Fetch-Site`.
  - Make sure no GET has side effects.
  - Add tests: wrong Host → 421/403; POST without Origin → 403.

### E2. Container access to the Tailscale socket and whois was not verified
- **Severity:** Major
- **Scope:** PLAN §5b ("Identidad"); only CUDA is marked "Comprobado"
- **Finding:** The LocalAPI decides access with the caller's socket peer credentials. The plan does not verify that a UID-1000 process inside the container can call `/localapi/v0/whois` on the mounted socket. The whole web auth depends on this. The plan also does not say what happens when tailscaled is down: it must fail closed, not open. And mounting the socket hands the server process LocalAPI access in general, which is wider than whois.
- **Recommendation:** Add it to task 2's "Terminado cuando…": `curl --unix-socket … /localapi/v0/whois?addr=<mac-ip>:1` from inside the container returns your login, and a socket error → 503 for every web route. Mount the socket read-only (`:ro` does not limit API calls, but it records intent). Record the residual risk in the risks section.

### E3. Path validation covers file names but not `<id>` and the clip parameters
- **Severity:** Major
- **Scope:** PLAN §7, §8, §10
- **Finding:**
  - Only `<session_id>.(mic|others).flac` is validated. `<id>` in `PUT /api/sessions/<id>/files/…` and in every web route goes into filesystem paths (`incoming/<id>`, `sessions/<id>`).
  - `/label/<id>/clip/<speaker>/<n>` goes into an ffmpeg command line.
  - An uploaded id that equals an **existing historical session** with no `client_host` is not covered by the 409 rule. The commit could overwrite or merge into a real session's folder.
- **Recommendation:**
  - Validate `<id>` against `^session_\d{8}_\d{6}$` everywhere.
  - Validate `<speaker>` against the session's speaker list and `<n>` as a bounded int.
  - Call ffmpeg with an argv list.
  - At commit, return 409 if `sessions/<id>/` exists and was not created by this upload.
  - Also check free space on `PUT`, not only on commit.

---

## F. Major: container and operations

### F1. The audio archive directory is not mounted; HOME, TZ and the path layout inside the container are not specified
- **Severity:** Major (restore and archive break; risk of writing to a non-persistent layer)
- **Scope:** PLAN §5b volumes, §2 ("Restaurar audio"); code: `config.py:15` (`HOME = Path.home()` at import), `~/.config/jarvis/config.toml:98` (`audio_archive_dir = "/mnt/media/Jarvis_Audio"`), `docker/Dockerfile.server` (no `HOME`, no `TZ`)
- **Finding:**
  - `/mnt/media/Jarvis_Audio` is not in the volume list. `--restore-audio` and the automatic "Restaurar audio" before re-transcription will fail.
  - When the UID has no passwd entry and `HOME` is unset, `Path.home()` resolves to `/`. Every `~/…` path in the config and defaults then points to the wrong place.
  - Absolute paths stored in session JSON and metrics, and in config, only work if the mounts use the **same absolute paths** as on the host.
  - The container runs in UTC. Code uses naive `datetime.now()` (`recovery.py:155`, voice-store `_today()`, log stamps), so dates shift against the host's local-time sessions.
- **Recommendation:** Specify in §5b:
  - `HOME=/home/<usuario>`
  - every volume mounted at its identical host path, including `/mnt/media/Jarvis_Audio`
  - `HF_HOME` / `TORCH_HOME` matching the mounts
  - `TZ` plus a read-only `/etc/localtime` mount

  Add these to task 2's acceptance check: `--restore-audio` works inside the container, and `date` matches the host.

### F2. The server-side flow drops behaviour of the local close flow
- **Severity:** Major
- **Scope:** PLAN §2 / §6 ("No se toca `cli.py`"); code: `cli.py` close flow (~2240–2280: `metrics.json` with capture info, `archive_session_audio(cfg)` after every session)
- **Finding:**
  - The local close flow archives old WAVs to Opus after each session. In the server flow nothing triggers archival, so WAVs pile up on the PC.
  - The manifest's `devices` / `capture_metrics` have no stated destination. `metrics.json` was written by the close flow.
  - The plan also says `retranscribe_session(meta=…)` is called from a subprocess, yet promises not to touch `cli.py`. No CLI path is defined to pass `meta`.
- **Recommendation:**
  - `retranscribe_session` reads `<id>.manifest.json` from the session dir by itself. This needs no CLI change, and say so.
  - Write `capture_metrics` into `metrics.json`.
  - Add a nightly or post-export "archive audio" action to the Light queue, or state that it is deferred.

### F3. Linux clients (the PC itself and `laptop`) have no background uploader
- **Severity:** Major
- **Scope:** PLAN §3.6, §4, §6 (`com.jarvis.client.plist` only), §10 ("el agente reintenta cada 5 min")
- **Finding:** The retry agent is a macOS LaunchAgent only. On the PC (`SUPER+R` → `jarvis-client record` → `127.0.0.1`), a recording made while the container is down or rebuilding stays in `~/Jarvis_Outbox` until someone runs `push` by hand. The same is true on the reserve laptop. The "nothing is lost, it only waits" property holds only on the Mac.
- **Recommendation:** Add a systemd user timer or service, `jarvis-client agent`, for Linux, in `scripts/`. It is a few lines. Include it in task 8.

### F4. Moving the PC's host venv to a light client breaks existing local workflows
- **Severity:** Major
- **Scope:** PLAN §5b ("el `.venv` de 7,3 GB del host se sustituye por uno ligero"), §4 (`JARVIS_LOCAL=1` "flujo local de siempre"), §6
- **Finding:** After the swap, these no longer work on the host, because they need torch, pyannote or rich:
  - `jarvis-cli` heavy commands: `--label-speakers` TUI, `--learn-voices`, `--reprocess-*`, `--summarize`
  - `JARVIS_LOCAL=1`
  - any script or skill that calls `./jarvis-cli` (the wrapper picks `$REPO/.venv`)

  The uncommitted `pyproject.toml` also moves `rich`, `pydantic` and `pyyaml` to `[server]`, which contradicts §6 ("Base: numpy, httpx, pydantic, pyyaml, markdown-it-py").
- **Recommendation:**
  - Document `docker compose exec jarvis-server jarvis-cli …` as the PC's way to run heavy commands. Optionally add a host wrapper that forwards to it.
  - Either drop the `JARVIS_LOCAL=1` promise for the PC, or keep the full venv until after the trip.
  - Make the §6 base dependency list match the actual `pyproject.toml`.
  - Extend the "instalación ligera" test to also import the client's recording path (`capture`, `macos_audio`, `bookmarks`, `display`) without `rich` or `torch`.

### F5. Audio playback on Safari and iOS needs HTTP Range support
- **Severity:** Major
- **Scope:** PLAN §3.2 (players for the two tracks), §3.4 (clips), §11
- **Finding:** Safari on macOS and iOS will not play `<audio>` from a server that ignores `Range` and does not return `206 Partial Content`. `http.server` has no Range support. The session-detail players stream ~90 MB WAVs, and seeking needs Range too. The iPhone and Mac are the main web clients.
- **Recommendation:** Implement single-range `206` responses (~30 lines) for audio routes. Use `preload="none"` on the clip players so a labeling page does not start dozens of ffmpeg processes. Add a test for `Range: bytes=0-1` → 206.

### F6. Binding to the Tailscale IP at boot
- **Severity:** Major (the PC "comes back" but is unreachable)
- **Scope:** PLAN §5b ("Red", "Arranque tras corte de luz"), §9 (`bind = ["tailscale", …]`)
- **Finding:** After a power cut, Docker can start the container before `tailscale0` has its IP. Two outcomes are possible:
  - The server crash-loops.
  - Worse: it binds only `127.0.0.1` and looks healthy.

  The task 12 test ("el panel responde desde el Mac") catches this only if the race happens during the test.
- **Recommendation:** If the Tailscale address is missing at startup, retry with backoff and exit non-zero after N tries. Never run with a partial bind set. Optionally add `After=tailscaled.service` to the `docker.service` drop-in. Add a compose `healthcheck`.

---

## G. Major: plan and schedule

### G1. "Relanzar resumen" mapped to `--summarize` is a no-op
- **Severity:** Major
- **Scope:** PLAN §2 step 4 (`--re-finalize` + `--summarize`), §3.2 "Relanzar"; code: `pipelines/summarize.py:279–289` (hash skip, exit 0)
- **Finding:** `--summarize` skips when the transcript hash matches, and exits 0. The worker marks the step `hecho` and nothing happened. Step 4 is also two subprocesses, and the plan does not say what happens when the first succeeds and the second fails.
- **Recommendation:** Manual "Relanzar" → `--re-summarize`. The automatic chain can keep `--summarize`. Define a step as an ordered list of commands that stops at the first non-zero exit, with one log. Record "skipped (hash)" separately from "hecho".

### G2. Schedule risk is not assessed
- **Severity:** Major
- **Scope:** PLAN §12
- **Finding:** The work is ~2,000 lines plus tests, plus the container, plus the TPM2 and BIOS changes, in 15 working days (12-04 to 12-23). Week 1 alone holds tasks 1–5: dependency split, container, store, pipeline, worker and the API. The "imprescindible" set (1–9) includes the web labeler and the queue priority and pause. The fixes in this report (B1–B4, C1–C3, E1, F5) add work that has no time budget. The cut order only names the viewer and the Mac agent.
- **Recommendation:** Give each task an estimate in days, and add a mid-point checkpoint: by 12-12, tasks 1–5 green, otherwise cut. Add a second cut tier inside the must-haves: priority up/down first, then the live log tail, then the label "Guardar para luego". Do TPM2 and BIOS (task 12) in week 1. It is independent, and it is the riskiest change to the host. A failure there blocks the whole trip.

---

## H. Nits

1. **TPM2 PCR 7 only** (ADR §133, PLAN task 12). If Secure Boot is off, PCR 7 does not tie the unseal to a trusted boot chain, so disk encryption no longer protects against theft of the whole PC. Check `bootctl status`, or add PCR 0/4/11 plus a PIN. Put the trade-off in the risks section.
2. **Lock file name.** The plan says `requirements/server.lock`, but `Dockerfile.server` uses `requirements/base.lock`. Pick one.
3. **Numbering.** "Sections 1–11 = spec" includes §5b, and §13–14 come after the work plan. Move the decisions next to §1, or into the ADR.
4. **Logs.** tqdm and rich progress output (`\r`) will fill the live log tail. Set `TQDM_DISABLE=1` / `TERM=dumb`, or strip `\r` lines in `GET /jobs/<id>/log`.
5. **Cleanup.** Only `.part` files older than 24 h are cleaned. Uncommitted `incoming/<id>/` dirs and decoded FLAC files have no retention rule. Logs in `~/Jarvis_Queue/logs` grow without bound.
6. **Uploads.** There is no resume (out of scope), and a 2 GB cap with no per-request timeout. Over hotel Wi-Fi a 45 MB PUT can stall. Set a socket timeout and stream the body to disk in chunks. Never read the body into memory.
7. **`ThreadingHTTPServer` thread count.** Unbounded. Set `daemon_threads = True` so shutdown is not blocked by long log or audio streams.
8. **Backups.** `jarvis.db` is a cache if C7 is adopted. `people.toml` and `~/.config/jarvis/voices/` are not caches, and web saves now write them often. Note them in the existing backup routine, or add a snapshot before each write.
9. **Lost updates on `people.toml` and the voice store.** The writes are atomic (`save_people`, `VoiceStore.save`), but each writer reads, modifies and writes back. A `--learn-voices` job that runs for minutes will overwrite an enrollment saved from the web in between. C1/C6 (label save as a job, one writer at a time) fixes this. Write the rule down.

---

## Missing tests (add to §11)

- Re-diarize after labeling → stale names are gone (B1).
- FLAC upload → WAVs present → transcription runs (B2).
- Commit rename inside the container, across the real mounts (B3).
- Cancel during finalize → `<id>.json` still parses (B4).
- Two queues on the same session → serialized (C1). Late completion after invalidation → `desactualizado` (C2).
- Restart after finalize but before the database update → transcription retry succeeds (C5).
- Auto-skip with zero speakers or failed diarization → goes to the labeling inbox (D1).
- Wrong `Host` → rejected. POST without `Origin` → 403. Bad `<id>` or `<speaker>` → 400/404 (E1, E3).
- `Range` request → 206 (F5).
- Inside the container: `HOME`, `TZ`, `/mnt/media` restore, whois over the socket (E2, F1).
- Server process never imports `torch` (C6).
