# Jarvis — Roadmap

Lista viva de mejoras propuestas para el pipeline de transcripción local antes de
conectar con Claude para reportes, resúmenes y Q&A de reuniones.

Marca cada checkbox conforme se vaya implementando.

---

## 0. Base ya implementada en `jarvis_dual.py`

Estado de las mejoras aplicadas en las iteraciones previas sobre el script
original.

### Estabilidad y arranque

- [x] `LD_LIBRARY_PATH` de CUDA configurado **antes** de importar `faster-whisper`
- [x] `pyaudio` eliminado (no se usaba)
- [x] Manejo limpio de `Ctrl+C` con `signal.SIGINT` + handler propio
- [x] `ffmpeg` lanzado con `start_new_session=True` (Python controla su lifecycle)
- [x] Cierre escalonado de `ffmpeg`: `SIGINT (5s) → SIGTERM (3s) → SIGKILL`
- [x] `pactl` con manejo de errores explícito (no `except:` desnudo)

### Captura de audio

- [x] `amix` con `duration=longest` y `normalize=0` (no se corta al pausar audio)
- [x] Ganancias independientes (`MIC_GAIN`, `SYSTEM_GAIN`)
- [x] Pre-procesado en `ffmpeg` por entrada: `highpass=80 → afftdn → dynaudnorm`
- [x] Grabación maestra `.wav` siempre en disco (respaldo + fuente del single-pass)
- [x] Chequeo de RMS **antes** de escribir el chunk

### Chunking

- [x] Chunking por silencio (VAD propio en Python, no por tiempo fijo)
- [x] Pre-roll de 300 ms para no cortar el ataque de las palabras
- [x] Cierre por silencio sostenido (≥ 700 ms)
- [x] Tope duro de 30 s (`MAX_CHUNK_MS`) para no exceder ventana de Whisper

### Transcripción

- [x] Modelo `large-v3` en CUDA con `compute_type="float16"`
- [x] Pregunta de idioma al iniciar: `es` / `en` / `auto`, default `es`
- [x] Modo `auto` restringe detección a `{es, en}` (no confunde con pt/it/ca)
- [x] `temperature=[0.0, 0.2, 0.4, 0.6]` con fallback automático
- [x] `condition_on_previous_text=False` (corta cadenas de alucinaciones)
- [x] Umbrales permisivos para acentos: `log_prob_threshold=-1.5`,
      `compression_ratio_threshold=2.6`, `no_speech_threshold=0.6`
- [x] Filtrado por `no_speech_prob` / `avg_logprob`, no por longitud de string
- [x] Rolling context (últimas frases como `initial_prompt`)
- [x] Glosario abierto eliminado (sustituido por `proper_nouns` quirúrgicos)
- [x] Lista de nombres propios / términos configurables vía CLI (`--names`,
      `--names-file`), prompt interactivo o TOML — inyectados en
      `initial_prompt` para reconocer nombres en otro idioma sin contaminar el
      dominio (ej. "Jacobo" en una conversación en inglés)
- [x] Filtro post-Whisper anti-alucinación con blacklist de firmas de
      subtítulos ("Subtitles by …", "Thanks for watching", "Gracias por ver",
      "♪", "[Music]", …) — overridable desde TOML
- [x] Timestamps reales por segmento (offset del chunk + `seg.start/end`)

### Salidas

- [x] Log diario `~/Jarvis_Logs/jarvis_log_YYYY-MM-DD.txt`
- [x] Por sesión en `~/Jarvis_Logs/sessions/`:
  - [x] `session_*.mic.wav` (master del micrófono)
  - [x] `session_*.others.wav` (master del sistema)
  - [x] `session_*.txt` (texto con timestamps + speaker)
  - [x] `session_*.json` (segmentos con `lang`, `speaker`, métricas, metadata)
  - [x] `session_*.srt`
  - [x] `session_*.md` (estructurado para LLM downstream)

### Portabilidad

- [x] Linux + PipeWire/PulseAudio (default automatic)
- [x] macOS (avfoundation) — requiere `JARVIS_MONITOR` (BlackHole)
- [x] Windows (dshow) — requiere `JARVIS_MIC`/`JARVIS_MONITOR`
- [x] Autodetección de CUDA libs vía `site.getsitepackages()` (no Python-version-hardcoded)
- [x] Autodetección de compute device (`cuda/float16` si hay GPU, `cpu/int8` si no)
- [x] Override por `--device` / `--compute-type` / `--model`

### Robustez

- [x] Health-check post-Popen de ambos ffmpeg (detecta sink/source inválido en 800 ms)
- [x] Mensaje de error útil con stderr del ffmpeg fallido
- [x] Cleanup garantizado de transcriber si la captura falla en el arranque

### Stats por hablante (en `.md`)

- [x] Tabla con `segments | words | talk_time | talk_% | words/min` por hablante
- [x] Útil para que Claude responda "¿quién dominó la reunión?"

---

## 1. Sin esto, Claude verá una pared de texto

### 1.1 Separación de hablantes ("tú" vs "los demás")

- [x] Dos pipelines paralelos de `ffmpeg`: uno para `monitor`, otro para `mic`
- [x] Chunker por silencio independiente para cada pipeline
- [x] Campo `speaker: "you" | "others"` en cada segmento del JSON
- [x] TXT/MD final con turnos entrelazados por timestamp

### 1.2 Esquema de salida pensado para LLM

- [x] Salida adicional `session_*.md` con estructura clara para Claude
- [x] Header con metadata (duración, app, idioma, participantes, parámetros)
- [x] Cuerpo con turnos `[hh:mm:ss - hh:mm:ss] (speaker) texto`
- [x] Sección final de "Quality flags" (segmentos low-conf, chunks al tope, etc.)

### 1.3 Metadata de sesión enriquecida

- [x] `started_at`, `ended_at`, `duration_s`
- [x] `source_app` detectado (Zoom/Meet/Teams/Slack) vía `hyprctl`/`swaymsg`/`xdotool`
- [x] `meeting_title` (ventana activa al iniciar)
- [x] `device_mic`, `device_monitor` (nombres pactl reales)
- [x] Versión del modelo + parámetros de Whisper usados
- [x] `proper_nouns` activos en la sesión (auditoría / contexto para el LLM)
- [x] Estadísticas: `n_segments`, `n_low_confidence`, `bookmarks`
- [x] `silence_ratio` (implementado en §4.14 — tracking en `capture.py::_StreamCapture`)
- [x] `hallucinations_dropped` exportado (implementado en §4.14 — con
      desglose `hallucinations_by_pattern` en `Transcriber`)

---

## 2. Para que sea realmente usable día a día

### 2.4 CLI args y modo no interactivo

- [x] `argparse` con flags: `--lang`, `--mode`, `--title`, `--no-confirm`
- [x] Flags adicionales: `--device`, `--compute-type`, `--model`
- [x] Mantener flujo interactivo como default si no hay args
- [x] Help text útil (`--help`)

### 2.5 Bookmarks en vivo

- [x] FIFO en `/tmp/jarvis.fifo` para bookmarks con label
- [x] Señal `SIGUSR1` para bookmarks sin label
- [x] Atajo de teclado del WM que escriba al FIFO (documentado en README
      sección "Bookmarks durante la sesión" para Hyprland / sway / i3)
- [x] Campo `bookmarks: [{ts, label, offset_s}]` en el JSON y MD

### 2.6 Robustez ante cambios de dispositivo

- [ ] Watcher con `pactl subscribe` que detecte cambio de default sink/source
- [ ] Reinicio automático de `ffmpeg` ante cambio mid-session
- [ ] Reconexión si `ffmpeg` muere antes de Ctrl+C

### 2.7 Configuración externa

