> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Implementation Readiness Review: PLAN-cliente-servidor.md (v3)

- **Reviewer:** Implementation Readiness Goldfish (Mode: REVIEW)
- **Standard:** implementation-readiness-standard.md (Zero-Decision Rule)
- **Scope:** PLAN §5–§12 (state, container, files, manifest, API, config, errors, tests, work order). Baseline: ADR-001 and the `jarvis/` package at `/home/<usuario>/python/assistant-cs`.
- **Verdict: FAIL.** The plan describes the feature well, but an implementer would still have to make about 30 design decisions. Six of them are Blockers: the plan names commands that do not do what it needs, or that conflict with the current config. Every finding below comes with a concrete resolution based on the existing code. If the author accepts these resolutions as written, the plan becomes executable.

---

## 0. Code facts the plan relies on but gets wrong

I checked each of these in the code. Several findings depend on them.

| # | Plan assumption | Reality in the code |
|---|---|---|
| F1 | The worker runs `jarvis-cli …` (§5, task 2) | `jarvis-cli` is a repo shell wrapper that looks for `.venv/bin/python`. The installed console script is `jarvis` (`pyproject.toml [project.scripts]`). Inside the container, the command must be `jarvis …` or `python -m jarvis …`. |
| F2 | Transcription = "`retranscribe_session` / `--reprocess-whisperx`" (§2) | `--recover-transcribe` (`cli.py:1163`) accepts only **ghost** sessions (no `<id>.json`). `retranscribe_session` (`recovery.py:98`) first runs a full faster-whisper pass and then a WhisperX re-pass **only if `cfg.diarize.backend == "whisperx"`**. The user's `config.toml` leaves `[diarize] backend` commented out, so the default is `noop`. Today the launcher passes `--diarize whisperx` on the command line. Run inside the server, `--recover-transcribe` would therefore produce **no SPEAKER_xx and no voiceid**. `reprocess_session_with_whisperx` (`reprocess.py:197`) does a single WhisperX pass, works without `<id>.json`, keeps any existing `metadata` and `bookmarks`, and runs voiceid. It is the right primitive. |
| F3 | Summary and export are separate steps (§2 steps 4–5) | `summarize_session` already exports to Obsidian at the end (`pipelines/summarize.py:501`, `_export_session_to_obsidian_if_enabled`). The user's config has `auto_on_summarize = true`. Export errors there are **swallowed** (printed only, exit code 0). The plan would export twice, and step 4 cannot detect an export failure. |
| F4 | "`--re-finalize` + `--summarize`" as one step | `handle_re_finalize` calls `sys.exit(0)` (`commands/sessions.py:239`), so the two flags cannot share one invocation. `--summarize` also silently skips when the transcript hash has not changed, and it does not export when it skips. |
| F5 | The web labeler saves "like the terminal does" (§3.4) | Saving in `Labeler._assign_name` (`label_speakers.py:1154`) mixes TUI prompts (`Prompt.ask` "add to catalog?"), the `people.toml` counters and `_enroll_voice`. `_enroll_voice` computes **pyannote embeddings with torch** (`VoiceEmbedder`). That cannot run inside an HTTP handler thread. `label_speakers.py` also imports `rich` at module level. |
| F6 | Secrets are in `~/.config/jarvis/env` (§5b, §14) | That file **does not exist**. Today the secrets live in `~/.config/environment.d/jarvis.conf` (`HF_TOKEN`, `GEMINI_API_KEY`) and in `~/.zshrc`/`~/.bashrc` (`OPENCODE_GO_API_KEY`, which the presets use). Jarvis reads them only from `os.environ` (`llm/openai_compat.py:93`, `hf_token_env`). |
| F7 | The client records "without a model" with no change to `cli.py` (§4, §6 "No se toca cli.py") | The whole recording loop (devices, macOS output switching, bookmarks FIFO, recording_state, title prompt, metrics) lives inside `cli.main`. `--mode single` skips the model **only** when the backend is whisperx, and in that case it runs WhisperX at close. No flag means "record and stop". A ~250-line `client.py` cannot rebuild that loop without copying `cli.py`. |
| F8 | Restoring archived audio works in the container | `config.toml` sets `audio_archive_dir = "/mnt/media/Jarvis_Audio"`, and that path is missing from the volume list (§5b). |
| F9 | `--learn-voices` is a safe "learn from all" action | Without `--rebuild`, it folds **every** labeled session into the centroids again on every run (`voiceid.learn_from_sessions` plus `VoiceStore.enroll` running mean, with no deduplication), which inflates `n_samples`. |
| F10 | History import: "`speakers.toml` exists → labeled" (§3.1) | Every diarized session gets a `speakers.toml` **template** with empty names (`write_speakers_template`). Use `storage._session_is_labeled` / `_load_speakers_mapping` instead. |

