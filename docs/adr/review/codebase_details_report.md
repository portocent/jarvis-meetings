> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Codebase Details Review — PLAN-cliente-servidor.md (v3)

Reviewer: Codebase Details Goldfish (Mode: REVIEW). Standard: Implementation Readiness.
Code baseline: `HEAD` (fda6e1b). Line numbers refer to `HEAD`. While this review ran, the working tree changed (`pyproject.toml`, `jarvis/configfile.py`, new `jarvis/remote/`, `docker/Dockerfile.server`, `tests/remote/`). This review does not cover that new code. Two divergences from the plan are noted in §6.

Severity key: **Blocker** = the plan says something false about current code, or the work cannot run as written. **Major** = the implementer would have to make a design decision, or a needed file/step is missing. **Nit** = precision or wording.

---

## 1. Summary of verdicts

| Claim in plan | Verdict |
|---|---|
| CLI flags listed exist | ✅ All exist (§2). |
| Flags are non-interactive / subprocess-safe | ⚠️ Mostly. `--set-title` needs `--title`. `--re-finalize` and `--summarize` cannot be combined in one call. `--summarize` returns success without doing anything when its hash matches. |
| Step 2 = "`retranscribe_session` / `--reprocess-whisperx`" | ❌ These two are not equivalent. `retranscribe_session` runs a full faster-whisper pass **before** WhisperX and throws that pass away. Both need `.wav`, not `.flac`. |
| Step 4 = `--re-finalize` + `--summarize`, Step 5 = `--export-obsidian` | ❌ With the user's config, `--summarize` **already exports** to Obsidian (`auto_on_summarize = true`), so step 5 would export a second time. |
| History import: "`speakers.toml` exists → labeled" | ❌ False. A `speakers.toml` file is written on every WhisperX run, with empty names or voiceid auto-names. |
| Secrets in `~/.config/jarvis/env` | ❌ That file does not exist. The secrets live in `~/.config/environment.d/jarvis.conf` (systemd user environment). |
| Volumes list is complete | ❌ It is missing `audio_archive_dir = /mnt/media/Jarvis_Audio` and `~/.cache/jarvis`. It also needs `HOME` to match the host. |
| Recording path imports no torch/whisper | ✅ Verified at runtime (§4). But the recording loop lives inline in `cli.py`, and "No se toca `cli.py`" makes `client.py` duplicate about 400 lines. |
| Web labeler: "same save as the terminal: speakers.toml + people.toml + voice print" | ⚠️ Partly reusable. Saving a voice print requires a **GPU embedding pass**. That cannot be "immediate" in the web process, and the plan leaves the decision open. |

---

## 2. CLI flags — existence and subprocess safety

All entry points are `jarvis.cli:main` (`pyproject.toml:48` script name **`jarvis`**) or the repo wrapper `./jarvis-cli` (bash, picks `$JARVIS_PYTHON` → `.venv/bin/python` → `python3`, then `cd "$REPO_ROOT"` and `exec python -m jarvis`). Every standalone handler ends in `sys.exit(...)`, so the process never falls through into recording.