- [x] `~/.config/jarvis/config.toml` con XDG / APPDATA discovery
- [x] Loader TOML con merge tipo-checkeado sobre defaults y warnings legibles
- [x] Modelo, idioma default, beam, thresholds, ganancias, VAD, paths
- [x] `proper_nouns` y `hallucination_blacklist` en TOML
- [x] Ruta de logs configurable (`[paths]`)
- [x] `--init-config` para crear template comentado con `--force` para overwrite
- [x] `--config PATH` para usar archivo alternativo
- [x] Prioridad explícita: defaults < TOML < flags CLI
- ~~Bloque `[claude]` preparado para credenciales/endpoints~~ **obsoleto**:
  Goose maneja credenciales de Claude para el agente conversacional. El
  pipeline post-sesión usa el bloque `[llm]` + `[llm.claude]` definido
  en §5.17.

---

## 3. Arquitectura para que Claude se integre limpio mañana

### 3.8 Separar en módulos

- [x] `capture.py` — ffmpeg + VAD + chunking
- [x] `transcribe.py` — `WhisperModel` + worker + filtros (alucinaciones)
- [x] `storage.py` — WAV master, JSON, TXT, SRT, MD
- [x] `detect.py` — source app, window title, devices (cross-platform)
- [x] `cli.py` — entrada interactiva + args
- [x] `configfile.py` — loader TOML con merge sobre defaults
- [x] `diarize.py` — interfaz + `NoopDiarizer` (scaffolding pyannote)
- [x] `display.py` — status line ANSI con degrade off-TTY
- [x] `bookmarks.py` — `SIGUSR1` + FIFO labeled
- ~~`pipelines/claude.py` — preparado para el siguiente paso~~ **obsoleto**:
  reemplazado por `jarvis/pipelines/summarize.py` (§5.18) que invoca al
  `LLMClient` (§5.17) en modo single-shot. La integración interactiva con
  Claude para el agente conversacional vive en Goose, no acá.
- [x] `config.py` — dataclasses para todos los parámetros
- [x] Cargar config desde `~/.config/jarvis/config.toml` (override de defaults)

### 3.9 Diarización con `pyannote-audio` (múltiples voces externas)

**Andamiaje listo** (sin pyannote real). Dividido en dos bloques con
prioridad distinta tras el análisis de dependencias con §5.18:

**Bloque A — Backend Pyannote básico (Fase B.1, pre-pipeline IA)** — **✅ código completado, falta validar con audio real**

Prioridad alta: bloquea que `summary.md` / `decisions.json` /
`action_items.json` salgan con `owner` real en vez de null o
`SPEAKER_03` genérico.

- [x] Campo `speaker_id: str | None` en `TranscribedSegment`
- [x] Lista `speakers: list[SpeakerProfile]` en JSON output
- [x] MD agrupa transcript por `speaker_id or speaker` (Carlos vs
      SPEAKER_00 vs others)
- [x] Tabla `Per speaker` muestra `speaker` y `role` por separado
- [x] Interfaz `Diarizer` + `NoopDiarizer` por defecto
- [x] Flag CLI `--diarize {noop,pyannote}`
- [x] Hook en `cli.py` que llama al diarizer antes de `finalize()`
- [x] Crear `jarvis/diarize_pyannote.py` con `PyannoteDiarizer`
      implementando la interfaz existente (carga lazy de `pyannote.audio`
      para no introducir la dep como obligatoria)
- [x] Procesamiento offline del WAV `*.others.wav` al cerrar sesión,
      antes del finalize
- [x] Asignación de `speaker_id: "SPEAKER_00", "SPEAKER_01", ...` por
      máximo solapamiento temporal; auto-detect del número de speakers
      con override opcional vía `--num-speakers N`
- [x] Bloque `[diarize.pyannote]` en config (pipeline, hf_token_env,
      device, num/min/max_speakers) + template en `--init-config`
- [x] Mapping semi-manual: `<session>.speakers.toml` editable
      post-sesión; auto-creación de template con stats por SPEAKER_XX
      al terminar la diarización
- [x] TUI interactivo `--label-speakers <session_id>` con `rich` + `ffplay`:
      lista SPEAKER_XX detectados, reproduce top-N fragmentos por duración
      (slice del WAV sin temp files), permite asignar nombres con `name <X>`.
      Guarda al `.speakers.toml` en cada cambio (durable contra Ctrl+C) y
      ofrece auto re-finalize al salir. Reduce ~10× el tiempo de etiquetado
      vs editar a mano cuando el usuario no reconoce voces solo por texto
  - [x] **Playback interruptible**: `ffplay` lanzado vía `Popen` no-bloqueante
        con polling de stdin via `select.select` cada 200ms. Enter durante la
        reproducción termina el fragmento y vuelve al prompt
  - [x] **Robustez de TTY** (fix del `^M` en input): `termios` + `tty` para
        forzar modo cooked al entrar al TUI y restaurarlo al salir.
        Defensa contra sounddevice/portaudio/torch dejando la terminal en
        raw mode tras los imports. `_sanitize()` adicional como red de
        seguridad para limpiar control chars del input
  - [x] **Visual feedback de progreso**: checkmarks `✓` para speakers
        asignados / `·` para pendientes, conditional green styling de filas
        asignadas, contador `7/8 con nombre` en el título con coloreado
        dinámico (gris/amarillo/verde), summary en footer
  - [x] **Auto-detección de WAV correcto por speaker**: rol `you` → mic.wav,
        rol `others` (SPEAKER_XX) → others.wav. Aviso explícito si el WAV
        necesario no existe (sesión sin mic o sin system)
  - [x] **TOML round-trip seguro**: `read_speakers_toml` + `write_speakers_toml`
        con escape de comillas, preservación de comentarios de stats, no pisa
        nombres ya editados
- [x] **Layout por sesión: una carpeta por reunión** (2026-05-19). Cada
      sesión vive en `sessions_dir/<id>/` agrupando todos sus archivos
      (`.wav` / `.json` / `.md` / `.txt` / `.srt` / `.metrics.json` /
      `.speakers.toml` / `.bak`). Mejora ergonomía (zipear/compartir/borrar
      una reunión = una operación) y mantiene `ls sessions/` legible. Helper
      `resolve_session_dir()` soporta el layout legacy plano para no romper
      sesiones anteriores; comando `--migrate-sessions` (con `--dry-run`)
      las mueve cuando el usuario quiere unificar
- [x] Comando `jarvis --re-finalize <session_id>` que regenera
      MD/TXT/SRT aplicando el mapping editado; el JSON conserva los
      IDs crudos como source of truth
- [x] Documentación de setup HF + flujo `speakers.toml` en README,
      con secciones de performance esperada
- [x] Flags `--no-mic` / `--no-system` para tests aislados de
      diarización (capturar solo el output del sistema sin que el mic
      añada un "speaker fantasma") — implementado en `DualCapture` con
      guarda de mutua exclusión
- [x] Modo CPU-only con threading explícito (`--cpu`, `--cpu-threads N`,
      `cpu_threads` en `[whisper]` y `[diarize.pyannote]`): propaga el
      mismo techo de cores a CTranslate2 y a torch para que el pipeline
      corra en MacBooks y PCs sin GPU sin re-escribir nada
- [ ] (Pendiente del usuario) Aceptar términos de
      `pyannote/speaker-diarization-3.1` y `pyannote/segmentation-3.0`
      en HF + exportar `HF_TOKEN` + `pip install pyannote.audio>=3.3`
- [ ] (Pendiente del usuario) Smoke test sobre 2 reuniones reales:
      ¿los segmentos atribuidos coinciden con quién habló? (criterio
      subjetivo, no métrica formal en esta etapa)

**Bloque B — Voice fingerprinting automático (Fase E, post-MVP)**

Prioridad media: elimina el paso manual de editar `speakers.yaml` por
sesión. No bloquea valor real porque el mapping manual es ~1 min por
persona y se hace una vez (la cara queda en `voices.json` global).

- [ ] Extraer embeddings de speaker con `pyannote/embedding` por cada
      cluster identificado en la sesión
- [ ] `~/.config/jarvis/voices.json` con embeddings centroide por
      persona + cosine matching threshold configurable