---

## 1. Blockers

### B1. The job actions have no exact contract (what each one runs, its queue, and what comes next)
- **Scope:** §2, §5 "Cómo se ejecuta cada acción", §6 `pipeline.py`/`worker.py`, §8 `POST /session/<id>/action`.
- **Finding:** Facts F1–F4 make the "existing command" column wrong for transcription, summary and export. The table also leaves the following undefined: the action identifiers, the argv for each action, the timeouts, how exit codes map to step states, and the restore-before-transcribe dependency. That dependency crosses queues: restore is on Ligera and transcription is on GPU, so the GPU worker can start before the restore finishes. The `acción=` enum in §8 has no `aprender_voces`, and §3 has no button for it.
- **Resolution:** Add **`jarvis/remote/tasks.py`**, a single subprocess entry point (`python -m jarvis.remote.tasks <action> <session_id>`). It calls existing library functions, so `cli.py` stays mostly untouched and nothing is duplicated. Use this contract:

| action (DB id) | queue | subprocess argv | what it does | success → |
|---|---|---|---|---|
| `transcribe` | gpu | `python -m jarvis.remote.tasks transcribe <id>` | (1) If no WAVs exist but the session is archived, call the same function as `handle_restore_audio` inline (no separate job). (2) If `<id>.{mic,others}.flac` exist, run `ffmpeg -i x.flac -c:a pcm_s16le x.wav`, verify the WAV, then delete the FLAC. (3) If `<id>.json` is missing, seed it from `<id>.manifest.json` (mapping in B4). (4) If the job is a re-run (`origin=manual`), rename `<id>.speakers.toml` and `<id>.voiceid.json` to `*.bak.<ts>`. (5) Call `reprocess_session_with_whisperx(cfg, id, lang_override=manifest.language or None)`. If it returns `{}`, exit 1. | label gate (B2) |
| `rediarize` | gpu | `… tasks rediarize <id>` | Step (4) above, then `reprocess_session_with_pyannote(cfg, id)`. | label gate |
| `summarize` | light | `… tasks summarize <id>` | `re_finalize_session(cfg.paths.sessions_dir, id, people_path=…, me_name=cfg.speakers.me)`, then set `cfg.export.obsidian.auto_on_summarize = False` **in memory**, then `summarize_session(cfg, id, force=True)`. Map exceptions to exit codes the way `commands/ai.py:handle_summarize` does. | `export` |
| `export` | light | `jarvis --export-obsidian <id>` | Existing command; exit codes 1 and 2 are already meaningful. | session `done` |
| `restore_audio` | light | `jarvis --restore-audio <id>` | Manual only. | — |
| `set_title` | immediate (HTTP thread, synchronous subprocess) | `jarvis --set-title <id> --title <t>` | Non-TTY is safe because `--title` is given. | mark `export` `stale` |
| `enroll_voices` | gpu | `… tasks enroll <id>` | For each named, non-Unknown `SPEAKER_xx` in `speakers.toml`: `embed_session` → `store.enroll` → `store.save`, then set `person.voice_id` under the people lock (B3). | — (fire-and-forget) |
| `learn_voices` | gpu | `jarvis --learn-voices --rebuild` | Always `--rebuild` (F9). Add to the §8 enum as `aprender_voces` and add a button on `/queues`. | — |

  Timeouts (SIGTERM, then SIGKILL after 10 s, then state `failed`): transcribe/rediarize 3 h, summarize 30 min, export 10 min, enroll and learn 1 h. Exit code 0 → `done`. Any other code → retry up to `auto_retries`, except exit code 2 (auth/config errors from `handle_summarize` and `handle_export_obsidian`), which goes straight to `failed`.
  Delete the planned `recovery.py` change (`retranscribe_session(meta=…)`). It is no longer needed.