| Flag | Def (cli.py) | Handler | Exit codes | Interactive? | Notes |
|---|---|---|---|---|---|
| `--reprocess-whisperx ID` | 376 | `commands/diarize.py:49` → `reprocess.py:197` | 0 / 1 (no WAVs) | No | Only WhisperX, **no** faster-whisper pass. Works when `<id>.json` is missing (`resolve_session_dir(must_exist=False)`, reprocess.py:~226). Reads `metadata` + `bookmarks` from an existing JSON (reprocess.py:~248-262), backs it up to `.json.bak.<ts>`, runs voiceid (`_run_voiceid`, reprocess.py:51; called at ~358). Exits 0 even when WhisperX produced nothing (`return {}` at ~305 → `sys.exit(0)`). |
| `--reprocess-pyannote ID` | 390 | `commands/diarize.py:26` | 0 / 1 | No | Needs an existing `<id>.json` + `others.wav` + `HF_TOKEN`. |
| `--re-finalize ID` | 267 | `commands/sessions.py:223` | 0 / 1 | No | Exits immediately, so it **cannot be chained with `--summarize` in the same argv**. |
| `--summarize ID` | 574 | `commands/ai.py:118` → `pipelines/summarize.py:239` | 0 ok/skipped · 1 not found · 2 auth/config · 3 LLM/transport/rate-limit/schema | No | **Idempotent skip:** if `sha256(<id>.md)` equals `<id>.summary.hash` it prints "Summary up-to-date" and exits **0** (summarize.py:277-290). A manual "Relanzar resumen" must use **`--re-summarize`** (cli.py:582). Exit codes 2 and 3 map cleanly onto the plan's "fallido" vs "reintentable" (`auto_retries`). |
| `--export-obsidian ID` | 311 | `commands/obsidian.py:14` | 0 / 1 / 2 | No | Accepts `--vault`. |
| `--restore-audio ID` | 432 | `commands/sessions.py:423` | 0 / 1 | No | Needs `[paths] audio_archive_dir` (user's value: `/mnt/media/Jarvis_Audio`) and `ffmpeg`. Writes `.wav` at `cfg.audio.sample_rate`. |
| `--set-title ID` | 275 | `commands/sessions.py:242` | 0 / 1 / **2** | **Yes, unless `--title` is passed.** Without a TTY and without `--title` it exits 2 (sessions.py:257-262). | The server must call `--set-title ID --title "<t>"` (`--title ""` clears it). It also re-finalizes. |
| `--learn-voices` | 518 | `commands/voiceid.py:15` | 0 / 2 (model mismatch) | No | Without `--rebuild` it **re-folds every labeled session again** into the existing centroids (voiceid.py:1131-…, no "already-enrolled" check). Repeated runs over-weight old sessions. Exits 0 without doing anything when `people.toml` is empty. |
| `--label-speakers ID` | 401 | `commands/diarize.py:14` | — | **Yes (rich TUI, `Prompt.ask`)** | Correctly kept out of the worker. |

`main()` calls `_ensure_cooked_tty()` (cli.py, start of `main`). That call does nothing when there is no TTY, so subprocess use is safe.

### Findings

- **Blocker — Plan §5 "Cómo se ejecuta" / §2 table, step 4.** "`--re-finalize` + `--summarize`" must be **two subprocesses**, or `re_finalize_session()` (storage.py:627) can run in-process (pure Python, no torch) and then `--summarize` runs as one subprocess. As written, an implementer who passes both flags gets only the re-finalize.
- **Major — §3.2 "Resumen: Relanzar" / §8 `acción=resumir`.** The plan does not say whether this action calls `--summarize` or `--re-summarize`. With `--summarize`, a manual relaunch on an unchanged transcript ends `hecho` in about 0 s and the LLM never runs. Specify: automatic chain → `--summarize`; manual button → `--re-summarize`.
- **Major — §3.3/§2 "Cambiar título".** The command must be `--set-title <id> --title "<t>"`. Without `--title` it exits 2 in a non-TTY subprocess.
- **Nit — §5 example `jarvis-cli --summarize <id>`.** There is no `jarvis-cli` on PATH. The console script is `jarvis` (pyproject.toml:48). `./jarvis-cli` is a repo-relative wrapper that expects `.venv/bin/python`. State the exact argv the worker uses in the container (for example `[sys.executable, "-m", "jarvis", ...]`, which avoids the wrapper's interpreter lookup and its `cd`).
- **Nit.** The worker should treat "exit 0 but nothing produced" as a failure for `--reprocess-whisperx`: check that `<id>.json` has `metadata.reprocessed_with == "whisperx"` or that segments exist.

---

## 3. Transcription step: `retranscribe_session` vs `--reprocess-whisperx`

`recovery.py:98 retranscribe_session(session_dir, cfg, printer, voiceid_arg, backend)`:
1. Builds a `Transcriber` (faster-whisper / MLX) and transcribes **both masters in full** (recovery.py:137-152).
2. Only afterwards, if `cfg.diarize.backend == "whisperx"`, it calls `run_whisperx_on_session_wavs` and **replaces every segment** (recovery.py:178-202).
3. It sets `started_at` from the session id, uses `language=cfg.whisper.language`, sets `recovered=True`, and writes **no bookmarks and no title**.
4. It is reachable from the CLI only through `--recover-transcribe` (cli.py:298), which **refuses any session that already has a `<id>.json`** (`_run_recovery`, cli.py:~1163: "is not a ghost session").

`reprocess.py:197 reprocess_session_with_whisperx` runs WhisperX only. When a JSON is present, it keeps `metadata` and `bookmarks` (it overwrites only language/model/device/duration and adds `reprocessed_*`). It calls `write_speakers_template(..., overwrite=False)` (reprocess.py:~340), runs voiceid, and writes metrics.

### Findings

- **Blocker — §2 step 2, §6 "Modificados: `jarvis/recovery.py` `retranscribe_session(..., meta=None)`", §12 task 5.** `retranscribe_session` is the wrong base. It does a full faster-whisper pass that WhisperX then throws away: about double the GPU time per session, which is the exact waste `cli._skip_live_whisper` (cli.py:~690) exists to avoid. It also cannot be re-run on a session that has a JSON, so the "Relanzar transcripción" button cannot use it. **Smaller, correct approach that reuses existing code and changes no core module:** at commit, the server writes a stub `<id>/<id>.json` = `{"session_id", "metadata": {started_at, meeting_title, language, mode, mic_device, monitor_device, platform…}, "bookmarks": [{label, offset_s, ts}], "segments": []}` from the manifest, then enqueues `jarvis --reprocess-whisperx <id> [--lang <lang>]`. `reprocess_session_with_whisperx` already keeps metadata and bookmarks from that JSON. The `recovery.py` modification then becomes unnecessary (delete that row from §6).
- **Blocker — FLAC vs WAV (§1, §7, §8 PUT).** Every consumer reads `<id>.mic.wav` / `<id>.others.wav`: reprocess.py:230-231, recovery.py:114-115, label_speakers.py:178-205 (`load_session`), voiceid.py:767 (`_others_wav`), storage.py `_build_session_entry` (`has_wavs`), `stream_is_silent` / `measure_wav_levels` use the `wave` module (capture.py:85). No code reads `.flac` (grep: zero hits). The plan has **no step that decodes FLAC → WAV** on the server (ffmpeg, mono, `cfg.audio.sample_rate`, pcm_s16le, the same args as `handle_restore_audio`, commands/sessions.py:~440). It also does not say whether the FLAC files are kept, deleted, or archived afterwards. This must be added to the commit step, with a test.
- **Major — language.** `reprocess_session_with_whisperx` maps `"auto"` → `"en"` (reprocess.py:~268). The manifest `language` must be a concrete `es`/`en`, or the worker must pass `--lang`. State which.
- **Major — §2 auto-chain "si voiceid reconoció a todos".** Specify the data source: `voiceid.load_sidecar(session_dir, id)` (voiceid.py:~1079), where all `matches[].applied` are true for every `speaker_id` in `<id>.json` `speakers` except `you`. Threshold = `cfg.diarize.voiceid.threshold` (config.py:276, default 0.80), so §14 is consistent. Also specify these edge cases: (a) voiceid disabled or store empty → `auto_match_session` returns early and writes **no sidecar** (voiceid.py:~845-850) → go to labeling; (b) `SPEAKER_UNKNOWN` (`is_diarizer_unknown_id`) → never auto-skip; (c) zero `others` speakers (`--no-system`, monologue) → skip labeling.

---

## 4. Recording path is torch-free

I checked at runtime by importing each module and inspecting `sys.modules` with the project's venv:

| Module | Heavy modules loaded |
|---|---|
| `jarvis.capture`, `detect`, `config`, `configfile`, `bookmarks`, `macos_audio`, `recording_state`, `storage`, `people`, **`jarvis.cli`** | none (no torch/whisperx/faster_whisper/pyannote/ctranslate2/openai/rich/httpx/pydantic/yaml) |
| `jarvis.label_speakers`, `jarvis.voiceid` | `rich` only |
| `jarvis.export_obsidian` | `rich`, `yaml` |

Hard runtime dependencies of the recording path: `numpy` (capture.py:26, detect.py:156 lazy, transcribe.py:27 via storage.py:46), `ffmpeg`, and `pactl` on Linux. `config.py` imports `ctranslate2` (config.py:821) and `pynvml` (config.py:858) lazily, inside `resolve_device` / `setup_cuda_libs`. The client must not call them, or must tolerate `ImportError`.

### Findings

- **Major — §6 "No se toca `cli.py`" vs §6 `client.py` ≈250 lines.** The recording loop is not a reusable function. It is inline in `cli.main()` (cli.py:~1680-2300): device detection and the interactive picker (`_interactive_pick_devices`), `SessionWriter` metadata (cli.py:~1758-1790), `DualCapture` construction, SIGINT/SIGTERM/SIGHUP handlers, `SessionOutputSwitcher` (macOS multi-output switch, cli.py:1113-1122), `mark_recording_start/processing/stop` (Waybar), `BookmarkListener` with offset computation (cli.py:~1885-1893), the dead-stream notifier `_on_dead_stream`, the 60 s audio-health thread, `--session-id-file`, the closing title prompt (cli.py:~2145-2177), `measure_wav_levels` for single mode, and the audio archive at close (cli.py:2276-2281). The plan must choose one of two options: (a) extract a `record_session(cfg, args) -> session_dir` function out of `cli.main` and call it from both (this breaks the "no se toca cli.py" rule), or (b) let `jarvis-client record` call the existing `jarvis --mode single --diarize noop …` and then package the result. **Option (b) reuses everything and needs almost no new code.** With `--mode single` and `skip_live` false, the noop path still builds a live `Transcriber` and transcribes the masters at close (cli.py:~1955-1965). So (b) needs either `--diarize whisperx` (which does `skip_live`, but then WhisperX runs at close) or a new `--record-only` flag. Either way the plan must decide. As written, the implementer has to design this.
- **Major — audio archive at close.** Today `archive_session_audio(cfg)` runs at the end of every recording (cli.py:2276-2281). In client-server mode no recording closes on the server, so **archiving stops**. Add a scheduled or Ligera-queue `--archive-audio` job, or say that it is dropped.
- **Nit — `capture_metrics` in the manifest.** Reuse `capture.measure_wav_levels(path, audio_cfg)` (capture.py:85). It returns `rms_p50` etc. (capture.py:177). The plan's key names (`mic_rms_p50`) do not match the existing schema consumed by `storage.write_metrics` (storage.py:279 reads `cap["rms_p50"]` per stream). Use the existing per-stream dict shape.
- **Nit — bookmarks.** Manifest bookmarks `{label, offset_s}` match `SessionWriter.add_bookmark` (storage.py:411-418), which also stores `ts`. Keep `ts` so that `export_obsidian._render_bookmarks` (export_obsidian.py:413) output stays the same.

---

## 5. Web labeler — what can be reused

Pure, console-free functions in `label_speakers.py`. All of them can be imported without torch (only `rich` is pulled in at module import):

| Function | Line | Use in `web/labeler.py` |
|---|---|---|
| `load_session(sessions_root, id)` | 178 | JSON + wav paths (handles nested and legacy-flat layouts). |
| `aggregate_speakers(data, mapping)` | 208 | Per-speaker talk time, segment count, word count, segments; excludes `you`; sorted. Gives the "tiempo hablado, intervenciones" in §3.4 directly. |
| `select_top_fragments(segments, n=10)` | 237 | Exactly the "10 fragmentos más largos" in §3.4. |
| `read_speakers_toml` / `write_speakers_toml` | 248 / 271 | Read/write the mapping (keeps `you` and extra keys). |
| `_is_speaker_effectively_unknown` | 147 | Unknown display rule. |
| `Labeler._derive_session_date` (staticmethod) | ~1263 | Session date for people counters. |

`people.py`: `load_people` 214, `save_people` 300 (atomic tmp+rename), `resolve_canonical` 387, `search_people` 424 (autocomplete; folds accents, matches aliases), `find_candidates(sp_id, sample_text, people, top_n, embedding=None, store=None)` 504 (default suggestions without an embedding), `add_or_update_person` 566, `is_unknown_label` 78, `UNKNOWN_LABEL` 75.

`voiceid.py`: `load_sidecar` ~1079 (voiceid suggestion + score, "Calen · 0,82" in §3.4, with **no GPU needed**), `VoiceStore(_store_dir(cfg)).load()` 144/1124, `VoiceStore.enroll` 295, `check_model` 270.

The terminal "save one name" logic is the `Labeler._assign_name` method (label_speakers.py:~1152-1260): Unknown sentinel reroute, alias resolution, `sample_count`/`first_seen`/`last_seen` bump, add-to-catalog, then `_enroll_voice`. Plus `_mark_unknown` (~1120). This is coupled to `self.console` and to `Prompt.ask`. The plan's §6 extraction ("Sacar a una función el guardado de un nombre") is the right move and is consistent with the code.

### Findings

- **Major — §3.4 "registro de huella de voz" at save / §8 `POST /label/<id>`.** `Labeler._enroll_voice` (label_speakers.py:~1087) needs `self._session_embeddings()` (~857), which builds a `VoiceEmbedder` and runs the pyannote embedding model over `others.wav` (torch, GPU or CPU, several seconds plus model load). The sidecar does **not** store embeddings (voiceid.py `_write_sidecar` ~1048 stores scores only). So enrollment cannot happen inside the HTTP request without loading torch into `jarvis-server`. That would contradict §5 "la memoria de la GPU se libera al terminar" and the light-process design. The plan must choose one: (a) enqueue a GPU job per save (no CLI flag exists for "enroll one session". The closest is `--learn-voices`, which re-scans **all** sessions and double-counts, §2); (b) add a new flag such as `--enroll-voices <id>`; or (c) persist embeddings in `auto_match_session` (for example `<id>.voiceid.npz`) so the web save only calls `store.enroll`. The extracted function's signature must also take the embedding as input (or `None`), not compute it.
- **Major — concurrency on shared files.** `people.toml` is written by the web labeler, by `--learn-voices` (GPU queue, commands/voiceid.py:~45), and by the extracted save function. The voice store (`~/.config/jarvis/voices/`) is written by the labeler and by `--learn-voices`. `speakers.toml` is written by `auto_match_session` (in a GPU job) and by the web labeler for the same session after a re-transcribe. `save_people` is atomic but **has no lock**, so a read-modify-write from two processes loses updates. The plan's tests and §10 do not cover this. Specify a rule, for example a file lock (`fcntl.flock`) around load→save, or "labeler save is refused/queued while a GPU job for the same session or `--learn-voices` is running".
- **Nit — audio clips (§3.4 "corta el audio al vuelo con ffmpeg").** `play_segment` (label_speakers.py:309) already holds the ffplay `-ss/-t` logic. Reuse the same start/end padding constants so web clips match the TUI clips.
- **Nit — "el etiquetador de terminal sigue pasando sus tests" (§11).** There is **no test file for `label_speakers.py`**. Only `tests/test_voiceid.py` touches it. The plan must add a characterization test before extracting `_assign_name`, or this check proves nothing.

---

## 6. Summarize → Obsidian export

`summarize_session` (pipelines/summarize.py:239) ends with `assign_workstream_best_effort(...)` and then `_export_session_to_obsidian_if_enabled(cfg, id, printer)` (summarize.py:~500-501). That export runs only when `[export.obsidian] enabled` and `auto_on_summarize` are both true (summarize.py:561-576; default `False`, config.py:695). **The user's `~/.config/jarvis/config.toml` sets `auto_on_summarize = true`**, and both launchers rely on it (`~/.local/bin/jarvis-record` comment lines 9-17, 161-168; `scripts/jarvis-record-macos:178-182`). Export failures inside summarize are only warnings, and the process still exits 0 (summarize.py:~585-605). `summarize_session` also **reads the vault** (`_gather_existing_topics`, summarize.py:~520-555) and workstream assignment writes there (pipelines/workstream.py:~88).

### Findings

- **Blocker — §2 steps 4→5.** With the current config, step 4 already exports, so step 5 exports the same note a second time. The "Obsidian" column would also show `hecho` because of step 5, even when the export inside step 4 failed silently. Pick one: (a) the worker passes a config with `auto_on_summarize = false` (for example `--config` pointing at a server overlay. Note that `--config` replaces the file, it does not merge); (b) drop step 5 from the automatic chain and keep "Reexportar" as manual only; or (c) parse the summarize log. (a) is the cleanest and keeps step-level status honest.
- **Major — the Ligera queue needs the vault mounted read-write** even for "Resumen" (topic list + workstream). The plan lists the vault mount under "exportación" only. Fine as a mount, but say so explicitly. Also the container-written vault files must be UID 1000 (covered by the plan).
- **Nit.** `summarize_session` returns `None` when it skips, and the CLI handler exits 0 for both cases. The panel cannot tell "skipped" from "done". Acceptable, but state it.

---

## 7. History import (§3.1 "Sesiones antiguas")

Plan rule: "hay JSON → transcrita; hay `speakers.toml` → etiquetada; hay `summary.md` → resumida".

- **Blocker — "hay `speakers.toml` → etiquetada" is false for this codebase.** `write_speakers_template` writes `<id>.speakers.toml` with **empty** values at the end of every WhisperX/pyannote run (cli.py close flow, recovery.py:205, reprocess.py:~340). `auto_match_session` also writes voiceid auto-names marked `# auto (voiceid 0.83) - verify` (voiceid.py:~895, `_merge_auto_names_into_toml` ~963). Reuse **`storage.list_sessions(sessions_root, people_path=...)`** (storage.py:834). It already returns `SessionListEntry` with `labeled` (non-empty mapping via `_session_is_labeled`, storage.py:828), `summarized`, `has_wavs`, `meeting_title`, `started_at`, `duration_s`, `participants` (storage.py:778-807). That is the exact data the import and the panel rows need, with no new parsing. Decide whether voiceid auto-names count as "labeled".
- **Major — legacy flat layout.** The plan says sessions live in `~/Jarvis_Logs/sessions/<id>/`. Pre-2026-05-19 sessions are flat (`sessions/<id>.json`). `resolve_session_dir` (storage.py:55) and `list_sessions` handle both. The import must use them, not `glob("*/")`.
- **Major — "exportada" state is not deducible from session files.** No file marks a session as exported. `export_obsidian._find_existing_meeting(meetings_dir, session_id)` (export_obsidian.py:221) can find an existing meeting note by session id. Reuse it, or state that the Obsidian step is imported as `pendiente`/`desconocido`.
- **Nit.** The "audio archivado" state (§10) = `has_wavs == False` and Opus present at `audio_archive_dir/YYYY-MM/<id>/` (the path logic is in `handle_restore_audio`, commands/sessions.py:~428-434). Reuse it instead of re-deriving.

---

## 8. Paths for container volumes (§5b)

| Item | Real location | Source | In plan's volume list? |
|---|---|---|---|
| Config | `$XDG_CONFIG_HOME` or `~/.config/jarvis/config.toml` | configfile.py:~253 `default_config_path` | ✅ |
| People catalog | `~/.config/jarvis/people.toml` (or `[paths] people_file`) | people.py:83, config.py:139 | ✅ (same dir) |
| Voice store | `~/.config/jarvis/voices/` (or `[diarize.voiceid] store_dir`) | voiceid.py:122, 1124 | ✅ (same dir) |
| Sessions | `~/Jarvis_Logs/sessions` (+ `log_dir` `~/Jarvis_Logs`, `temp_dir` `~/Jarvis_Logs/temp_chunks`) | config.py:119-121 | ✅ |
| Vault | `~/obsidian_vault` (`[export.obsidian] vault_path`) | user config.toml:185 | ✅ |
| **Audio archive** | **`/mnt/media/Jarvis_Audio`** | user config.toml:98 | ❌ **missing**. `--restore-audio` and `--archive-audio` fail inside the container. |
| HF models | `~/.cache/huggingface` (8.2 GB measured) | diarize_whisperx.py:305, voiceid.py:430 | ✅ |
| Torch hub | `~/.cache/torch` (721 MB measured) | — | ✅ |
| **HF update-check stamps** | **`~/.cache/jarvis/hf_last_check.json`** | voiceid.py:80, config.py:232/285 | ❌ missing. Not fatal, but each container restart forgets the timestamps and re-checks HF online (`update_check_days = 30`). |
| **Secrets** | **`~/.config/environment.d/jarvis.conf`** (systemd user env: `HF_TOKEN`, `GEMINI_API_KEY`). Also referenced in `~/.zshrc`. | `~/.local/bin/jarvis-record:194-205` imports them via `systemctl --user show-environment` | ❌ Plan says `~/.config/jarvis/env`, which **does not exist**. |
| LLM key variable name | `GEMINI_API_KEY` (`[llm.openai_compat] api_key_env`), plus any preset's `api_key_env` | user config.toml:175-178, llm/presets.py | not named |
| HF token variable | `HF_TOKEN` (`hf_token_env`, config.py:172/225/280) | diarize_pyannote.py:106, diarize_whisperx.py:315 | not named |

### Findings

- **Blocker — §5b "secretos en `env`" and §14 "secretos de `~/.config/jarvis/env`".** These contradict the filesystem. Either create that file as a new artifact (and say so, plus how it is kept in sync with `environment.d`), or use compose `env_file: ~/.config/environment.d/jarvis.conf`. Its `KEY=value` format is compatible with compose's `env_file`.
- **Major — `HOME` inside the container.** `config.py:15 HOME = Path.home()` is resolved at import. `~` in config.toml (`vault_path`, etc.) is expanded with `expanduser`. `default_people_path` / `default_voices_dir` use `XDG_CONFIG_HOME` or `Path.home()`. A UID-1000 process with no passwd entry gets `HOME=/` or whatever the image sets. The plan must require `HOME=/home/<usuario>` (or the matching `XDG_CONFIG_HOME`) **and** mount every volume at the identical host path. Otherwise paths written into notes and JSON, and lookups of existing files, diverge from the host and from the Mac rsync.
- **Major — audio archive mount** (see table). Also say what happens when `/mnt/media` is not mounted on the host: `handle_restore_audio` already prints "disk not mounted" and exits 1, which is acceptable.
- **Nit.** The WhisperX runner subprocess re-resolves its interpreter (`diarize_whisperx.py:386-425`: `$JARVIS_WHISPERX_PYTHON` → `cfg.python_bin` → `sys.executable` if `import whisperx` works → `<repo>/.venv/bin/python`). In the image, `sys.executable` must have whisperx installed. That holds with one venv, but `[diarize.whisperx] python_bin` must not be set in the mounted config.toml to a host-only path. Check the user config.
- **Nit.** `bookmarks.py:23 FIFO_DEFAULT = /tmp/jarvis.fifo` and `recording_state` (`$XDG_RUNTIME_DIR`) apply only to the client, so they have no container impact. The plan's statement that "Marcadores igual" is correct.

---

## 9. Dependencies / packaging

- **Major — §5b "`requirements/server.lock`, generado con `uv pip compile`".** `requirements/base.lock` already exists, is the full server stack (it includes WhisperX, merged 2026-05-17 per requirements/README.md), and is what `scripts/setup.sh:139` and `docker/Dockerfile.test-gpu:57` use. A second lock duplicates it. Reuse `base.lock` for the image. (The in-progress `pyproject.toml` comment already says "the container installs the exact versions from requirements/base.lock", which contradicts the plan. Update the plan.)
- **Major — client install path.** `scripts/setup.sh:131-140` installs `requirements/base.in` on macOS (torch, whisperx, pyannote) and `base.lock` on Linux. Changing only `pyproject.toml` does not make the Mac client light. The plan does not list `scripts/setup.sh`, `scripts/setup-macos.sh` or a new `requirements/client.in` as modified or created. The test "`import jarvis.remote.client` sin torch" passes even when torch is installed, so it does not prove the light install. It needs a venv without torch.
- **Nit — §3.5 "markdown-it-py ya instalado como dependencia de rich".** This is true (base.lock:126-127, rich via pyannote-audio base.lock:336-337). But `rich` itself was not a direct dependency at HEAD. `label_speakers`, `voiceid` and `export_obsidian` import it, so the `[server]` extra must declare `rich` (the in-progress pyproject does).
- **Nit.** The base image `nvidia/cuda:12.6.3-base-ubuntu24.04` matches `docker/Dockerfile.test-gpu:26` ✅. That Dockerfile also shows the uv install, `UV_PYTHON_INSTALL_DIR`, ffmpeg, and the lock check, so reuse them in `Dockerfile.server`.
- **Nit.** Host check: `systemctl is-enabled docker` → `disabled` ✅ (matches the plan's finding). `/var/run/tailscale/tailscaled.sock` exists ✅.

---

## 10. Files the plan omits (Target Scope)

| File | Why it must be in the list |
|---|---|
| `config.example.toml` (Modify) | `tests/test_config_example_defaults.py` fails when the code defaults and the example drift. New `[server]`/`[client]` sections need entries there. |
| `jarvis/configfile.py` schema + `write_template` | The plan mentions configfile, but not that unknown sections only produce a warning (configfile.py:450 "unknown section ignored"). The schema dicts must be extended for `[server]`/`[client]`, or values are silently dropped. |
| `scripts/setup.sh`, `scripts/setup-macos.sh` (Modify) | Light client install (§9). |
| `requirements/base.in` / a client `.in` (Modify/Create) | Same. |
| `tests/test_label_speakers_*.py` (Create) | Characterization test before the `_assign_name` extraction (§5). |
| `jarvis/remote/settings.py` | Exists in the working tree but is not in plan §6. Either the plan or the code is out of date. |

Plan §6 lists new files but does not mark each one Create / Modify / Delete in a single table ("Nuevos", "Modificados", "Otros nuevos" are separate). That is acceptable. But `~/.local/bin/jarvis-record` is outside the repository, so it cannot be in a repo write allowlist. Phrase it as "Create `scripts/jarvis-record-linux` (copied from `~/.local/bin/jarvis-record`); symlink the latter to it (manual step)". Note that it hard-codes `JARVIS_CLI="/home/<usuario>/python/assistant/jarvis-cli"` (line 26) and Jabra device names (lines 99-100). Those must become config or `REPO_ROOT`-relative, like `scripts/jarvis-record-macos:36`.

---

## 11. Reuse opportunities (consolidated)

| Need in plan | Existing code to reuse instead of new code |
|---|---|
| Transcribe an uploaded session with title, bookmarks and language | Stub `<id>.json` + `reprocess_session_with_whisperx` (reprocess.py:197). No `recovery.py` change. |
| FLAC→WAV / clip cutting | ffmpeg argv pattern from `handle_restore_audio` (commands/sessions.py:~438-442). |
| History import and panel rows | `storage.list_sessions` / `SessionListEntry` (storage.py:778-917). |
| Session dir resolution | `storage.resolve_session_dir` (storage.py:55). |
| Is the session exported? | `export_obsidian._find_existing_meeting` (export_obsidian.py:221). |
| Re-finalize after labeling (cheap, in-process) | `storage.re_finalize_session` (storage.py:627). |
| Labeler data | `load_session`, `aggregate_speakers`, `select_top_fragments`, `read/write_speakers_toml` (label_speakers.py:178-307). |
| Name autocomplete and suggestions | `people.search_people` (424), `find_candidates` (504), `resolve_canonical` (387). |
| voiceid suggestion and confidence; skip-labeling rule | `voiceid.load_sidecar` (~1079), `cfg.diarize.voiceid.threshold` (config.py:276). |
| Capture metrics for the manifest | `capture.measure_wav_levels` (capture.py:85). |
| Recording on the client | Existing `jarvis --mode single … --session-id-file` path (cli.py:133-142, 1748-1756), driven by the client, rather than a re-implementation. |
| Lock file | `requirements/base.lock`. |
| Dockerfile scaffolding | `docker/Dockerfile.test-gpu`. |
| Test fixtures | `tests/conftest.py` `base_config` (38), `session_factory` (151), `people_toml_path` (94). `llm/mock.py` `MockLLMClient` for summarize without network. |

---

## 12. Finding count

- Blockers: 6 (§2 re-finalize+summarize chaining; §3 retranscribe_session double pass/ghost-only; §3 FLAC vs WAV; §6 double export; §7 speakers.toml ≠ labeled; §8 secrets path).
- Majors: ~17. Nits: ~12.