- [ ] Aprendizaje incremental: si el mapping manual de §3.9-A asignó
      `SPEAKER_00 → María`, agregar/actualizar el centroide de María
      con el embedding promedio de esa sesión
- [ ] Auto-mapping en sesiones siguientes: si un cluster matchea > 0.75
      cosine vs un centroide conocido, asignar directamente; si no,
      mantener `SPEAKER_NN` y pedir mapping manual

### 3.10 Embeddings + vector store local (Q&A histórico) — **superseded por §5.19**

> ⚠️ Esta subsección quedó obsoleta tras el diseño de la Capa de IA. La
> decisión final está en **§5.19** (LEANN como vector store, embedding
> `intfloat/multilingual-e5-large`). Se mantiene acá por trazabilidad
> histórica.

- [ ] ~~Embeddings por segmento al cerrar sesión (bge-m3 local o OpenAI)~~
      → ver §5.19
- [ ] ~~Persistencia en SQLite + sqlite-vec o ChromaDB~~
      → reemplazado por LEANN
- [ ] ~~Retrieval top-K como contexto para Claude~~
      → ver cascada en §5.22

### 3.11 Detección automática de inicio/fin de reunión — **N/A (workflow web)**

> ⚠️ No aplica al workflow actual: las reuniones se acceden desde el navegador
> (no hay ventana nativa de Zoom/Meet/Teams para detectar). El start/stop de
> Jarvis se mantiene manual. Si en el futuro se decide auto-detectar por
> título de tab del browser, reabrir esta sección.

- ~~Hook Hyprland al abrir ventana de Zoom/Meet/Teams~~ N/A
- ~~Cierre al cerrar la ventana del cliente de videollamada~~ N/A
- [ ] Fallback opcional: cierre por silencio absoluto sostenido > 30 s
      (posible incluso con workflow web; evaluar después de §5.18 si el
      start/stop manual molesta)

---

## 4. Polish

### 4.12 Display en vivo

- [x] Línea de estado con elapsed, q-size, n_segments (you/others), low-conf
- [x] Implementado con cursor ANSI (`\r\033[K`) — degrada a prints si no es TTY
- [x] RMS instantáneo por stream (`lvl mic=X mon=Y`, ventana móvil de 5 s)
- [x] Health check inicial informativo (3 s) + lazy warning a 60 s solo si el
      mic acumuló actividad y el monitor sigue casi mudo (reduce falsos
      positivos cuando la llamada arranca en silencio)

### 4.13 Notificación de escritorio al terminar

- [x] `notify-send` con ruta al `.md` generado (Linux)
- [x] Fallback `terminal-notifier` y `osascript` en macOS

### 4.14 Logs de calidad (`session_*.metrics.json`) — **✅ completado**

Consolida `silence_ratio` y `hallucinations_dropped` de §1.3 + métricas
nuevas en un único artefacto por sesión. **Bloqueador real para tunear
Whisper/VAD con datos en vez de intuición**, y prerequisito para confiar en
que el summarizer (§5.18) recibe transcripts limpios.

- [x] Crear `jarvis/storage.py::write_metrics()` que produzca
      `session_*.metrics.json` al finalizar, con schema:
      ```json
      {
        "whisper": {
          "avg_logprob_histogram": {...},
          "no_speech_prob_histogram": {...},
          "temperature_fallback_count": int,
          "temperature_fallback_by_step": {0.0: n, 0.2: n, 0.4: n, 0.6: n},
          "low_confidence_count": int
        },
        "vad": {
          "silence_ratio_mic": float,
          "silence_ratio_monitor": float,
          "chunks_at_max_cap": int,
          "avg_chunk_duration_ms": float
        },
        "audio": {
          "rms_mean_mic": float,
          "rms_mean_monitor": float,
          "rms_p50_mic": float,
          "rms_p95_mic": float
        },
        "hallucinations": {
          "total_dropped": int,
          "by_pattern": {"Subtitles by ...": n, "Thanks for watching": n, ...}
        }
      }
      ```
- [x] **§1.3 silence_ratio**: instrumentado en `_StreamCapture` con
      `frames_total` / `frames_silent` por stream; expuesto vía
      `DualCapture.metrics()`
- [x] **§1.3 hallucinations_dropped**: exportado vía `Transcriber.metrics()`
      con desglose `hallucinations_by_pattern` (Counter por entrada de
      blacklist; pseudo-pattern `<empty_after_normalize>` para texto que
      queda vacío al normalizar)
- [x] Tracking de `temperature_fallback` en `transcribe.py`: cuenta
      `temperature_fallback_count` y desglose por step (`0.2`, `0.4`, `0.6`)
      usando `seg.temperature` de faster-whisper
- [ ] Tests unitarios del schema con `pydantic` o `jsonschema` (opcional;
      el schema está validado con smoke test que cubre edge cases)
- [x] Documentar interpretación en README (sección "Métricas de calidad"
      con tabla síntoma → acción + ejemplos `jq`)

### 4.14.1 Atajo WM al FIFO de bookmarks (§2.5 cierre) — **✅ completado**

Cerrar el último item pendiente de §2.5. Ya está toda la infra del FIFO,
solo falta el binding.

- [x] Bindings Hyprland documentados en README (adaptados a Omarchy):
      - `SUPER+B` → `pkill -USR1` (sin label, libre en Omarchy)
      - `SUPER+ALT+B` → `walker -d -I` → escribe al FIFO (con label).
        **Nota**: en Omarchy `SUPER+SHIFT+B` está ocupado por
        `omarchy-launch-browser`, por eso usamos `SUPER+ALT+B`
      - Tabla con equivalentes para `wofi`/`rofi`/`fuzzel`/`dmenu` si el
        usuario no usa walker
- [x] Snippet equivalente para sway (`bindsym`); nota sobre i3
- [x] Comando de validación documentado: `hyprctl reload && hyprctl configerrors`
- [ ] (Pendiente para el usuario) Copiar los bindings a su
      `~/.config/hypr/bindings.conf` (NO `hyprland.conf` en Omarchy)
      y validar con `hyprctl reload && hyprctl configerrors`

### 4.15 PII / redacción opcional antes de enviar a Claude — **superseded por §5.23**

> ⚠️ Movido a §5.23 con stack concreto (`presidio-analyzer`, whitelist desde
> `proper_nouns`, toggle por perfil de Goose). Se mantiene acá por trazabilidad.

- [ ] ~~Capa configurable con `presidio-analyzer` o regex~~ → ver §5.23
- [ ] ~~Toggle vía config~~ → ver §5.23 (toggle `redact_before_remote` por perfil)

### 4.16 Backup cifrado — **superseded por §5.23**

> ⚠️ Consolidado en §5.23 junto con el resto de medidas de privacidad/seguridad.

- [ ] ~~`age` o `gocryptfs` sobre `~/Jarvis_Logs/`~~ → ver §5.23

### 4.17 Reproducibilidad, diagnóstico y tooling — **✅ completado 2026-05-17 / 19**

Subsección creada retroactivamente para documentar la infra que se construyó
en el camino y no estaba en el roadmap original. **Habilitador silencioso
de las Fases B/C/D**: sin esto, compartir el proyecto entre máquinas o
debuggear un CUDA OOM exigía horas de yak-shaving.

**Gestión de dependencias reproducible (`uv` + lockfiles)**

- [x] Migración del proyecto a `uv` con Python 3.13 dedicado en `.venv/`
      (resuelve incompatibilidad PEP 668 de Arch + Python 3.14)
- [x] Pipeline `requirements/*.in` (high-level) + `*.lock` (resueltos
      deterministas) compilados con `uv pip compile`
- [x] **Unificación de venvs** (2026-05-17 tarde): pineamos
      `torch>=2.7,<2.9` (CU12 nativo) y mergeamos WhisperX al venv
      principal. Resultado: −7 GB de disco, 1 solo lockfile, setup en
      ~3 min en máquina limpia
- [x] `requirements/README.md` con workflow `compile → sync` y cuándo
      recompilar
- [x] Lockfiles versionados en git para garantizar bit-perfect reproducción