### B2. "All speakers recognized" has no definition
- **Scope:** §2 chaining, §13/§14, §11 "Etiquetado automático".
- **Finding:** §14 says "the same threshold voiceid already uses", but the plan never says what to read or how to compute it. The `.voiceid.json` sidecar is unreliable: it is not rewritten when the store is empty or no embeddings come out, so a stale file can remain. Speakers shorter than `min_speaker_seconds` are never embedded. Sessions with no `others` speakers (`--no-system`, monologue) are not covered.
- **Resolution:** Put a pure function in `pipeline.py`. Run it after `transcribe` and `rediarize`. It depends on B1 step (4), which removes the old toml, so the toml then holds only voiceid auto-writes (≥ `diarize.voiceid.threshold`, 0.80):
  ```python
  def all_speakers_recognized(session_dir, sid) -> bool:
      data = json.loads((session_dir / f"{sid}.json").read_text())
      others = [s for s in data.get("speakers", [])
                if s.get("role") != "you" and s["id"] != DIARIZER_UNKNOWN_ID]
      mapping = _load_speakers_mapping(session_dir / f"{sid}.speakers.toml")
      return all(mapping.get(s["id"]) and not is_unknown_label(mapping[s["id"]]) for s in others)
  ```
  With zero `others` speakers, the result is True (there is nothing to label), so the session skips the tray. Speakers that were too short to embed count as unrecognized and go to the tray. Add test cases for all three branches.

### B3. The web labeler save contract is missing (names, people.toml, voice prints)
- **Scope:** §3.4, §6 `web/labeler.py`, modified `label_speakers.py`, §11 "Etiquetado".
- **Finding:** F5. The plan says "extract the save into a function" but gives no signature. It does not say how voice enrollment avoids torch in the HTTP process, what happens to a new name (the TUI asks y/n), how `Unknown` is handled, how concurrent writers of `people.toml` are serialized (HTTP thread, `enroll` subprocess, `learn_voices`), or what "Guardar y resumir" / "Guardar para luego" / "Resumir sin etiquetar" do to step states.
- **Resolution:**
  1. In `label_speakers.py`, extract a function with no I/O to the console:
     `assign_speaker_name(people: dict[str, Person], mapping: dict[str,str], speakers: list[SpeakerInfo], sp_id: str, raw_name: str, session_id: str, session_date: str, *, add_new: bool = True) -> Person | None`.
     It applies the same rules as `_assign_name`: Unknown sentinel → `mapping[sp_id] = UNKNOWN_LABEL`, return None. Alias resolution via `resolve_canonical`. For an existing person, bump `sample_count` and `first_seen`/`last_seen`. For a new person, `add_or_update_person` when `add_new`. It does **not** write files and does **not** enroll. `Labeler._assign_name` calls it, then keeps its prompt, `write_speakers_toml`, `_flush_people` and `_enroll_voice`. The terminal behaves exactly as before.
  2. `POST /label/<id>` form: `name.SPEAKER_00=…` and so on, plus `op=save_summarize|save_later|summarize_unlabeled`. Under an `fcntl.flock` on `~/Jarvis_Queue/people.lock`: `load_people` → `assign_speaker_name` for each non-empty field that differs from the stored mapping (an empty field clears it) → `write_speakers_toml` → `save_people` (already atomic). The web always adds new names to the catalog (`add_new=True`).
  3. Voice prints: if at least one name was assigned, enqueue `enroll_voices` (GPU). The `tasks enroll` command takes the same lock before it writes `people.toml`.
  4. Step effects: `save_summarize` → label `done`, enqueue `summarize`. `save_later` → label stays `pending`. `summarize_unlabeled` → label stays `pending`, enqueue `summarize`.
  5. The page reads suggestions with no torch: values from `<id>.speakers.toml` annotated `auto (voiceid x)`, plus `<id>.voiceid.json` `suggested` entries. Use `load_session`, `aggregate_speakers` and `select_top_fragments` from `label_speakers.py` (pure functions). `rich` becomes a declared `[server]` dependency.

