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
- [ ] `silence_ratio` (pendiente; requiere tracking adicional en capture.py)
- [ ] `hallucinations_dropped` exportado al `.md` / `.metrics.json`
      (el contador ya vive en `Transcriber`)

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
- [ ] Atajo de teclado del WM que escriba al FIFO (config Hyprland documentada en README)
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
- [ ] Bloque `[claude]` preparado para credenciales/endpoints (siguiente fase)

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
- [ ] `pipelines/claude.py` — preparado para el siguiente paso
- [x] `config.py` — dataclasses para todos los parámetros
- [x] Cargar config desde `~/.config/jarvis/config.toml` (override de defaults)

### 3.9 Diarización con `pyannote-audio` (múltiples voces externas)

**Andamiaje listo** (sin pyannote real). Falta la implementación del backend.

- [x] Campo `speaker_id: str | None` en `TranscribedSegment`
- [x] Lista `speakers: list[SpeakerProfile]` en JSON output
- [x] MD agrupa transcript por `speaker_id or speaker` (Carlos vs SPEAKER_00 vs others)
- [x] Tabla `Per speaker` muestra `speaker` y `role` por separado
- [x] Interfaz `Diarizer` + `NoopDiarizer` por defecto
- [x] Flag CLI `--diarize {noop,pyannote}`
- [x] Hook en `cli.py` que llama al diarizer antes de `finalize()`
- [ ] Crear `jarvis/diarize_pyannote.py` con `PyannoteDiarizer`
- [ ] Token Hugging Face configurado (env o config)
- [ ] Aceptar términos de `pyannote/speaker-diarization-3.1`
- [ ] Procesamiento offline del WAV `*.others.wav` al cerrar sesión
- [ ] Asignación de `speaker_id: "SPEAKER_00", "SPEAKER_01", ...`
- [ ] Aprendizaje incremental de nombres por huella de voz
  (`~/.config/jarvis/voices.json` con embeddings centroide + cosine matching)

### 3.10 Embeddings + vector store local (Q&A histórico)

- [ ] Embeddings por segmento al cerrar sesión (bge-m3 local o OpenAI)
- [ ] Persistencia en SQLite + sqlite-vec o ChromaDB
- [ ] Retrieval top-K como contexto para Claude

### 3.11 Detección automática de inicio/fin de reunión

- [ ] Hook Hyprland al abrir ventana de Zoom/Meet/Teams
- [ ] Cierre al cerrar la ventana del cliente de videollamada
- [ ] Fallback: cierre por silencio absoluto sostenido > 30 s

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

### 4.14 Logs de calidad

- [ ] `session_*.metrics.json` con histograma de `avg_logprob`, ratio silencio,
      fallbacks de temperature, RMS medio
- [ ] Exportar `transcriber.hallucinations_dropped` y desglose por patrón
- [ ] Útil para tunear parámetros (umbrales, blacklist, ganancias) con datos
      reales en lugar de intuición

### 4.15 PII / redacción opcional antes de enviar a Claude

- [ ] Capa configurable con `presidio-analyzer` o regex
- [ ] Toggle vía config

### 4.16 Backup cifrado

- [ ] `age` o `gocryptfs` sobre `~/Jarvis_Logs/`

---

## 5. Integración con Claude (siguiente fase, fuera de este roadmap)

Reservado para cuando termine la fase local. Apuntes:

- [ ] Cliente Claude (`anthropic` SDK)
- [ ] Pipeline de resumen post-sesión (consumir el `.md` generado)
- [ ] CLI/TUI para hacer preguntas sobre reuniones pasadas
- [ ] Caché de respuestas frecuentes
- [ ] Plantillas de reporte (Daily, Retro, On-call, 1:1)

---

## Próximos hitos sugeridos (orden propuesto)

1. **`session_*.metrics.json` (§4.14)** — barato y desbloquea tunear los
   parámetros (`silence_rms`, `mic_gain`, blacklist) con datos reales en lugar
   de feeling.
2. **`PyannoteDiarizer` real (§3.9)** — el andamiaje está. Crear
   `jarvis/diarize_pyannote.py`, token HF, procesamiento offline del
   `*.others.wav`.
3. **Hot-swap de devices (§2.6)** — `pactl subscribe` + reinicio de los
   `ffmpeg` afectados sin perder la sesión.
4. **`pipelines/claude.py` (§5)** — resumen post-sesión consumiendo el `.md`.
   Bloque `[claude]` en TOML para API key + modelo + plantillas.
5. **Embeddings + vector store (§3.10)** — para Q&A histórico cross-sesión.

Estado del control de versiones: repo `git` inicializado en `main`,
identidad local configurada, commit inicial con toda la base.