**Bootstrap cross-platform**

- [x] `scripts/setup.sh` idempotente: detecta OS/arch, instala `uv` si
      falta, crea venv, sincroniza lock, valida ffmpeg/portaudio.
      Soporta `--recreate` para nuke + rebuild
- [x] Wrapper shell `./jarvis_dual` que SIEMPRE invoca
      `.venv/bin/python jarvis_dual.py` — elimina la clase de bugs
      donde el usuario corre `python jarvis_dual.py` con el sistema y
      WhisperX no se encuentra (problema reportado por el usuario el
      2026-05-19)

**Diagnóstico (`tools/doctor.py`)**

- [x] Verifica Python, ffmpeg, ffplay, pactl, sounddevice
- [x] Detecta GPU CUDA + versión + libs disponibles
- [x] Comprueba presencia de `whisperx`, `pyannote.audio`, `faster_whisper`
      en el venv activo
- [x] Imprime resumen accionable: qué está OK, qué falta, comandos
      sugeridos para arreglar

**Manejo robusto de CUDA (CU12 vs CU13)**

- [x] `setup_cuda_libs()` con detección dual: busca
      `nvidia/cublas/lib`, `nvidia/cu12/lib`, `nvidia/cu13/lib` y los
      agrega todos al `LD_LIBRARY_PATH` antes de importar
      faster-whisper / WhisperX
- [x] Coexistencia limpia: `torch 2.8` (CU12) + `nvidia-cublas-cu12`
      explícito + WhisperX usando CU12 sin conflictos
- [x] Banner de device al arrancar (`_print_device_banner`) que
      muestra GPU detectada / fallback a CPU + razón, eliminando la
      duda silenciosa "¿está usando la GPU realmente?"

**Tooling de análisis**

- [x] `tools/compare_models.py` — comparativa Whisper `large-v3` vs
      `medium` vs `small` sobre el mismo WAV (CPU o CUDA): mide load
      time, transcribe time, realtime factor, Jaccard de vocabulario
      vs baseline, dump de primeras N líneas para inspección manual.
      **Justificó datamente** el snappy-mode auto-tune de WhisperX
      (Jaccard 0.953 medium vs large-v3 en podcast técnico)
- [x] `tools/spike_whisperx.py` — runner standalone para procesar un
      WAV con WhisperX y emitir `.whisperx.md`. Auto-detecta GPU,
      soporta `--cpu-threads`, hace pre-import threading env setup
- [x] `tools/run_whisperx.py` — subprocess oficial invocado por
      `WhisperXDiarizer` con contract JSON estable, retry-on-OOM
      (batch halving), CPU threading optimization, error parsing
      con hints accionables

---

## 5. Capa de IA (post-transcripción)

Stack que se monta **encima** del pipeline de captura/transcripción ya
existente (§0-§4). La fase local-de-grabación produce los `.md/.json` por
sesión; esta capa los convierte en un asistente conversacional con acceso a
contexto histórico, Jira, Bitbucket, Confluence y agenda.

**Stack de referencia para el MVP (Claude-only)**:

| Componente | Elección | Notas |
|---|---|---|
| LLM | **Claude Sonnet 4.5** vía ACP (subscripción) | fallback automático a Anthropic API key |
| Reranker | `BAAI/bge-reranker-v2-m3` | ~1.2GB, on-demand, cross-encoder en CPU/GPU (no LLM) |
| Embeddings (RAG) | `intfloat/multilingual-e5-large` | ~1.4GB, on-demand durante index, CPU/GPU |
| RAG | **LEANN** (graph-based, MCP-native) | 97% menos storage que FAISS |
| Agente | **Goose** (Rust, MCP-native) | CLI + desktop |
| PII (opcional) | **presidio-analyzer** | local, sin LLM, opt-in por perfil |

> **Decisión de arquitectura (2026-05-17)**: arrancar con **Claude como único
> LLM** del MVP. Razones:
> 1. La subscripción ACP ya está paga → costo marginal cero por token.
> 2. Simplicidad operativa: un solo cliente, sin orquestación multi-modelo.
> 3. Contexto 200K → la reunión entera entra en una llamada, sin
>    map-reduce ni chunker.
>
> La **capa de modelos locales (Ollama: Gemma 3 12B QAT, Qwen 2.5
> 7B/3B)** está completamente diseñada y queda como **mejora opcional
> post-MVP** en §7. Se activa cuando aparezca alguna de estas señales:
> rate limits ACP recurrentes, necesidad de procesamiento offline /
> air-gapped, costo desbordado si se cae la subscripción, o latencia
> inaceptable en sub-tareas (router/reranker conceptual). Mientras
> tanto, mantenemos esa parte fuera del crítico para no inflar la
> complejidad.

**Patrón general del MVP**: `LEANN local → reranker local → Claude`. Sin
routing, sin cascada de modelos, sin chunker. El ahorro de tokens viene del
prompt caching de Anthropic y del reranker local (mandar 5 chunks en vez de
50), no de pre-procesar con LLMs locales.

### 5.17 Cliente Claude unificado (`jarvis/llm/claude.py`)

Abstracción única para invocar Claude. El `LLMClient` queda diseñado para
poder enchufar otros proveedores en el futuro (ver §7), pero el MVP
solo implementa Claude.

- [ ] Clase `LLMClient` con interfaz uniforme
      `complete(messages, *, max_tokens, cache_breakpoints=None) → Response`.
      Mantener la abstracción explícita aunque hoy solo haya una
      implementación, para no tener que refactorear cuando aparezca otra
- [ ] Cliente ACP (subscripción): wrapper sobre el endpoint de Claude Agent
      Protocol, con session reuse para aprovechar caching de Anthropic
- [ ] Cliente Anthropic API: con `anthropic` SDK oficial, `api_key` desde
      env `ANTHROPIC_API_KEY`
- [ ] **Política de fallback automático**: intentar ACP primero. Si recibe
      429 o `overloaded_error`, hacer reintentos exponenciales (3
      máximos). Si sigue fallando, fallback a la API key. Loguear el
      switch visible en el agente
- [ ] Bloque `[llm]` en `~/.config/jarvis/config.toml`:
      ```toml
      [llm]
      provider = "claude"          # único valor soportado por el MVP
      model = "claude-sonnet-4-5"
      max_input_tokens = 180000    # margen sobre 200K
      max_output_tokens = 8192

      [llm.claude]
      mode = "acp"                 # acp | api
      api_key_env = "ANTHROPIC_API_KEY"
      fallback_to_api = true       # auto-fallback ACP → API on 429
      ```
- [ ] Tracking de tokens y costo equivalente por llamada
      (entrada en `agent_audit/`, ver §5.23)
- [ ] Mock client para tests: `jarvis/llm/mock.py` que graba
      `(prompt_hash, response)` y los reproduce para tests deterministas
- [ ] Hook en `cli.py` que descarga Whisper (`del model;
      torch.cuda.empty_cache()`) al cerrar sesión, antes del pipeline
      post-sesión. Libera VRAM aunque el LLM sea remoto: los
      embeddings/reranker la usan al re-indexar

### 5.18 Pipeline post-sesión (`jarvis/pipelines/summarize.py`)

Con Claude 200K de contexto, una reunión típica (hasta 4-6 h ≈ 60–90k
tokens) entra **en una sola llamada**. Single-shot, sin chunker. La versión
map-reduce con modelos locales 7-14B queda como mejora opcional en §7.2.

> **Dependencia**: requiere §3.9 Bloque A (PyannoteDiarizer real)
> completado, para que el `transcript.md` que se le pasa a Claude ya
> tenga atribución `speaker_id` por segmento. Sin esto, los campos
> `owner` / `assignee` de `decisions.json` / `action_items.json` salen
> nulos o con identificadores genéricos.