### B4. The manifest → session mapping and the FLAC → WAV step are missing
- **Scope:** §7, §8 commit, §6 `protocol.py`.
- **Finding:** The plan does not say where the manifest fields end up. It also does not say who decodes FLAC (`retranscribe_session`/`reprocess` read only `*.wav`), where the verified files land, what the session folder layout is, or whether `language: "auto"` is valid.
- **Resolution:**
  - On a valid commit, move `incoming/<id>/` → `cfg.paths.sessions_dir/<id>/` with `os.rename` (same filesystem, since both are under `$HOME`; assert this at startup). Write the manifest as `<id>.manifest.json`. FLAC decoding happens in `tasks transcribe` (B1), not in the HTTP thread.
  - Seed `<id>.json` = `{"session_id", "metadata": {meeting_title: title, started_at, ended_at, language, client_host, devices, capture_metrics, mode, source: "remote"}, "speakers": [], "bookmarks": [{"ts": <started_at + offset>, "label", "offset_s"}], "segments": []}`. This is the same shape as `SessionWriter.finalize()` for an empty session. `reprocess_session_with_whisperx` keeps `metadata` and `bookmarks`.
  - `protocol.py` validation: `version == 1`. `session_id` matches `storage._SESSION_ID_RE`. `language ∈ {"es","en","auto"}` ("auto" → WhisperX falls back to `en`, the existing behavior). Exactly 1–2 files named `<id>.(mic|others).flac`. `size` > 0. `sha256` is 64 lowercase hex characters. Ignore unknown keys.
  - 409 on an existing id: compare against `sessions.client_host`. Imported history rows (B8) use `client_host = socket.gethostname()` of the server.

### B5. How the client records without heavy dependencies (F7)
- **Scope:** §3.6, §4, §6 `client.py`, "No se toca cli.py", §11 "Instalación ligera".
- **Resolution:** Lift the "no cli.py changes" rule for **one flag**: `--record-only DIR`. When set: `cfg.paths.sessions_dir = Path(DIR)`, force `skip_live = True` and `transcriber = None`, force `cfg.diarize.backend = "noop"`, set `args.no_summarize = True`, and skip the voiceid block. That is about 10 lines in `cli.main`, and it reuses device detection, the macOS output switcher, bookmarks, the recording_state/Waybar marks, the title prompt and `metrics.json`. `jarvis-client record` then:
  1. runs `jarvis --mode single --record-only <outbox_dir> --no-confirm --session-id-file <tmp> [--title T]` (with stdin attached, so Ctrl+C and the title prompt still work);
  2. reads `<outbox>/<id>/<id>.json` (metadata, bookmarks) and `<id>.metrics.json` (capture_metrics), then builds `manifest.json`;
  3. encodes `ffmpeg -i <id>.mic.wav -c:a flac <id>.mic.flac` (likewise for others), computes the sha256 values, deletes the WAVs, and runs `push`.
  The recording goes into **`outbox_dir`, never into `~/Jarvis_Logs/sessions`**. Otherwise, on the PC, the client's folder collides with the server's `sessions/<id>/` target at commit time. Module-level imports are already light: I verified that `import jarvis.cli` loads no torch, faster_whisper, whisperx, pyannote, openai or rich. The light-install test should run `jarvis --help` and `import jarvis.remote.client` in a venv **without** the `[server]` extra, not just check `sys.modules`.

### B6. How secrets and paths reach the container (F6, F8)
- **Scope:** §5b, §9, §14.
- **Resolution:** Put this in `docker-compose.yml`:
  ```yaml
  services:
    jarvis-server:
      build: { context: ., dockerfile: docker/Dockerfile.server }
      network_mode: host
      user: "1000:1000"
      restart: unless-stopped
      env_file: [ "${HOME}/.config/environment.d/jarvis.conf" ]   # HF_TOKEN, GEMINI_API_KEY (add OPENCODE_GO_API_KEY there)
      environment: [ "HOME=${HOME}", "JARVIS_PORT=${JARVIS_PORT:-8765}" ]
      volumes:   # identical host/container paths so "~" and absolute paths in config.toml resolve the same way
        - ${HOME}/Jarvis_Logs:${HOME}/Jarvis_Logs
        - ${HOME}/Jarvis_Queue:${HOME}/Jarvis_Queue
        - ${HOME}/obsidian_vault:${HOME}/obsidian_vault
        - ${HOME}/.config/jarvis:${HOME}/.config/jarvis
        - ${HOME}/.cache/huggingface:${HOME}/.cache/huggingface
        - ${HOME}/.cache/torch:${HOME}/.cache/torch
        - ${HOME}/.cache/jarvis:${HOME}/.cache/jarvis          # hf_last_check.json (offline policy)
        - /mnt/media/Jarvis_Audio:/mnt/media/Jarvis_Audio       # audio_archive_dir
        - /var/run/tailscale/tailscaled.sock:/var/run/tailscale/tailscaled.sock
      deploy: { resources: { reservations: { devices: [ { driver: nvidia, count: all, capabilities: [gpu] } ] } } }
  ```
  Drop `~/.config/jarvis/env` from §5b and §14. Keep one secrets file, the existing `environment.d/jarvis.conf` (KEY=VALUE, which `env_file` reads directly). Move the server API token out of the world-readable `config.toml` (mode 644): `jarvis-server --init` writes `JARVIS_SERVER_TOKEN=<secrets.token_urlsafe(32)>` to that same env file. `[server] token` and `[client] token` stay as optional fallbacks. On the Mac, the client token lives in `~/.config/jarvis/config.toml` with `chmod 600`, enforced by `--init-client`.

---

## 2. Major findings

### M1. The SQLite schema is a sketch, not DDL
- **Scope:** §5. Spanish identifiers with accents (`título`, `acción`); no types, keys, indexes or enums; it does not say how steps relate to jobs, what `intentos` counts, how "Subir/Bajar" changes priority, or what `changed_since` compares.
- **Resolution:**
  ```sql
  PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;  -- one connection per thread
  CREATE TABLE sessions(id TEXT PRIMARY KEY, client_host TEXT NOT NULL, title TEXT, started_at TEXT,
    received_at TEXT, imported INTEGER NOT NULL DEFAULT 0, meta_json TEXT NOT NULL DEFAULT '{}', updated_at REAL NOT NULL);
  CREATE TABLE steps(session_id TEXT REFERENCES sessions(id), step TEXT CHECK(step IN
    ('receive','transcribe','label','summarize','export')), state TEXT NOT NULL CHECK(state IN
    ('pending','queued','running','done','failed','cancelled','stale')), attempts INTEGER NOT NULL DEFAULT 0,
    started_at REAL, finished_at REAL, error TEXT, updated_at REAL NOT NULL, PRIMARY KEY(session_id, step));
  CREATE TABLE jobs(id INTEGER PRIMARY KEY, session_id TEXT, action TEXT NOT NULL, queue TEXT CHECK(queue IN ('gpu','light')),
    priority INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL CHECK(state IN ('queued','running','done','failed','cancelled')),
    origin TEXT CHECK(origin IN ('auto','manual')), attempt INTEGER NOT NULL DEFAULT 1, created_at REAL, started_at REAL,
    finished_at REAL, exit_code INTEGER, log_path TEXT, pid INTEGER);
  CREATE INDEX jobs_pick ON jobs(queue, state, priority DESC, created_at);
  CREATE UNIQUE INDEX jobs_one_active ON jobs(session_id, action) WHERE state IN ('queued','running');  -- dedup (§10 double-click)
  CREATE TABLE queues(name TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0);
  ```
  Keep the UI labels in Spanish and the identifiers in English. Map `action` to `step` like this: transcribe/rediarize→transcribe, summarize→summarize, export→export. Other actions update no step. "Subir"/"Bajar" swaps `priority` with the adjacent queued job, or sets it to neighbor ± 1. `attempts` is incremented when a job for that step starts. `changed_since` compares `sessions.updated_at` (epoch float). Every step or job write also updates it. Times are epoch REAL.