- [ ] `summarize.py`: prompt único que toma el `.md` completo + metadata
      (lang, fecha, participantes inferidos) y devuelve:
      - `session_*.summary.md` (200-400 palabras, narrativa fluida en
        español)
      - bloque JSON al final que se parsea y se escribe en archivos
        separados:
        - `session_*.decisions.json`:
          `[{id, text, owner, context, source_ts}]`
        - `session_*.action_items.json`:
          `[{id, task, assignee, due, source_ts, source_speaker}]`
- [ ] Estructurar el prompt con **prompt caching de Anthropic**: system
      prompt + few-shot + esquema JSON van marcados como cacheables; el
      transcript va como input dinámico. Reduce significativamente el
      costo de re-procesar varias sesiones seguidas
- [ ] **Guardrail de tamaño**: si el transcript supera `max_input_tokens`
      (config, default 180K), abortar con error claro recomendando activar
      el pipeline map-reduce de §7.2. No hacer fallback silencioso
- [ ] Validación de schema con `pydantic`; si parse falla, reintento (max
      2) con prompt correctivo ("the previous response had this error,
      return only valid JSON for the schema below")
- [ ] Hook en `cli.finalize()` que dispara el pipeline en background
      (subprocess detached) sin bloquear el cierre de la CLI
- [ ] Idempotencia: si `summary.md` existe y el hash del `transcript.md`
      no cambió, no re-procesar. Flag `--re-summarize` para forzar
- [ ] CLI standalone `jarvis summarize <session_id|path>` para re-correr
      ad-hoc
- [ ] Métricas en `session_*.summary.metrics.json`:
      `{provider, model, input_tokens, output_tokens, cache_read_tokens,
      cache_write_tokens, latency_ms, cost_estimate_usd, retries_json}`

### 5.19 Indexación RAG con LEANN

Búsqueda semántica sobre todo el histórico (raw + summaries + decisions +
action_items).

- [ ] `uv tool install leann-core --with leann` (instalación global)
- [ ] Validar embedding multilingüe: `intfloat/multilingual-e5-large`
      (default propuesto) vs `BAAI/bge-m3` (alternativa con mejor recall
      en queries cortas)
- [ ] Build inicial:
      ```
      leann build meetings \
        --docs ~/Jarvis_Logs/sessions \
        --embedding-model intfloat/multilingual-e5-large \
        --embedding-mode sentence-transformers \
        --backend hnsw
      ```
- [ ] Estructura **single-index con metadata** (no múltiples índices):
      `{type: raw|summary|decision|action_item, session_id, ts, speaker,
      source_app, lang}` — aprovecha el metadata filtering nativo de LEANN
- [ ] Daemon systemd `leann-watch-meetings.service` con `leann watch meetings`
      (detecta cambios incrementales vía Merkle tree, re-indexa solo lo nuevo)
- [ ] Estrategia de retrieval: priorizar `type=summary` con boost,
      bajar a `type=raw` solo si el match es < threshold
- [ ] Validación CLI: `leann search meetings "qué decidimos sobre rollout"`
- [ ] Documentar latencia típica de re-index (segundos por sesión nueva)

### 5.20 MCP servers (extensiones del agente)

Cada uno expone capacidades como tools al agente. Goose los registra vía
config y los invoca según necesidad.

- [ ] **`leann_mcp`** (incluido en LEANN): habilitar para semantic search
      sobre el índice `meetings`
- [ ] **`jarvis-control` MCP (nuevo, propio)** en `jarvis/mcp/control.py`,
      escrito con `mcp` SDK de Python, expone:
      - `start_recording(title, lang, names)`
      - `stop_recording()`
      - `list_sessions(filter, limit, since, until)`
      - `get_session(session_id) → {md, summary, decisions, action_items}`
      - `add_bookmark(label)` (escribe al FIFO existente)
      - `get_session_status()` → estado del proceso actual
- [ ] **Atlassian Remote MCP** (oficial, OAuth) — cubre Jira + Confluence
- [ ] **Bitbucket MCP** — oficial Atlassian o community según instancia
      (Cloud vs Server/Data Center)
- [ ] **Calendar MCP** — Google Calendar (`mcp-google-calendar`) o CalDAV
      según proveedor de agenda real
- [ ] **filesystem MCP** apuntando a `~/Jarvis_Logs/sessions/` y `~/Notes/`
      (read-only) — fallback / acceso directo cuando RAG no alcanza
- [ ] Opcional: middleware/MCP de **redacción PII** pre-prompt (§5.23)
- [ ] Documentar en `mcp/README.md` qué hace cada server y qué scopes pide

### 5.21 Agente Goose

Runtime que orquesta MCP + invoca a Claude.

- [ ] Instalar Goose CLI (`download_cli.sh`); desktop opcional
- [ ] Configurar provider via **ACP** (subscripción Claude existente) como
      default — sin costo extra por token
- [ ] Configurar provider **Anthropic API key** como fallback (cuando se
      tocan rate limits de la subscripción)
- [ ] Perfiles de agente en `~/.config/goose/profiles/`:
      - `meetings`: leann + jarvis-control + filesystem
      - `tickets`: leann + atlassian + bitbucket
      - `daily`: todos los MCP (uso general)
      - `code-review`: bitbucket + filesystem (sin leann/meetings)
- [ ] System prompt por perfil:
      - responder en español rioplatense
      - citar fuentes (`[session_2026-05-12_sprint-retro]`, `[JIRA-PROJ-123]`)
      - no inventar; si no encuentra contexto, decirlo explícitamente
- [ ] Smoke test E2E: pregunta cross-meeting + cross-ticket
      ("¿qué decidimos sobre el rollout y qué tickets de Jira tocó eso?")
- [ ] CLI wrapper `jarvis ask "..."` que invoca Goose con perfil `daily`
- [ ] CLI `jarvis chat` (REPL multi-turno con contexto persistente)

### 5.22 Optimizaciones del pipeline RAG (Claude-only)

Reduce consumo de subscripción Claude y latencia **sin introducir LLMs
locales**. La versión con router/compresor local (Qwen 3B / Gemma 3 12B)
queda como mejora opcional en §7.3.

- [ ] **Reranker local** (`bge-reranker-v2-m3` vía sentence-transformers):
      post-LEANN reordena top-50 a top-5 por relevancia real (no solo
      similitud semántica). Cross-encoder en CPU/GPU, ~200ms para 50
      pares. **Acá ahorrás más que con cualquier truco LLM**: pasás de
      mandar 50 chunks a mandar 5
- [ ] **Prompt caching de Anthropic**: estructurar system prompt +
      few-shot + glosario + lista de personas en la sección cacheable
      (TTL 5 min, 1h con extended caching). Reduce ~80% el costo de
      tokens repetidos en consultas seguidas
- [ ] **Caché de respuestas frecuentes**: hash de
      `(prompt_canonicalizado + contexto_recuperado)` → respuesta
      cacheada por 24h en `~/.cache/jarvis/agent_cache.sqlite`. Hit
      cuesta 0 tokens
- [ ] Métricas trackedeas: `tokens_remote_per_query`,
      `tokens_cached_per_query`, `cache_hit_ratio`, `rerank_skipped`
      (cuando RAG devolvió < 5 chunks), `latencia_p50/p95`,
      `cost_estimate_per_query`
- [ ] Dashboard simple (TUI con `rich` o `textual`) que muestre el
      ahorro real: tokens enviados vs evitados por caching/rerank,
      costo equivalente vs costo cacheado

### 5.23 PII / consentimiento / seguridad

- [ ] **Aviso de grabación**: toggle en `config.toml` para anunciar al inicio
      de la sesión (texto/audio configurable). Considerar requisitos legales
      locales (consentimiento explícito según jurisdicción)
- [ ] **PII redaction opcional pre-prompt remoto**: `presidio-analyzer`
      para detectar y tachar emails, teléfonos, DNIs, IBANs, CBUs, nombres
      no whitelisted (whitelist = `proper_nouns` configurados)
- [ ] Toggle `redact_before_remote = true|false` por perfil de Goose
- [ ] Audit log de queries enviadas a Claude (qué chunks, qué tools,
      qué prompt final) → `~/Jarvis_Logs/agent_audit/YYYY-MM-DD.jsonl`
- [ ] Backup cifrado de `~/Jarvis_Logs/` con `age` o `gocryptfs`
      (consolida §4.16 existente)
- [ ] Política de retención: rotar logs > 90 días a backup encriptado
      separado o purgar según preferencia

### 5.24 Observabilidad y rate limits

- [ ] Métricas por sesión de agente: latencia por capa (retrieval →
      rerank → Claude), tokens enviados, tools llamadas, tasa de cache
      hits (Anthropic prompt cache + cache de respuestas)
- [ ] Detección de rate-limit Claude ACP (HTTP 429 / mensaje específico)
      → fallback automático a Anthropic API key con aviso visible al
      usuario
- [ ] **Degradación elegante** (sin LLM local en el MVP): si Claude no
      responde por ACP **ni** por API, devolver al usuario los chunks
      rerankeados crudos ("retrieval-only response") con disclaimer claro
      de que no hubo síntesis. No inventar resúmenes
- [ ] Dashboard de consumo diario / semanal: tokens enviados, tokens
      cacheados, costo equivalente Anthropic API (incluso usando ACP, para
      saber cuánto "vale" tu uso), tasa de fallback ACP→API, tasa de
      degradación retrieval-only
- [ ] Alerta opcional (notify-send) cuando el costo equivalente del mes
      supera un umbral configurable: señal temprana de que conviene
      activar §7.2 (pipeline local) o §7.3 (cascada local)

### 5.25 UX / interfaz

- [ ] CLI `jarvis ask "..."` (one-shot, perfil `daily`)
- [ ] CLI `jarvis chat` (REPL interactivo, contexto multi-turno persistente
      vía Goose sessions)
- [ ] Plantillas de reporte invocables: `jarvis report daily`,
      `jarvis report retro <session_id>`, `jarvis report oncall`,
      `jarvis report weekly`
- [ ] (Opcional) Hook Goose Desktop como GUI principal
- [ ] (Opcional avanzado, fuera de v1) Capa de voz bidireccional:
      Piper TTS + wake word (`openWakeWord`) + STT streaming —
      proyecto aparte con su propio loop conversacional, no confundir
      con la grabación de reuniones del §0-§4

---

## 6. Notas de actualización sobre secciones previas

### 6.26 §3.10 obsoleto

§3.10 ("Embeddings + vector store local") queda **superseded por §5.19**.
La decisión de stack es LEANN (no SQLite+sqlite-vec ni ChromaDB) por:
- 97% menos storage en personal data (relevante para escalar a años
  de reuniones)
- Servidor MCP integrado (`leann_mcp`) — pegamento gratis con Goose
- `leann watch` con detección incremental vía Merkle tree
- Sin servicio adicional que mantener (vs ChromaDB server)

### 6.27 §5 (legacy stub) reemplazado

El §5 original ("Integración con Claude — siguiente fase") era un stub de 5
ítems. Reemplazado por §5.17-§5.25 con stack concreto y subdivisión por
componente.

### 6.28 Capa de LLM local movida a §7 (mejoras opcionales) — 2026-05-17

**Decisión**: el diseño completo de la capa local con Ollama (Gemma 3 12B
QAT, Qwen 2.5 7B/3B, map-reduce, cascada con router/compresor) queda
**fuera del MVP** pero **preservado íntegro** en §7. El MVP arranca con
Claude-only (§5.17-§5.18 reescritos) para minimizar tiempo a primer valor
real y complejidad operativa.

Activadores para promover §7 al camino crítico:
- Rate limits de ACP se vuelven recurrentes (>1/semana).
- Necesidad de procesamiento offline o air-gapped.
- Volumen de uso desborda la subscripción y obliga a API key con
  factura mensual > umbral aceptable.
- Latencia inaceptable en sub-tareas (router, reranker conceptual,
  compresor de chunks).

Hasta que alguno se cumpla, §7 queda como referencia de diseño lista
para ejecutar, sin tareas activas.

---

## 7. Mejoras opcionales (post-MVP)

Cada subsección acá representa un eje de mejora **completamente
diseñado pero deliberadamente diferido**. No bloquean el MVP. Se
activan cuando un activador concreto lo justifique (ver §6.28).

### 7.1 Stack de modelos locales con Ollama

Hardware budget: 4070 12GB con Whisper offloaded post-sesión
(~11.5GB libres).

- [ ] Instalar Ollama y systemd unit con flags de eficiencia:
      `OLLAMA_FLASH_ATTENTION=1`, `OLLAMA_KV_CACHE_TYPE=q8_0`
      (~40% menos KV cache), `OLLAMA_KEEP_ALIVE=30m`
- [ ] `ollama pull gemma3:12b-it-qat` — summarizer principal
- [ ] `ollama pull qwen2.5:7b-instruct-q5_K_M` — extractor JSON
- [ ] `ollama pull qwen2.5:3b-instruct-q4_K_M` — router
      (alternativa: `gemma4:e4b`)
- [ ] **Smoke test comparativo** (Gemma 3 12B vs Qwen 14B Q4 vs
      Mistral Nemo) sobre 2-3 reuniones reales — elegir summarizer
      ganador con datos
- [ ] Bloque `[ollama]` en `~/.config/jarvis/config.toml` con
      `base_url`, modelos por slot, `keep_alive`, `ctx_size`
- [ ] Extender `LLMClient` (§5.17) con `provider = "ollama"` para que
      `pipelines/summarize.py` y el agente puedan enrutar a local sin
      cambios estructurales

### 7.2 Pipeline post-sesión map-reduce con modelos locales

Reemplaza el single-shot a Claude de §5.18 cuando uno corre el pipeline
con `provider=ollama`. Necesario porque los modelos 7-14B degradan
calidad > 10k tokens en una sola llamada.

- [ ] `chunker.py`: split del `.md` por bloques de ~3000 tokens con
      overlap de ~200; respetar bordes de turno (no cortar a mitad de
      frase)
- [ ] `map.py`: por cada chunk, prompt al summarizer que devuelve
      `{topics, key_points, quotes_relevantes}` en JSON
- [ ] `reduce.py`: agrega todos los maps + transcript-clave referenciado
      → prompt final que produce `session_*.summary.md` (200-400
      palabras, narrativa fluida en español)
- [ ] `extract.py`: pasada con Qwen 7B (`format=json` de Ollama) que
      produce `decisions.json` y `action_items.json` con los mismos
      schemas que §5.18
- [ ] Métricas extendidas en `session_*.summary.metrics.json`: tiempo
      total, tokens por chunk, reintentos JSON, modelo usado por etapa

### 7.3 Cascada de modelos (ahorro agresivo de tokens remotos)

Reduce consumo de subscripción Claude y latencia con preprocesamiento
local. Objetivo: 30-40% de queries resueltas 100% local; el resto con
~5-10x menos tokens que naive RAG.

- [ ] **Router local** (Qwen 3B / Gemma 4 E4B): clasifica intent
      `{meeting_query, code_query, agenda_query, trivial, chat_general}`.
      Si `trivial` o `chat_general` corto, responde local; si no, escala
      a Claude
- [ ] **Query rewriter** (mismo modelo o Qwen 7B): expande la pregunta
      en 2-3 sub-queries optimizadas para LEANN antes del retrieval
- [ ] **Compresor de chunks** (Gemma 3 12B): toma los 5 top
      rerankeados y los destila a 1 bloque de 500-800 tokens con los
      hechos relevantes para la query antes de mandar a Claude
- [ ] Métricas extendidas: `local_only_ratio`, `compression_ratio`,
      `tokens_saved_per_query`
- [ ] Toggle en config: `[pipeline] cascade = "off" | "rerank_only"
      | "full"` para activar gradualmente

### 7.5 Backend WhisperX para diarización word-level — **✅ implementado 2026-05-17**

Re-pass opcional al cierre con [WhisperX](https://github.com/m-bain/whisperX)
(faster-whisper + wav2vec2 alignment + diarización integrada). Mejora la
atribución de speakers en overlap / turn-taking rápido al asignar speaker
a nivel de PALABRA en lugar de segmento entero.

**Histórico — venv unificado (2026-05-17 tarde)**: inicialmente WhisperX vivía
en un `.venv-whisperx/` aparte porque pineaba `torch~=2.8` y requería
`requires_python<3.14`, incompatible con torch ≥2.10 del venv principal.
Al diagnosticar problemas de duplicación CUDA (CU12 vs CU13), re-pineamos
Jarvis a `torch>=2.7,<2.9` (que sí trae CU12 nativo y es compatible con
CTranslate2). Esto permitió MERGEAR WhisperX al mismo venv. Resultado:
~7 GB de disco ahorrados, un solo lockfile, setup más simple. Se conserva
el subprocess para aislar VRAM (Jarvis libera el modelo live antes del
re-pass) pero ya NO requiere venv aparte.

Activación spike comparativo (2026-05-17, audio de podcast con 3 speakers,
turn-taking limpio sin overlap real):

| Pipeline | Speakers | Turnos | Coincidencia attribution | Wall-time |
|---|---|---|---|---|
| pyannote (default) | 3 | 76 | baseline | live (0 s extra) |
| WhisperX (re-pass) | 3 | 73 | 100% en transiciones | +192.7 s (1.68× realtime CPU) |

WhisperX ganó en agrupación de segments (menos fragmentación) y menos
repeticiones espurias de Whisper. La mejora en overlap no se pudo validar
con ese audio; queda pendiente segundo spike con audio de retrospectiva /
debate.

- [x] Spike `tools/spike_whisperx.py` que procesa WAV y emite `.whisperx.md`
      con turnos por speaker
- [x] Setup de venv aislado con `uv venv --python 3.13 .venv-whisperx`
      (deprecado más tarde: WhisperX ahora vive en `.venv` unificado)
- [x] Backend `whisperx` en `make_diarizer` que invoca subprocess y
      reemplaza segmentos `others` con los enriquecidos word-level
- [x] Re-segmentación por cambio de speaker dentro de un mismo turno de
      Whisper (caso `"yeah no that is right"` → 2 turnos separados)
- [x] CLI `--diarize whisperx`, config `[diarize.whisperx]` con override
      de modelo, device, diar_model
- [x] Fallback no-fatal: si el subprocess falla, transcripción live se preserva
- [x] Auto-tune "live snappy" cuando backend=whisperx: baja a `medium` +
      `min_silence_ms=400` + `max_chunk_ms=10000` automáticamente para
      reducir latencia live ~3×, respaldado por re-pass `large-v3` al
      cierre. Respeta overrides explícitos del usuario (config.toml o CLI)
      via tracking de `cfg.user_overrides`. Justificación empírica:
      Jaccard medium vs large-v3 = 0.953 sobre podcast técnico en inglés,
      −2 palabras únicas en vocabulario (validado en RTX 4070 con
      `tools/compare_models.py`)
- [x] Reproceso completo offline `--reprocess-whisperx <SESSION_ID>` que
      re-transcribe `mic.wav` + `others.wav` desde cero, mergea por
      timestamp y regenera todos los outputs (`.json/.txt/.srt/.md/.metrics`).
      Útil para sesiones grabadas sin `--diarize whisperx` o donde la
      diarización falló por OOM / HF_TOKEN ausente. Hace backup defensivo
      del JSON original como `.json.bak.<timestamp>`. Refactor reusable:
      extrajo `WhisperXDiarizer.run_on_wav()` (no-merge) y movió
      `write_speakers_template()` de `PyannoteDiarizer` a `jarvis/diarize.py`
      como función libre. Bonus: fix bug donde el backend WhisperX live
      anunciaba "template creado" pero no lo escribía
- [x] Unificación live ↔ reprocess: el flujo live con `--diarize whisperx`
      ahora también re-procesa el `mic.wav` con WhisperX (antes mantenía
      los segments del pipeline live de faster-whisper, lo que daba output
      inconsistente entre live y reprocess sobre el mismo audio). El
      streaming live queda como feedback visual puro; el output final
      siempre lo produce WhisperX vía el helper compartido
      `run_whisperx_on_session_wavs()`. Garantiza que
      `jarvis_dual --diarize whisperx` y `jarvis_dual --reprocess-whisperx`
      produzcan outputs equivalentes sobre el mismo audio (módulo backups
      y métricas de capture/VAD que solo existen en live). Fallback
      preservado: si WhisperX falla sobre ambos WAVs en live, se conservan
      los segments del pipeline live como respaldo
- [x] Bench en GPU NVIDIA: con cuda el re-pass baja de ~3 min a ~100 s
      sobre audio de 57 min (33× realtime). Suficiente para hacerlo
      candidato como default en GPUs ≥8 GB VRAM en una fase futura
- [x] **Liberación de VRAM antes del re-pass**: `Transcriber.unload()` +
      `torch.cuda.empty_cache()` al cerrar la captura, antes de lanzar
      WhisperX. Libera ~1.96 GB (modelo `medium` del live) para que el
      `large-v3` del re-pass entre cómodo en GPUs de 8-12 GB sin OOM
- [x] **Retry-on-OOM** en `tools/run_whisperx.py`: si CUDA OOM con
      `batch_size=N`, reintenta con `batch_size=N/2` hasta llegar a 2.
      Cubre el edge case donde una sesión muy larga acumula activations
- [x] **CPU threading optimization completo** para WhisperX:
      `--cpu-threads N` (default auto = todos los cores) en
      `tools/spike_whisperx.py` y `tools/run_whisperx.py`; setea
      `OMP_NUM_THREADS` / `MKL_NUM_THREADS` / `OPENBLAS_NUM_THREADS` /
      `NUMEXPR_NUM_THREADS` ANTES de los imports (necesario para que
      los kernels nativos los lean), `torch.set_num_threads()` +
      `torch.set_num_interop_threads()`, y pasa `threads=` a
      `whisperx.load_model`. Aprovecha MacBooks sin GPU y PCs Linux/
      Windows sin CUDA al máximo
- [x] **Tracking `cfg.user_overrides`**: el auto-tune snappy-mode
      solo aplica si el usuario NO seteó explícitamente esos
      parámetros (en `config.toml` o CLI). Si el usuario fijó
      `whisper.model_size = "large-v3"` en su config, Jarvis lo
      respeta y no degrada a `medium` aunque el backend sea WhisperX
- [x] **Smart `_resolve_python_bin`** en `WhisperXDiarizer`: prioriza
      `JARVIS_WHISPERX_PYTHON` env var → `cfg.python_bin` → chequea
      si `sys.executable` tiene WhisperX importable → fallback a
      `REPO_ROOT/.venv/bin/python`. Eliminó la clase de bugs donde el
      usuario invocaba `python jarvis_dual.py` con el sistema sin
      WhisperX y el subprocess fallaba con `ModuleNotFoundError`
- [x] **Error parsing accionable** en `WhisperXDiarizer`: detecta
      patrones comunes en stderr del subprocess (CUDA OOM, HF_TOKEN
      missing, model not found) y reformatea el error con hints
      específicos en vez del traceback crudo de WhisperX
- [x] **Fix de phantom speaker `others`**: segments donde pyannote no
      logra asignar speaker_id ahora reciben `SPEAKER_UNKNOWN` en lugar
      del rol genérico `others`. Eliminó una entrada espuria en la
      tabla "per speaker" del MD final
- [x] **Backup defensivo del JSON** en `--reprocess-whisperx`: antes de
      regenerar, copia el JSON original como `<id>.json.bak.<YYYYMMDD_HHMMSS>`.
      Permite undo si el reprocess sale peor que el live
- [x] **Metadata refresh post-reprocess**: `_resolve_effective_whisperx_runtime`
      en `jarvis/reprocess.py` resuelve `auto/auto/auto` a los valores
      reales (`large-v3 / cuda / float16`) para que el MD regenerado no
      muestre metadata stale del run live anterior
- [x] **`run_whisperx_on_session_wavs` helper compartido** en
      `jarvis/reprocess.py`: orquesta WhisperX sobre mic+others
      independientes (mic con `num_speakers=1` para evitar
      sobre-segmentación; others con hints del usuario). Reusable
      desde el flujo live (cli.py post-finalize) y el offline
      (`--reprocess-whisperx`), garantizando outputs equivalentes
- [ ] Segundo spike con audio que SÍ tenga overlap real (retrospectiva,
      backchannels, interrupciones), para cuantificar el beneficio de
      word-level vs segment-level attribution

### 7.4 Backend MLX-Whisper para Apple Silicon (GPU del Mac)

Hoy faster-whisper / CTranslate2 NO soporta MPS, así que en Mac la
transcripción siempre cae a CPU (kernels ARM/NEON). Es funcional —
`medium` corre 3-5× tiempo real en M3/M4 — pero deja la GPU dormida.
[MLX-Whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper)
es el backend canónico de Apple para esto: 5-8× tiempo real en M1,
mayor en M4. Trade-off: dependencia adicional y formato de modelo
distinto (no comparte cache con faster-whisper).

- [ ] Crear interfaz `WhisperBackend` que abstraiga la cara común
      (`load(model_size, device, compute_type)`, `transcribe(wav)`).
      `FasterWhisperBackend` envuelve lo actual sin cambios de
      comportamiento; `MlxWhisperBackend` es el nuevo
- [ ] Detección automática en `resolve_device()`: en macOS Apple
      Silicon + `device == "auto"` proponer `mlx` como backend
      preferido si está instalado, con flag CLI `--whisper-backend
      {faster, mlx}` para override
- [ ] Mapeo de tamaños/cuantizaciones: MLX usa repos propios
      (`mlx-community/whisper-large-v3-mlx-q4`, etc.); resolver el
      alias `medium` → repo MLX equivalente
- [ ] Documentar trade-off de RAM (MLX comparte memoria unificada con
      la GPU, así que `large-v3` en M4 con 16 GB requiere tener libres
      ~6-8 GB)
- [ ] (Stretch) Soporte para
      [whisper.cpp + CoreML](https://github.com/ggerganov/whisper.cpp)
      como segundo backend Mac (más portable pero ~30-40% más lento
      que MLX)
- [ ] Benchmark en M4 vs CPU: documentar speedup real en README y
      decidir si pasamos el default Mac de CPU a MLX

> **Por qué post-MVP**: el speedup es real pero el camino CPU
> funciona hoy para reuniones en vivo. Priorizamos cerrar el pipeline
> Claude (Fase B+) antes de fragmentar la matriz de backends.

---

## Próximos hitos sugeridos (orden propuesto, actualizado)

**Fase A — quick wins de transcripción pre-IA** — **✅ COMPLETADA**

1. **§4.14.1 — Atajo WM al FIFO de bookmarks** ✅
   - Bindings Hyprland documentados en README
   - Snippets equivalentes para sway / i3
   - Resta: copiar al `~/.config/hypr/hyprland.conf` personal

2. **§4.14 + §1.3 consolidados — `session_*.metrics.json`** ✅
   - `DualCapture.metrics()` → silence_ratio, RMS p50/p95/mean, chunks
     emitidos vs chunks al tope (síntoma de VAD malo)
   - `Transcriber.metrics()` → hallucinations desglosadas por patrón
     blacklist, temperature_fallback por step (0.2/0.4/0.6)
   - `write_metrics()` en `storage.py` con histogramas de avg_logprob y
     no_speech_prob, llamado desde `cli.py::main()` post-shutdown
   - Sección "Métricas de calidad" en README con tabla síntoma → acción
     y ejemplos `jq`

3. **§4.17 — Reproducibilidad, diagnóstico y tooling** ✅
   - `uv` + lockfiles (`base.in/.lock`) versionados; setup en máquina
     limpia ~3 min
   - Unificación de venv (Jarvis + WhisperX en uno solo, −7 GB)
   - `scripts/setup.sh` cross-platform + wrapper `./jarvis_dual`
   - `tools/doctor.py` para diagnosticar entorno
   - `setup_cuda_libs()` con detección dual CU12/CU13 +
     `_print_device_banner` al arranque
   - Tooling: `compare_models.py`, `spike_whisperx.py`, `run_whisperx.py`

**Fase A.bis — postergados conscientemente** (NO hacer hasta que muerda):

- §2.6 (hot-swap de devices) — complejo, ROI bajo para uso personal. Esperar
  a que falle en una reunión real para priorizar.
- §3.11 (detección automática de inicio/fin) — N/A actual (workflow web).
  Reabrir solo si se decide auto-detectar por título de tab del browser.

**Fase B — capa de IA mínima viable (Claude-only)** (orden estricto,
cada paso depende del anterior):

2. **PyannoteDiarizer backend (§3.9 Bloque A)** — implementación real
   de pyannote-audio + mapping semi-manual `speakers.yaml`. **Va
   antes** del pipeline de IA porque el extractor genera `owner` /
   `assignee` por segmento; sin diarización real esos campos salen
   nulos o `SPEAKER_03` y el valor del extractor cae fuerte. Mover
   esto a Fase E sería garantizar re-procesar todo después.
3. **Cliente Claude unificado (§5.17)** — `LLMClient` con ACP +
   fallback API key, mock para tests, config y métricas básicas.
4. **Pipeline post-sesión single-shot (§5.18)** — `summarize.py` que
   manda el `.md` completo (ya con speakers reales gracias a B.2) a
   Claude y devuelve `summary.md` + `decisions.json` +
   `action_items.json` con `owner`/`assignee` poblados desde el
   inicio. **Acá empezás a tener valor real.**
5. **LEANN + indexación (§5.19)** — single-index con metadata
   (incluyendo `speaker`) + daemon watch. Como el `transcript.md` ya
   tiene speakers correctos, el índice se construye limpio sin
   re-indexar después.
6. **MCP `jarvis-control` (§5.20)** — ~150 LOC en Python, el único
   MCP que escribís vos. Resto son terceros.
7. **Goose + ACP (§5.21)** — agente online con perfil `meetings`.
   Primer chat real funcionando.

**Fase C — integraciones externas**:

8. **Atlassian + Bitbucket MCP (§5.20)** — OAuth, sin código propio.
   Perfil `tickets`.
9. **Calendar MCP (§5.20)** — según proveedor.

**Fase D — optimización y producción**:

10. **Optimizaciones RAG (§5.22)** — reranker local + prompt caching
    Anthropic + caché de respuestas. Reduce el consumo
    significativamente sin tocar el stack.
11. **PII + audit + observabilidad (§5.23, §5.24)** — antes de
    cualquier uso con información sensible de clientes.

**Fase E — mejoras de transcripción** (en paralelo o post-Fase D según
uso):

12. **Voice fingerprinting (§3.9 Bloque B)** — auto-mapping
    `SPEAKER_NN → persona conocida` por embedding centroide. Elimina
    el paso manual de editar `speakers.yaml`. Sin esto, manejás
    nombres editando ese archivo una vez por sesión nueva con
    voces nuevas.
13. **Hot-swap de devices (§2.6)** — postergado conscientemente
    (ver Fase A.bis).
14. **Voz bidireccional (§5.25)** — proyecto aparte, opcional
    avanzado.

**Fase F — opcional (modelos locales)** — activar solo si algún
activador de §6.28 se cumple:

15. **Stack local Ollama (§7.1)** — instalación + smoke test
    comparativo de summarizers. Habilita §7.2 y §7.3.
16. **Pipeline map-reduce con modelos locales (§7.2)** — alternativa
    al single-shot Claude de §5.18 cuando se opera offline o sin
    subscripción disponible.
17. **Cascada con router/compresor local (§7.3)** — ahorro agresivo de
    tokens remotos para alto volumen.

Estado del control de versiones: repo `git` inicializado en `main`,
identidad local configurada, commit inicial con toda la base.