### M2. The chaining rules and the stale ("desactualizado") rules contradict each other
- **Scope:** §2 ("al terminar un paso, se encola el siguiente" versus "un paso desactualizado muestra Actualizar"). The plan does not say whether a manual relaunch chains, or what happens to downstream jobs already queued.
- **Resolution:** Chaining is the same for both origins. When a job is **enqueued**: mark every downstream step `stale` (per the §2 table) and **cancel** queued downstream jobs for that session. When it **finishes**, chain per the B1 table. The chain stops only at the label gate (B2). In that case `label` is `pending` and summarize/export stay `stale`, with the old note left in the vault. The "Actualizar" button on a stale step enqueues that step's action with `origin=manual`. `set_title` marks only `export` stale.

### M3. Cancelling only signals the direct child, so the WhisperX child is left running
- **Scope:** §10 "Cancelar", §6 `worker.py`, §11 Workers.
- **Finding:** `diarize_whisperx` starts its own Python subprocess. SIGTERM to `pid` leaves that child alive and still holding VRAM.
- **Resolution:** Start every job with `subprocess.Popen(argv, start_new_session=True, stdout=log, stderr=STDOUT, stdin=DEVNULL)`. Cancel with `os.killpg(pgid, SIGTERM)`, then `SIGKILL` after 10 s. Add this test: the fake command forks a sleeping grandchild, and cancel must kill both.

### M4. Dependency split and loss of the local fallback
- **Scope:** §6 `pyproject.toml`, §4 "sin `server_url` → flujo local", §5b "el `.venv` del host se sustituye por uno ligero".
- **Finding:** The base list leaves out what the server needs (`openai`, `rich`). Once the Mac and PC hosts have light venvs, `JARVIS_LOCAL=1` and the no-`server_url` path cannot transcribe. The same goes for host-side `--label-speakers` and vault skills that call `jarvis`.
- **Resolution:** Base = `numpy, httpx, pydantic, pyyaml`. `[server]` = `faster-whisper, pyannote.audio, torch, torchaudio, whisperx, nvidia-ml-py, openai, rich, markdown-it-py`. Base does not need markdown-it. Declare it explicitly in `[server]`, because the viewer runs there. Make the plan say: "local mode requires `.[server]`. On the PC, the local fallback is `docker compose exec jarvis-server jarvis …`. On the Mac, the local fallback is not available after the switch, and the launcher fails with a clear message when `server_url` is unset and torch is missing." Update `requirements/README.md`. Today `base.lock` covers everything, so add `server.in` → `server.lock`.

### M5. Bind addresses, loopback identity and the Origin check are undefined
- **Scope:** §5b Red, §8, §9 `bind`.
- **Resolution:**
  - `"tailscale"` resolves to the IPv4 address of interface `tailscale0` (read via `ip -j addr show tailscale0` or `socket`/`fcntl`). If it is missing at startup, exit with code 3. `restart: unless-stopped` retries until tailscaled is up.
  - Create one `ThreadingHTTPServer` per address, each in its own thread, sharing one handler and one store.
  - Requests from `127.0.0.1` are trusted for web routes (no whois). This lets the PC's own browser work.
  - Routes under `/api/sessions` require the bearer token and **no** whois. Every other route, including `/api/ui/state`, requires whois via `GET /localapi/v0/whois?addr=<ip>:<port>` on the socket, and checks `UserProfile.LoginName ∈ allowed_logins`.
  - The Origin check passes when the `Origin` header's host:port equals the request's `Host` header. A missing `Origin` on a POST → 403.

### M6. The API responses and the client state machine are not specified
- **Scope:** §8 `GET /api/sessions/<id>`, `changed_since`, §3.6, §10 outbox.
- **Resolution:**
  - `GET /api/sessions/<id>` → `{"id","title","state": "queued|processing|needs_label|done|failed","steps": {step: {"state","error"}},"queue_position": int|null,"panel_url": str,"updated_at": float}`. Derive `state` from the steps: any failed → failed; label pending and summarize not done → needs_label; export done → done; otherwise processing. `queue_position` is the 1-based rank of the session's queued job within its queue.
  - `GET /api/sessions?changed_since=<epoch float>` → `{"now": float, "sessions": [same shape]}`. The client saves `now` for the next call.
  - Client outbox: `<outbox_dir>/<id>/` holds the FLACs, `manifest.json` and `state.json` = `{"status": "pending|sent|done", "last_error", "sent_at", "done_at"}`. Transitions: commit 202 → sent; the server reports done → done. Delete the folder when `now - done_at > keep_days`. A 409 caused by a sha256 mismatch triggers one re-PUT of the named file. A 409 caused by an id collision gives `status = "conflict"`, a notification, and no retry.
  - Notifications are sent only on state transitions the client has stored (needs_label, done, failed). macOS: `osascript -e 'display notification …'`. Linux: `notify-send`. The Linux PC needs no agent: `record` pushes inline, and on failure the next `jarvis-client push` (run by the launcher on each start) retries.

### M7. History import: rules for the tray and for detecting exports
- **Scope:** §3.1 "Sesiones antiguas", §11 Store.
- **Finding:** F10. If unlabeled history goes into the tray, the tray fills with old sessions. Nothing says how to detect a past export.
- **Resolution:** The import runs once (`sessions.imported = 1`) and enqueues no jobs. Steps: receive=done; transcribe=done if `<id>.json` has segments; label=done if `_session_is_labeled(toml)`, else pending; summarize=done if `<id>.summary.md` exists; export=done if summarize is done and `cfg.export.obsidian.auto_on_summarize` is set (an assumption the plan should state), else pending. **Tray rule (all sessions):** `label == pending AND summarize != done`. This one rule also handles "Resumir sin etiquetar" (B3.4).

### M8. Audio playback on iPhone needs HTTP Range support
- **Scope:** §3.2 "Reproductores de las dos pistas", §3.4 clips.
- **Finding:** iOS Safari will not play `<audio>` without `206 Partial Content`, and `http.server` provides no Range support. The tracks are WAVs of about 90 MB.
- **Resolution:** Add single-range `bytes=a-b` support in `server.py` (`GET /session/<id>/audio/<mic|others>`), about 30 lines. Clips: `ffmpeg -ss s -to e -i others.wav -f wav -` → `audio/wav`, buffered fully (they are short), with `Content-Length`. If the audio is archived, show "Restaurar audio" instead of the players.

### M9. The work order skips needed tasks and has dependency problems
- **Scope:** §12.
- **Resolution:**
  - Task 2 done-criterion: `jarvis --summarize <id>` (not `jarvis-cli`, see F1), plus a GPU WhisperX smoke test: `jarvis --reprocess-whisperx <old id>` inside the container.
  - Task 3: add `tasks.py` (B1) and the history import (M7) here, with their unit tests.
  - Task 5: drop `retranscribe_session(meta=…)`. Add auth (whois, loopback, Origin, token; M5) **here**, before task 6 exposes POST actions. Task 11 currently holds the only 403 check.
  - Task 7: list the `label_speakers.py` refactor (B3.1) and `tasks enroll` explicitly, and keep the terminal labeler tests green.
  - Task 8: list the `cli.py --record-only` flag (B5) and the move of `jarvis-record-linux` into the repo. Before the PC uses `SUPER+R` against the server, check that the PC's `[client] outbox_dir` is not under `sessions_dir`.
  - Task 2 or task 12: add `systemctl enable docker` and a `docker compose up -d` boot test to the same "Desenchufar" acceptance check.

---

## 3. Minor findings (Nits)

1. **§9 `[server]`/`[client]` dataclasses:** give the exact types and defaults in `config.py`: `ServerConfig(bind: list[str] = ["tailscale","127.0.0.1"], port: int = 8765, token: str = "", queue_dir: Path = ~/Jarvis_Queue, allowed_logins: list[str] = [], min_free_gb: float = 5, auto_retries: int = 1)` and `ClientConfig(server_url: str = "", token: str = "", outbox_dir: Path = ~/Jarvis_Outbox, keep_days: int = 7, poll_minutes: int = 5)`. Register them in `configfile.py`. Otherwise you get "unknown section ignored" warnings (`configfile.py:452`). Port precedence: `--port` > `JARVIS_PORT` > `[server] port`. The plan's order is ambiguous.
2. **§8 PUT:** require `Content-Length`. Return 411 if it is missing and 413 if it is over 2 GiB. Check `min_free_gb` on PUT as well as on commit. Validate `<id>` against `_SESSION_ID_RE` on **every** route (prevents path traversal in `incoming/<id>`). A `.part` sweep runs at startup and every hour.
3. **§10 disk:** after a successful decode, the transcribe task deletes the FLACs, so each session is stored once (as WAV, archived later to Opus by the existing `--archive-audio`).
4. **§10 retries:** see B1 (exit code 2 is never retried). `attempts` shows on the detail page.
5. **§5 startup recovery:** besides `running` → `queued`, set `steps.running` → `queued` too and clear `pid`.
6. **Viewer:** with duplicate basenames, a wikilink resolves to the shortest path, then alphabetical order (Obsidian's behavior). Build the backlink and search index lazily and cache it by the vault's max mtime. Search is a case-insensitive substring match over `.md` files, capped at 100 hits.
7. **`learn_voices` re-labeling:** the TUI and the web both enroll again when an already-labeled session is renamed, which folds the session in twice. This is accepted (it matches the current TUI). Write the acceptance down.
8. **Log endpoint:** `GET /jobs/<id>/log?offset=<bytes>` returns `text/plain` from that offset, plus an `X-Log-Offset` header for the next poll.

---

## 4. Test plan additions (§11)

- B1: `tasks transcribe` with a stub `reprocess_session_with_whisperx`. Covers FLAC decode, seeding `<id>.json` (title and bookmarks preserved), backing up `speakers.toml` on manual re-runs, and an empty result → exit 1. `tasks summarize` calls `re_finalize_session`, then `summarize_session(force=True)` with `auto_on_summarize` False, so export is never called.
- B2: all named → skips the tray. One empty or `Unknown` → tray. Zero `others` → skips the tray. A speaker missing from the toml → tray.
- B3: a POST with a new name adds the person to `people.toml` and enqueues `enroll_voices`. `Unknown` adds no catalog entry and does no enrollment. Two concurrent POSTs lose no catalog entry. `save_later` leaves the session in the tray.
- B5: in a venv without `[server]`, `jarvis --help` and `python -c "import jarvis.remote.client"` succeed. `--record-only` writes to DIR and never constructs a `Transcriber` (monkeypatch it to raise).
- M3: cancel kills the grandchild. M5: loopback is allowed without whois, `/api/ui/state` without whois → 403, a POST without `Origin` → 403. M6: `changed_since` returns only updated sessions, and `queue_position` is correct. M7: a template-only `speakers.toml` → label pending, and an imported summarized session is not in the tray. M8: a Range request → 206 with the correct `Content-Range`. §8: 411, path traversal in `<id>` → 400.
- §11 "Contenedor" is a manual acceptance checklist, not pytest. Mark it as such so CI does not need a GPU.

---

## 5. File boundary corrections (§6)

- **Add:** `jarvis/remote/tasks.py` (~150 lines), `jarvis/cli.py` (the `--record-only` flag only), `requirements/server.in`.
- **Remove:** `jarvis/recovery.py` (no change is needed any more).
- **Change wording:** "No se toca `cli.py`" → "`cli.py`: only `--record-only DIR` (B5)." Replace `jarvis-cli` with `jarvis` in every server command.
- **Unchanged and confirmed reusable:** `reprocess.py`, `pipelines/summarize.py` (called with config overridden in memory), `storage.re_finalize_session`, `label_speakers.load_session/aggregate_speakers/select_top_fragments/write_speakers_toml`, `people.save_people` (atomic), `voiceid.embed_session/VoiceStore`.
