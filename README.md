# Jarvis — Transcripción local de reuniones con Whisper

Captura tu micrófono y el audio del sistema en paralelo, los transcribe con
`faster-whisper` y produce salidas estructuradas listas para que un LLM (Claude)
genere reportes, resúmenes y responda preguntas sobre tus reuniones.

## Características

- **Captura dual** (mic + monitor del sistema) en dos pipelines `ffmpeg`
  independientes; cada segmento queda etiquetado como `you` o `others`.
- **Chunking por silencio** (VAD propio): los chunks se cortan cuando termina
  una frase, no cada N segundos fijos.
- **Whisper `large-v3`** por defecto, con detección automática de GPU/CPU.
- **Multi-idioma restringido a español / inglés** (forzado o autodetect).
- **Pre-procesado de audio** en ffmpeg (`highpass → afftdn → dynaudnorm`)
  pensado para acentos heterogéneos y voces lejanas en llamadas.
- **Vocabulario propio** (`proper_nouns`): nombres y términos del dominio
  inyectados en el `initial_prompt` para reconocer palabras en otro idioma
  (ej. "Jacobo" en una llamada en inglés) sin contaminar el output.
- **Filtro anti-alucinación** post-Whisper: descarta frases firma del
  dataset de subtítulos ("Subtitles by …", "Thanks for watching", "♪").
- **Configuración externa** en `~/.config/jarvis/config.toml` (XDG-aware) con
  prioridad clara: defaults < TOML < flags CLI.
- **Salidas para humanos y para LLMs**: `.txt`, `.srt`, `.json` y `.md`
  estructurado.
- **Bookmarks en vivo** vía `SIGUSR1` o FIFO en `/tmp/jarvis.fifo`.
- **Status display** en terminal con elapsed, contadores y cola pendiente.
- **Notificación de escritorio** al finalizar.
- **Cross-platform**: Linux (PipeWire/PulseAudio), macOS (avfoundation +
  BlackHole), Windows (dshow). Por defecto se ajusta a tu plataforma.

## Estructura

```
assistant/
├── jarvis_dual.py            # entry point (shim que llama al paquete)
├── jarvis_dual               # wrapper shell: siempre usa .venv/bin/python
├── jarvis/
│   ├── __init__.py
│   ├── config.py             # dataclasses + autodetect device + paths
│   ├── configfile.py         # loader TOML (~/.config/jarvis/config.toml)
│   ├── detect.py             # dispositivos + ventana activa (cross-platform)
│   ├── capture.py            # dos ffmpeg paralelos + VAD por stream
│   ├── transcribe.py         # worker faster-whisper + filtros + unload()
│   ├── storage.py            # JSON/TXT/SRT/MD + resolve_session_dir + migrate
│   ├── display.py            # status bar en terminal
│   ├── bookmarks.py          # SIGUSR1 + FIFO listener
│   ├── diarize.py            # interfaz Diarizer + write_speakers_template
│   ├── diarize_pyannote.py   # backend pyannote-audio (lazy)
│   ├── diarize_whisperx.py   # backend WhisperX (subprocess + run_on_wav)
│   ├── reprocess.py          # --reprocess-whisperx + helper compartido
│   ├── label_speakers.py     # TUI interactiva --label-speakers
│   └── cli.py                # argparse + orquestación
├── tools/
│   ├── doctor.py             # diagnóstico de entorno (Python/CUDA/deps)
│   ├── run_whisperx.py       # subprocess oficial usado por diarize_whisperx
│   ├── spike_whisperx.py     # runner standalone para spikes
│   └── compare_models.py     # benchmark Whisper large-v3 vs medium vs small
├── requirements/
│   ├── base.in / base.lock   # deps Python + WhisperX (versionado en git)
│   ├── cuda.in / cuda.lock   # CUDA libs (opcional, override)
│   └── README.md             # workflow compile → sync
├── scripts/
│   └── setup.sh              # bootstrap cross-platform idempotente
├── docker/
│   ├── Dockerfile.test-cpu   # validar reproducibilidad sin GPU
│   ├── Dockerfile.test-gpu   # validar con NVIDIA
│   └── test-reproducibility.sh
├── config.example.toml       # referencia exhaustiva de todos los campos
├── JARVIS_ROADMAP.md         # checklist de mejoras
└── README.md
```

## Quick Start

```bash
# 1. Instalar uv (gestor de Python/venvs).
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Clonar el repo.
git clone <repo-url> && cd assistant

# 3. Bootstrap automático (detecta OS + GPU; idempotente).
./scripts/setup.sh

# 4. Exportar token de Hugging Face para la diarización.
export HF_TOKEN=hf_xxx   # generar en https://hf.co/settings/tokens

# 5. Validar que todo esté OK.
.venv/bin/python tools/doctor.py

# 6. Correr (usá el wrapper `./jarvis_dual` que SIEMPRE invoca .venv).
./jarvis_dual --diarize whisperx
```

### Antes de correr la primera diarización

Hay que aceptar los términos de uso (gratis, 1 click cada uno) de los modelos
de `pyannote.audio` en Hugging Face. **El doctor te dice cuáles faltan**, pero
la lista completa es:

- https://hf.co/pyannote/segmentation-3.0
- https://hf.co/pyannote/speaker-diarization-3.1
- https://hf.co/pyannote/speaker-diarization-community-1

### Comandos clave de un día normal

| Acción | Comando |
|---|---|
| Grabar reunión con diarización word-level | `./jarvis_dual --diarize whisperx` |
| Re-procesar una sesión vieja con WhisperX | `./jarvis_dual --reprocess-whisperx <id>` |
| Etiquetar speakers escuchando audio (TUI) | `./jarvis_dual --label-speakers <id>` |
| Regenerar MD/TXT/SRT tras editar el `.speakers.toml` | `./jarvis_dual --re-finalize <id>` |
| Migrar sesiones viejas al layout por carpeta | `./jarvis_dual --migrate-sessions` |
| Diagnosticar entorno (Python/CUDA/deps) | `.venv/bin/python tools/doctor.py` |

## Compatibilidad

| OS | Arquitectura | GPU | Estado | Notas |
|---|---|---|---|---|
| Linux | x86_64 | NVIDIA 8 GB+ | ✅ Probado | Setup óptimo. RTX 4070: WhisperX re-pass en ~5-6 s para 1 min de audio. |
| Linux | x86_64 | Sin GPU | ✅ Compatible | CPU-only con `medium`: live a ~3× tiempo real. `setup.sh` skipea CUDA libs. |
| macOS | Apple Silicon (M1-M4) | Integrada (MPS) | ⚠️ CPU-only | `faster-whisper` no soporta MPS; CT2 corre kernels ARM/NEON. Captura de audio del sistema requiere [BlackHole](https://github.com/ExistentialAudio/BlackHole). |
| macOS | Intel | — | ⚠️ Sin probar | Debería funcionar con BlackHole; sin validación end-to-end. |
| Linux | ARM | — | ⚠️ Sin probar | Compatible en teoría; sin validación. |
| Windows | * | * | ❌ No soportado | Usar [WSL2](https://docs.microsoft.com/windows/wsl/) con setup Linux. |

## Requisitos del sistema (manual, antes de `setup.sh`)

`setup.sh` instala todas las deps de Python automáticamente, pero hay algunos
binarios del sistema que dependen del package manager de tu OS:

- **`ffmpeg`** en `PATH` (audio capture + resampling).
  - Linux Arch: `sudo pacman -S ffmpeg`
  - Linux Debian/Ubuntu: `sudo apt install ffmpeg`
  - macOS: `brew install ffmpeg`
- **Audio backend** para captura del sistema:
  - Linux: PipeWire o PulseAudio (`pactl`) — viene en todos los desktops modernos.
  - macOS: [BlackHole 2ch](https://github.com/ExistentialAudio/BlackHole) (`brew install blackhole-2ch`) o Loopback.
- **`uv`** ≥ 0.4 para crear los venvs (paso 1 de Quick Start).

Si algo falta, `tools/doctor.py` te lo va a decir con la línea de comando exacta para fixearlo.

## Diagnóstico (`tools/doctor.py`)

Antes de la primera grabación, después de un cambio de máquina o cuando algo
falla "raro", corré:

```bash
.venv/bin/python tools/doctor.py
```

Imprime un resumen accionable de:

- Versión de Python y si hay `uv` instalado.
- Binarios del sistema (`ffmpeg`, `ffplay`, `pactl`).
- GPU detectada (CUDA + versión de libs) o fallback CPU + razón.
- Presencia de `whisperx`, `pyannote.audio`, `faster_whisper` en el venv activo.
- Token HF en env (`HF_TOKEN`).
- Comando exacto para arreglar cada cosa que falte.

Es el primer comando a correr cuando alguien reporta que "no anda".

## Tooling de análisis (`tools/`)

| Tool | Para qué |
|---|---|
| `tools/doctor.py` | Diagnóstico de entorno (ver arriba). |
| `tools/compare_models.py` | Bench `large-v3` vs `medium` vs `small` sobre el mismo WAV: load time, realtime factor, Jaccard de vocabulario vs baseline. Útil para decidir si bajar de modelo vale la pena en tu hardware. |
| `tools/spike_whisperx.py` | Runner standalone de WhisperX sobre un WAV cualquiera (sin Jarvis). Útil para spikes de calidad o comparativas con audio externo. Auto-detecta GPU; soporta `--cpu-threads`. |
| `tools/run_whisperx.py` | Subprocess oficial invocado por `WhisperXDiarizer` (contract JSON, retry-on-OOM, CPU threading). No se llama directo a mano. |

Ejemplo de comparativa de modelos sobre un WAV de podcast (RTX 4070):

```bash
.venv/bin/python tools/compare_models.py \
    --audio ~/Jarvis_Logs/sessions/session_20260517_181556/session_20260517_181556.others.wav \
    --lang en --device cuda \
    --models large-v3 medium small
```

Output típico:

```
[large-v3] transcribe: 18.0 s  (18.0× realtime)  segments: 98  words: 900
[medium]   transcribe:  5.9 s  (54.6× realtime)  segments: 85  words: 865
[small]    transcribe:  3.4 s  (94.5× realtime)  segments: 89  words: 931

[medium vs large-v3]  speedup 3.01×  Jaccard vocab 0.953
[small  vs large-v3]  speedup 5.22×  Jaccard vocab 0.894
```

→ Confirma datamente cuándo conviene bajar de modelo. El auto-tune "live snappy"
de WhisperX (medium en live, large-v3 en el re-pass) se sustenta en estos números.

## Validar reproducibilidad antes de compartir (opcional)

Si vas a pasarle el repo a otra persona o subirlo, conviene validar que el
setup funcione en una máquina virgen. El proyecto incluye un orquestador
Docker que simula exactamente eso:

```bash
# Pre-requisito: lockfile generado (ya commiteado en el repo; solo recompilá
# si cambiaste base.in). WhisperX vive en el mismo venv que Jarvis.
uv pip compile --python-version 3.13 requirements/base.in -o requirements/base.lock

# cuda.lock es OPCIONAL (override de cublas/cudnn a versiones distintas a
# las que trae torch). Default: skip.
# uv pip compile --python-version 3.13 requirements/cuda.in -o requirements/cuda.lock

# Test "Linux sin GPU" (Ubuntu 24.04 limpia).
./docker/test-reproducibility.sh cpu

# Test "Linux + NVIDIA" (requiere nvidia-container-toolkit en host).
./docker/test-reproducibility.sh gpu

# Ambos.
./docker/test-reproducibility.sh both
```

El script copia el repo a `/tmp/jarvis-reproducibility-test` excluyendo
`.venv*` y `__pycache__/`, buildea la imagen, monta la copia y corre
`setup.sh` + `doctor.py` adentro. Si pasa, podés compartir con confianza.

Limitaciones del test Docker:
- No valida audio capture en vivo (containers no exponen PulseAudio).
- No valida macOS (Docker no provee imágenes Darwin). Para Mac, el colega
  corre `./scripts/setup.sh` nativo y `python tools/doctor.py`.

Ver `docker/Dockerfile.test-cpu` y `Dockerfile.test-gpu` para detalles.

## Uso rápido

### Interactivo (default)

```bash
./jarvis_dual
# Pregunta idioma (es/en/auto) → modo → empieza a grabar.
# Ctrl+C para terminar.
```

### Con flags (sin prompts)

```bash
./jarvis_dual --lang en --mode batch --title "Sprint Retro" --no-confirm
```

### Forzar CPU (MacBooks y PCs sin GPU)

Jarvis soporta inferencia 100% en CPU usando los kernels INT8/AVX2 de [CTranslate2](https://github.com/OpenNMT/CTranslate2) para Whisper y los hilos nativos de PyTorch para pyannote. La idea: que el mismo código corra en una workstation con RTX 4070, en una MacBook M-series y en un laptop sin GPU.

Atajo recomendado:

```bash
# Usa el modelo más liviano y todos los cores disponibles.
./jarvis_dual --cpu --model medium
```

Equivale a `--device cpu` + `cpu_threads = os.cpu_count()` + `compute_type = int8`.

Opciones finas:

| Flag | Qué hace |
|---|---|
| `--cpu` | Atajo de `--device cpu`. Si pasás también `--device`, el explícito gana. |
| `--cpu-threads N` | Limita los threads de inferencia para Whisper **y** pyannote. `0` o ausente = autodetectar (`os.cpu_count()`). |
| `--model {medium,small,base,tiny}` | Bajar el tamaño del modelo es la palanca con más impacto en CPU. `medium` da buena calidad multi-idioma; `small` corre cómodo en MacBooks de 8GB. |
| `--compute-type int8` | Default cuando device=cpu. `int8_float16` y `float32` también funcionan; `int8` es el sweet spot. |

Combos típicos:

```bash
# MacBook M2 (10 cores), sesión normal: medium + int8 + todos los cores.
./jarvis_dual --cpu --model medium

# PC sin GPU con CPU potente (ej. Ryzen 5800X, 8c/16t): limitar a cores
# físicos para evitar contención de caché.
./jarvis_dual --cpu --cpu-threads 8 --model medium

# Laptop débil (4 cores): bajar a small y dejar 1 core libre para el OS.
./jarvis_dual --cpu --cpu-threads 3 --model small
```

Notas de performance:

- **Benchmark empírico interno** (Ryzen 24-thread, INT8, audio en inglés con habla continua):

  | Modelo | Wall-time / duración audio | Calidad vs GPU |
  |---|---|---|
  | `large-v3` | **≈ 1× tiempo real** (alcanza live cómodo) | Idéntica (98.7% segs en bucket `[-0.5, 0)` en ambos) |
  | `medium` | ~2-3× tiempo real | Equivalente para reuniones |
  | `small` | ~5-8× tiempo real | Apta para idiomas mayores; nombres propios peor |

  → En CPUs modernas (12+ cores físicos, M3/M4) `large-v3` rinde tan bien que normalmente no necesitás bajar de modelo. En CPUs con 4-8 cores empezá con `medium`. La señal real para bajar modelo es que `q=...` en la status bar crezca durante la grabación.

- CT2 con INT8 satura típicamente alrededor de **4-8 cores efectivos** sobre los kernels de Whisper (los matmul son chicos). Vas a ver `htop` con picos en pocos cores y caídas entre chunks — eso es normal y no implica que `cpu_threads` no esté funcionando. Lo que importa es el `%CPU` total del proceso durante el pico, no cuántos cores están al 100% simultáneamente.
- `cpu_threads` solo afecta cuando el device efectivo es CPU. Si Jarvis detectó una GPU, se ignora silenciosamente (se loguea solo el device GPU).
- En Apple Silicon (M1/M2/M3/M4), CTranslate2 dispatcha al kernel ARM/NEON automáticamente; no necesitás hacer nada especial. Whisper hoy NO usa la GPU del Mac (ver sección "Mac M-series y la GPU" más abajo).
- Si querés acelerar **solo** la diarización con tu GPU mientras Whisper corre en CPU (caso emulación-Mac + speed real): `--cpu --diarize-device cuda --diarize pyannote`. El `--diarize-device` explícito gana sobre la propagación de `--cpu`.

### Cambiar modelo

```bash
./jarvis_dual --model large-v3-turbo --compute-type float16
```

### Vocabulario propio para una sola sesión

```bash
./jarvis_dual --names "Jacobo, María, BIZSYS"
# o desde archivo (un nombre por línea, '#' para comentar):
./jarvis_dual --names-file ~/equipo.txt
```

Los nombres pasados por flag se **acumulan** con los del TOML.

### Listar dispositivos de audio detectados

```bash
./jarvis_dual --list-sources
```

### Deshabilitar uno de los streams (`--no-mic` / `--no-system`)

Por defecto Jarvis abre **dos** pipelines `ffmpeg` paralelos (mic + monitor del sink) y genera dos masters: `*.mic.wav` (tú) y `*.others.wav` (sistema). Hay escenarios en los que querés grabar uno solo:

| Caso | Flag | Qué pasa |
|---|---|---|
| Probar diarización sobre un podcast / video de YouTube sin que tu voz contamine el lado `others` | `--no-mic` | No se abre el `ffmpeg` del mic, no se genera `*.mic.wav`, los warnings de "mic activo pero monitor silente" se silencian. |
| Dictado puro / monólogo grabado con auriculares | `--no-system` | No se abre el `ffmpeg` del monitor, no se genera `*.others.wav`. |
| Grabación normal de reunión | (ninguno) | Ambos streams activos. |

Ejemplos:

```bash
# Test de diarización: grabo SOLO la salida del sistema (un video con 2 voces),
# sin que mi micrófono añada un tercer "speaker" fantasma.
./jarvis_dual --no-mic --diarize pyannote --title "test diarización podcast"

# Dictado: solo mi voz, no quiero capturar nada del sistema.
./jarvis_dual --no-system --title "notas dictadas"
```

Restricciones y comportamiento:

- `--no-mic` y `--no-system` son **mutuamente excluyentes** (uno de los dos streams debe estar activo; si pasás ambos el CLI sale con código 2).
- Si deshabilitás un stream, se saltan también su picker interactivo (`--no-confirm` no es necesario para evitar la pregunta del lado deshabilitado) y su línea en `🎤 Mic` / `🔊 System` aparece como `(deshabilitado: --no-mic)`.
- El JSON de la sesión (`session_*.json`) y los outputs derivados (`.md`, `.txt`, `.srt`) solo contendrán segmentos del lado activo; `session_*.metrics.json` conserva las dos keys (`mic` y `monitor`) por compatibilidad, con `frames_total=0` para el lado desactivado.
- La diarización (`--diarize pyannote`) corre **solo** sobre el lado `others`, por lo que `--no-mic` es la combinación natural para tests de speaker-diarization sobre audio externo.

## Bookmarks durante la sesión

Marca momentos importantes para que el LLM los priorice en el resumen.

### Por señal (sin texto)

```bash
kill -USR1 $(pgrep -f jarvis_dual.py)
```

### Por FIFO (con texto)

```bash
echo "decisión clave sobre el rollout" > /tmp/jarvis.fifo
```

Integración recomendada en Hyprland.

> **Si usás [Omarchy](https://omarchy.org/)**: editá `~/.config/hypr/bindings.conf`
> (no `hyprland.conf` — ese solo sourcea). Omarchy ya ocupa `SUPER+SHIFT+B`
> para `omarchy-launch-browser`, por eso usamos `SUPER+ALT+B` para el bookmark
> con label, que está libre. El launcher dmenu nativo de Omarchy es `walker`
> (no `wofi`).

```ini
# Bookmark sin label (señal SIGUSR1 al proceso jarvis_dual.py).
# No requiere picker; ideal para marcar "esto fue importante" en el momento.
bind = SUPER, B, exec, pkill -USR1 -f jarvis_dual.py

# Bookmark con label vía FIFO (walker en modo dmenu como picker).
# En Omarchy el browser ocupa SUPER+SHIFT+B, así que usamos SUPER+ALT+B.
bind = SUPER ALT, B, exec, sh -c 'label=$(printf "" | walker -d -I -p "bookmark") && [ -n "$label" ] && echo "$label" > /tmp/jarvis.fifo'
```

Si no usás Omarchy y tu launcher es otro, reemplazá `walker -d -I -p "bookmark"`
por el equivalente:

| Launcher | Comando |
|---|---|
| `wofi` | `wofi --dmenu --prompt "bookmark"` |
| `rofi` | `rofi -dmenu -p "bookmark"` |
| `fuzzel` | `fuzzel --dmenu --prompt "bookmark:"` |
| `dmenu` (i3) | `dmenu -p "bookmark"` |

Equivalente para sway (`~/.config/sway/config`):

```
bindsym $mod+b exec pkill -USR1 -f jarvis_dual.py
bindsym $mod+Alt+b exec sh -c 'label=$(printf "" | walker -d -I -p "bookmark") && [ -n "$label" ] && echo "$label" > /tmp/jarvis.fifo'
```

Después de agregar los bindings, validá con:

```bash
hyprctl reload && hyprctl configerrors
```

Si `configerrors` reporta algo, revisá el snippet y reintentá.

## Salidas

Cada sesión vive en su propia carpeta dentro de `~/Jarvis_Logs/sessions/`:

```
~/Jarvis_Logs/
├── jarvis_log_YYYY-MM-DD.txt        ← log diario acumulado
└── sessions/
    └── session_YYYYMMDD_HHMMSS/     ← una carpeta por sesión
        ├── session_*.mic.wav          ← master del micrófono (respaldo)
        ├── session_*.others.wav       ← master del audio del sistema
        ├── session_*.txt              ← transcripción plana con timestamps
        ├── session_*.srt              ← subtítulos
        ├── session_*.json             ← source of truth (segments + metadata + bookmarks)
        ├── session_*.md               ← markdown estructurado para LLM
        ├── session_*.metrics.json     ← métricas de calidad (ver sección abajo)
        ├── session_*.speakers.toml    ← mapping SPEAKER_XX → nombre real (opcional)
        └── session_*.json.bak.<ts>    ← backup defensivo si hubo --reprocess-whisperx
```

Ventajas: agrupás todos los archivos de una reunión (zipear/compartir/borrar
es una sola operación), `ls sessions/` queda legible aunque tengas cientos
de sesiones, y los `.bak` de reproceso no contaminan el listado raíz.

### Sesiones legacy (layout plano) y migración

Sesiones creadas antes del 2026-05-19 quedaron en layout plano (todos los
archivos directo en `sessions/`). Las herramientas (`--re-finalize`,
`--reprocess-whisperx`, `--label-speakers`) las siguen leyendo sin problema
porque el resolver detecta ambos layouts.

Para migrarlas físicamente a su carpeta nueva:

```bash
# Preview (no toca nada):
./jarvis_dual --migrate-sessions --dry-run

# Migración real:
./jarvis_dual --migrate-sessions
```

Es idempotente: las que ya están en su carpeta se ignoran. Si hay un
conflicto de nombre (archivo del mismo nombre ya existe en nested) se
preserva el legacy con sufijo `.legacy`.

## Métricas de calidad (`session_*.metrics.json`)

Al cerrar cada sesión se escribe un JSON con histogramas y contadores
agregados. **Sin estos datos, tunear `silence_rms` / `mic_gain` / blacklist
es a ciegas**; con ellos podés decidir con números, no con sensación.

### Schema

```json
{
  "session_id": "session_20260517_153000",
  "duration_s": 1842.5,
  "n_segments": 312,
  "whisper": {
    "avg_logprob_histogram": { "[-1.50,-1.00)": 8, "[-1.00,-0.50)": 45, ... },
    "no_speech_prob_histogram": { "[0.00,0.10)": 280, ... },
    "low_confidence_count": 8,
    "temperature_fallback_count": 14,
    "temperature_fallback_by_step": { "0.2": 10, "0.4": 3, "0.6": 1 }
  },
  "vad": {
    "mic":     { "silence_ratio": 0.42, "active_s": 1068, "chunks_emitted": 180,
                 "chunks_at_max_cap": 3, "avg_chunk_duration_ms": 5800 },
    "monitor": { "silence_ratio": 0.78, "active_s": 405, "chunks_emitted": 95,
                 "chunks_at_max_cap": 0, "avg_chunk_duration_ms": 4200 }
  },
  "audio": {
    "mic":     { "peak_rms": 8500, "rms_mean": 1450, "rms_p50": 900, "rms_p95": 5200, "frames_total": 60000 },
    "monitor": { "peak_rms": 5100, "rms_mean": 620,  "rms_p50": 400, "rms_p95": 2100, "frames_total": 60000 }
  },
  "hallucinations": {
    "total_dropped": 7,
    "by_pattern": { "Thanks for watching": 4, "Subtitles by …": 2, "<empty_after_normalize>": 1 }
  },
  "speakers": { "you_segments": 142, "others_segments": 170 },
  "languages": { "es": 305, "en": 7 }
}
```

### Interpretación rápida (cuándo tocar qué)

| Síntoma en `metrics.json` | Qué tocar | Cómo |
|---|---|---|
| `vad.<stream>.silence_ratio > 0.7` y hay habla real | bajar `audio.silence_rms` | a 150-200 |
| `vad.<stream>.silence_ratio < 0.2` | subir `audio.silence_rms` | a 350-500 (ruido pasando como speech) |
| `vad.<stream>.chunks_at_max_cap` > 5% de `chunks_emitted` | el VAD no detecta el fin de frase | bajar `silence_rms` o subir `min_silence_ms` |
| `vad.<stream>.avg_chunk_duration_ms` < 800 | chunks fragmentados en micropausas | subir `silence_rms` a 350-500 |
| `audio.mic.rms_mean < 200` y `rms_p95 < 1000` | mic muy bajo | `pactl set-source-volume @DEFAULT_SOURCE@ 130%` y/o `audio.mic_gain = 2.0` |
| `audio.monitor.rms_mean < 200` con reunión real | sink equivocado o gain bajo | revisar `--monitor-source` o subir `audio.system_gain` |
| `whisper.temperature_fallback_count / n_segments > 0.3` | audio sucio o vocab raro | bajar gain (clipping), revisar `proper_nouns`, considerar `compute_type=float16` |
| `whisper.avg_logprob_histogram` con cola larga en `<=-2.0` | calidad ASR baja en muchos segmentos | mejorar audio (ganancia, ruido), probar `--model large-v3-turbo` |
| `hallucinations.by_pattern` con patrón nuevo recurrente | blacklist desactualizada | agregar el patrón a `whisper.hallucination_blacklist` en TOML |
| `hallucinations.<empty_after_normalize>` alto | mucho silencio/ruido pasando la VAD inicial | subir `silence_rms` o subir `no_speech_threshold` a 0.7 |

### Ejemplos rápidos con `jq`

```bash
# Ratio de silencio del mic en la última sesión
LAST=$(command ls -td ~/Jarvis_Logs/sessions/session_* | head -1)
jq '.vad.mic.silence_ratio' "$LAST"/*.metrics.json

# Top 5 patrones de alucinación que más se descartaron en el último mes
jq -s 'map(.hallucinations.by_pattern) | add | to_entries | sort_by(-.value) | .[:5]' \
   ~/Jarvis_Logs/sessions/*/session_*.metrics.json

# Tasa promedio de temperature fallback (señal de audio difícil)
jq -s 'map({n: .whisper.temperature_fallback_count, t: .n_segments})
       | reduce .[] as $i ({n:0,t:0}; .n += $i.n | .t += $i.t)
       | .n / .t' ~/Jarvis_Logs/sessions/*/session_*.metrics.json
```

## Diarización de hablantes (`pyannote-audio`)

Por defecto, el lado `others` se atribuye genéricamente. Si querés
distinguir quién dijo qué (María vs Carlos vs …), activá el backend
`pyannote`. La info se agrega después de la sesión sobre el WAV
`*.others.wav`, así que no afecta a la transcripción en vivo.

### Setup (una sola vez)

1. **Aceptar términos de uso** en Hugging Face. Son 3 repos gated
   (gratuitos, solo piden tu nombre para tracking de uso):
   - <https://huggingface.co/pyannote/speaker-diarization-3.1>
   - <https://huggingface.co/pyannote/segmentation-3.0>
   - <https://huggingface.co/pyannote/speaker-diarization-community-1>
     (solo si usás `pyannote.audio` 4.x — la 4.x referencia este modelo
     internamente al cargar el pipeline 3.1; en 3.x los primeros dos
     alcanzan)

2. **Generar un token de acceso** en
   <https://huggingface.co/settings/tokens> (basta el rol *read*).

3. **Exportar el token** en tu shell:

   ```bash
   echo 'export HF_TOKEN=hf_xxxxxxxxxxxxx' >> ~/.zshrc   # o ~/.bashrc
   source ~/.zshrc
   ```

   Si preferís otra variable, cambialo en el config:
   `diarize.pyannote.hf_token_env = "MY_HF_TOKEN"`.

> **Nota**: `pyannote.audio` ya viene instalado en `.venv` vía `./scripts/setup.sh`
> (forma parte de `requirements/base.lock`). No hace falta `pip install` manual.

### Activar por sesión

**Caso normal (no sabés cuántos hablantes hasta el final):**

```bash
# Auto-detect, no necesitás configurar nada del número.
./jarvis_dual --diarize pyannote
```

**Para acotar el rango si tenés alguna pista** (mejora accuracy sin
fijar exacto):

```bash
# Sabés que el equipo es de máx 8 personas (pero no sabés cuántas
# atenderán hoy). Esta es la mejor palanca cuando no querés fijar.
./jarvis_dual --diarize pyannote --max-speakers 8

# Sabés que serán al menos 2 (vos + cliente, pero podrían sumarse más).
./jarvis_dual --diarize pyannote --min-speakers 2

# Banda completa.
./jarvis_dual --diarize pyannote --min-speakers 2 --max-speakers 5
```

**Solo cuando lo sabés con certeza** (daily 1:1, standup recurrente):

```bash
# 1:1 → 2 hablantes exactos del lado 'others'... espera, vos hablás
# por el mic (lado 'you'), así que del lado 'others' hay 1 sola voz.
./jarvis_dual --diarize pyannote --num-speakers 1

# Standup donde sabés que conectarán 4 personas (sin contarte a vos).
./jarvis_dual --diarize pyannote --num-speakers 4
```

O dejarlo por default en el config (vale lo mismo: si dejás todo en
blanco, auto-detect):

```toml
[diarize]
backend = "pyannote"

[diarize.pyannote]
# device = "auto"        # auto | cuda | cpu | mps
# num_speakers = 4       # SOLO si lo sabés con certeza
# min_speakers = 2       # cota inferior (sin techo)
# max_speakers = 8       # cota superior (sin piso) — la más útil
```

> **Regla del pulgar**: si tenés que pensar más de 2 segundos qué número
> poner, **no pongas nada y dejá auto-detect**. Es lo que pyannote
> está optimizado para hacer y el costo de equivocarse manualmente
> (forzar 2 cuando había 3, o forzar 5 cuando había 2) es mayor que
> el del auto-detect.

### Asignar nombres reales (`<session>.speakers.toml`)

Al terminar una sesión con `pyannote` o `whisperx`, Jarvis crea un template
dentro de la carpeta de la sesión:

```
~/Jarvis_Logs/sessions/session_20260517_160000/session_20260517_160000.speakers.toml
```

con los hablantes detectados:

```toml
[speakers]
SPEAKER_00 = ""  # 47 segmentos, 12.3 min hablados
SPEAKER_01 = ""  # 22 segmentos, 5.8 min hablados
```

#### Opción A: editar a mano (rápido si reconocés las voces por el texto)

Editá los valores con los nombres reales y regenerá los outputs
derivados (no re-transcribe ni re-diariza, solo reescribe MD/TXT/SRT
con los nombres):

```bash
./jarvis_dual --re-finalize session_20260517_160000
```

#### Opción B: TUI interactivo con audio (`--label-speakers`)

Si la reunión tuvo muchos speakers o no estás seguro de quién es quién
solo leyendo, abrí la herramienta interactiva:

```bash
./jarvis_dual --label-speakers session_20260517_160000
```

Te muestra una tabla con los SPEAKER_XX detectados (stats: segs, talk
time, sample text). Speakers ya asignados aparecen marcados con `✓` y
fila verde; los pendientes con `·` gris. El título incluye un contador
de progreso (`3/8 con nombre`) para que veas el avance de un vistazo.

Seleccionás uno con su número y entra al detalle: top-10 fragmentos por
duración (los más largos suelen ser monólogos limpios, ideales para
identificar voz). Reproducís cada fragmento con `<N>` (`ffplay` sobre
el WAV maestro, sin temp files); **Enter durante la reproducción la
corta** para que no tengas que escuchar todo el fragmento si ya lo
identificaste. Cuando estés seguro, escribís `name Juan` para guardarlo
en el toml.

```
📂 session_20260519_093222  (29:22, lang=en, 3/8 con nombre)
┏━━━┳━━━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━┳━━━━━━━┳────────────┳──────────────┓
┃ N ┃ Speaker         ┃  Talk ┃ Segs ┃ Words ┃ Estado     ┃ Sample text  ┃
┡━━━╇━━━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━╇━━━━━━━╇────────────╇──────────────┩
│ ✓ │ SPEAKER_02      │ 06:43 │  114 │  1067 │ → Juan     │ I thought... │
│ · │ SPEAKER_01      │ 05:39 │   69 │   793 │ —          │ hi guys...   │
│ ✓ │ SPEAKER_06      │ 02:22 │   27 │   308 │ → María    │ Okay, so...  │
└───┴─────────────────┴───────┴──────┴───────┴────────────┴──────────────┘

> 2

🎤 SPEAKER_01  (69 segs, 05:39 talk, 793 words)
   WAV: session_20260519_093222.others.wav

  ┌───┬─────────────────┬──────┬─────────────────────────────────┐
  │ N │ Tiempo          │  Dur │ Texto                           │
  ├───┼─────────────────┼──────┼─────────────────────────────────┤
  │ 1 │ 17:04 → 17:25   │ 21.6s│ do whatever she wants to the…   │
  │ 2 │ 18:26 → 18:46   │ 19.2s│ ordering part the the only thing│
  │ … │                 │      │                                 │
  └───┴─────────────────┴──────┴─────────────────────────────────┘

Comandos: <N> reproducir · name <X> asignar · clear · back · ? ayuda
> 1
▶ 17:04 → 17:25  "do whatever she wants to the board..."
  (Enter para cortar)

> name Fabian
✓ SPEAKER_01 → "Fabian" guardado.
```

Cada `name` se guarda al instante en el `.speakers.toml` (nunca perdés
trabajo si te interrumpen con Ctrl+C). Al salir te ofrece correr
`--re-finalize` automáticamente para aplicar el mapping.

**Requisitos**: `ffplay` (viene con `ffmpeg`, ya dep transitiva del
proyecto) y un terminal con soporte de input (no funciona sobre `ssh`
sin TTY ni si lo redirigís a un pipe). El TUI fuerza modo cooked en la
terminal y restaura el estado al salir, así que es robusto a librerías
(sounddevice, torch) que dejan stdin en raw mode.

#### Source of truth

El `.json` principal conserva los IDs crudos (`SPEAKER_00`) como source
of truth, por si querés rehacer el mapping más adelante. El `.toml` es
editable cuantas veces quieras: cada `--re-finalize` lo aplica.

> **Voice fingerprinting automático** (mapeo cross-session sin etiquetar
> de nuevo cada sesión) está planificado para una fase posterior. Por
> ahora, con cada cara nueva editás el toml una vez (o usás el TUI) y listo.

### Reproceso completo con WhisperX (`--reprocess-whisperx`)

Re-procesa una sesión ya grabada usando exactamente el **mismo pipeline**
que el flujo live `--diarize whisperx`. La única diferencia: no captura
audio nuevo (usa los WAVs ya guardados) y hace backup defensivo del JSON
original. Output **equivalente** al que hubieras obtenido si la sesión
original hubiera corrido con `--diarize whisperx` desde el principio.

Casos típicos:

- Corriste la sesión sin `--diarize whisperx` y querés word-level
  alignment + diarización integrada (lo más común).
- La diarización original falló (HF_TOKEN faltante, OOM, etc.) y querés
  reintentarla sobre los WAVs que sí quedaron en disco.
- Estás iterando sobre los hints de speakers (`--max-speakers`,
  `--num-speakers`) y querés probar varios sin re-grabar la reunión.

```bash
./jarvis_dual --reprocess-whisperx session_20260519_093222 \
    --max-speakers 10 \
    --lang en
```

Qué hace (paso a paso):

1. Localiza `<session>.mic.wav` y `<session>.others.wav` en el
   `sessions_dir`.
2. Hace **backup defensivo** del JSON original como
   `<session>.json.bak.<timestamp>` (la source of truth de los segments
   live, por si querés revertir).
3. Corre WhisperX sobre cada WAV usando el helper compartido con el
   flujo live (`run_whisperx_on_session_wavs`):
   - `mic.wav` con `num_speakers=1` → segmentos con rol `you`, sin
     `speaker_id` (no se necesita; el rol ya identifica al usuario).
   - `others.wav` con los hints `--num-speakers/--min-speakers/--max-speakers`.
4. Mergea los segmentos por timestamp.
5. Regenera todos los outputs (`.json/.txt/.srt/.md/.metrics.json`).
6. Crea `<session>.speakers.toml` con los SPEAKER_XX detectados (solo
   si no existe ya, para no pisar nombres editados).

Diferencias con el flujo live `--diarize whisperx`:

| | Live | Reprocess |
|---|---|---|
| Captura audio | Sí | No (usa WAVs existentes) |
| Streaming feedback en pantalla | Sí | No |
| Output final (md/txt/srt/json) | **Idéntico** | **Idéntico** |
| `metrics.json` con VAD + RMS | Sí | No (capture_metrics vacío) |
| Backup del JSON anterior | No | Sí (`.json.bak.<ts>`) |
| `metadata.reprocessed_at` | Ausente | Presente |

Performance esperada (GPU NVIDIA RTX 4070):

- Sesión de 30 min × 2 WAVs ≈ ~3-5 min totales.
- En CPU multiplicá por 8-12× (~30-60 min).

El reproceso respeta los mismos flags que el flujo live: `--cpu`,
`--cpu-threads`, `--max-speakers`, `--num-speakers`, `--lang`. Si no
pasás `--lang`, lo infiere del `metadata.language` del JSON original.

### Performance esperada

- **NVIDIA (Linux/Windows, p.ej. 4070)**: ~50× tiempo real
  (10 min de audio → ~12 s) en CUDA.
- **Mac Apple Silicon (M1/M2/M3/M4) en CPU**: ~10–20× tiempo real
  (10 min → ~30–60 s). Es el default conservador y **el camino
  recomendado hoy** (ver notas de MPS abajo).
- **Mac Apple Silicon con `--diarize-device mps`** (experimental):
  ~10× speedup adicional cuando funciona, pero hay un bug abierto en
  M4 + PyTorch 2.11 + pyannote 4.0.4 que crashea durante la
  extracción de embeddings ([pytorch/pytorch#181650](https://github.com/pytorch/pytorch/issues/181650)).
  Jarvis activa automáticamente `PYTORCH_ENABLE_MPS_FALLBACK=1` y hace
  **retry en CPU** si la inferencia falla a mitad de camino — la sesión
  termina pero pierde el speedup.
- **Mac Intel / CPU moderna**: ~5–10× tiempo real (10 min → ~1–2 min).
- En todas las plataformas Whisper se descarga de VRAM antes de
  invocar pyannote para evitar OOM.

### Compatibilidad cross-platform

| Plataforma | Whisper | pyannote | Notas |
|---|---|---|---|
| Linux + NVIDIA | ✅ cuda + float16 | ✅ cuda | Recomendado, ~50× realtime |
| Linux + AMD/Intel iGPU | ⚠️ cpu + int8 | ⚠️ cpu | CTranslate2 no soporta ROCm |
| **macOS Apple Silicon (M1–M4)** | **⚠️ cpu + int8** (NEON) | **⚠️ cpu** default, `mps` opt-in | Whisper sin GPU hoy (ver abajo) |
| macOS Intel | ⚠️ cpu | ⚠️ cpu | Sin GPU disponible |
| Windows + NVIDIA | ✅ cuda + float16 | ✅ cuda | Mismo flujo que Linux |

### Mac M-series y la GPU: estado real (2026)

Cosa importante si planeás correr esto en MacBook:

- **Whisper (faster-whisper / CTranslate2) NO usa la GPU del Mac**, ni
  Metal ni MPS. CTranslate2 sigue siendo CPU-only en Apple Silicon
  (hay un PR experimental [#1819](https://github.com/OpenNMT/CTranslate2/pull/1819) pero
  no está mergeado). Esto **no es un bug de Jarvis** — es upstream.
- En la práctica, `medium` en CPU en un M3/M4 corre a 3-5× tiempo real,
  que es **suficiente para grabar y transcribir reuniones en vivo**.
  Usá `--cpu --model medium` y olvidate.
- Si querés exprimir la GPU del M-series para Whisper en serio, hay
  que cambiar de motor: [MLX-Whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper)
  (Apple MLX, 5-8× realtime en M1, más en M4) o
  [whisper.cpp con CoreML](https://github.com/ggerganov/whisper.cpp).
  Está planificado como mejora opcional en el roadmap §7.
- **pyannote SÍ puede usar MPS** vía `--diarize-device mps`, pero con
  el caveat del bug del shader documentado arriba. Default `auto` →
  `cpu` para no sorprender. Si tu combo (versión de torch + pyannote +
  modelo de chip) funciona, ganás ~10× sobre CPU.

> En Mac la instalación de `pyannote.audio` es idéntica
> (`pip install 'pyannote.audio>=3.3,<5'`). El primer `--diarize pyannote`
> descarga ~500 MB de modelos a `~/.cache/huggingface/`.

## Diarización avanzada con WhisperX (`--diarize whisperx`)

Backend opcional que **re-procesa la sesión completa** (mic + others) al cierre usando [WhisperX](https://github.com/m-bain/whisperX). El streaming live durante la grabación es solo feedback visual; el output final siempre lo produce WhisperX sobre los WAVs maestros. Esto garantiza output **equivalente** entre `--diarize whisperx` (live) y `--reprocess-whisperx <session>` (offline) sobre el mismo audio.

A diferencia del pipeline default (faster-whisper + pyannote por máximo overlap), WhisperX:

- Hace **forced alignment word-level** con wav2vec2 (timestamps a sub-100 ms por palabra).
- Asigna speaker a cada **palabra individual**, no al segmento entero. Eso evita el "winner takes all" del backend pyannote estándar en casos de overlap o turn-taking rápido.
- Produce transcripciones con **menos repeticiones espurias** que Whisper (porque usa VAD pre-processing antes del batched inference).
- Procesa **ambos WAVs** (mic y others): tu lado con `num_speakers=1` (sos vos), el otro con diarización completa. Mergeados por timestamp en un solo documento.

Caso de ejemplo donde se nota la diferencia:

- **Pipeline pyannote (default)**: Whisper produce un segmento `[10s-15s] "yeah no that's right exactly"` y pyannote ve `[10s-12s]=SPEAKER_00`, `[12s-15s]=SPEAKER_01`. Por mayoría temporal todo se atribuye a SPEAKER_01: `SPEAKER_01: "yeah no that's right exactly"`. El "yeah no" de SPEAKER_00 se pierde.
- **WhisperX**: el mismo audio queda como dos turnos separados: `SPEAKER_00: "yeah no"` + `SPEAKER_01: "that's right exactly"`.

### Trade-offs

| | Default (pyannote) | WhisperX |
|---|---|---|
| Costo al cierre (CPU) | ~10-30 s | **+~1.5-2× duración del audio** (sesión 10 min → +20 min en CPU) |
| Costo al cierre (GPU) | ~2 s | ~30 s |
| Soporte Mac (MPS) | Sí, opt-in | No (cae a CPU) |
| Mejora overlap | Limitada | Sustancial |
| Calidad transcripción | Buena | Marginalmente mejor (menos repeticiones, agrupación más natural) |
| Deps | `pyannote.audio` | `whisperx + transformers + torchvision` (todo en el mismo venv) |
| Live feedback | Idéntico | Idéntico (la sustitución es solo al cierre) |

### Setup (una vez)

WhisperX se instala automáticamente con `./scripts/setup.sh` desde el 2026-05-17.
Antes vivía en un venv aislado (`.venv-whisperx/`); ahora todo unifica en `.venv`
gracias al pin `torch>=2.7,<2.9` que matchea el requirement de WhisperX 3.8.

```bash
# Si ya corriste setup.sh, WhisperX ya está instalado. Verificá:
.venv/bin/python -c "import whisperx; print(whisperx.__version__)"
```

El primer `--diarize whisperx` descarga el modelo de alineación wav2vec2
(~400 MB para inglés, modelos distintos por idioma) a `~/.cache/torch/`.

> **Histórico**: hasta 2026-05-17 WhisperX vivía en `.venv-whisperx/` aparte
> porque pineaba `torch~=2.8` y Jarvis usaba `torch>=2.10`. Al re-pinear
> Jarvis a torch 2.8 (compatible con CTranslate2/faster-whisper y unificable
> con WhisperX), eliminamos el venv duplicado y ahorramos ~7 GB.

### Uso

```bash
# Reemplaza al pipeline pyannote default. Mismos flags de hints.
./jarvis_dual --diarize whisperx --max-speakers 3

# Combinable con CPU-only.
./jarvis_dual --cpu --diarize whisperx --max-speakers 3 --no-mic
```

Al cerrar la sesión vas a ver:

```
🗣️  Diarizando con backend 'whisperx'...
🔁 WhisperX: ejecutando re-pass (large-v3, cpu, int8) sobre session_*.others.wav ...
[whisperx-runner] audio=session_*.others.wav  model=large-v3  device=cpu
[whisperx-runner] audio_duration=324.6s
[whisperx-runner] transcribed in 73.0s (28 raw segs)
[whisperx-runner] aligned in 11.5s (878 words)
[whisperx-runner] diarized in 108.2s
[whisperx-runner] DONE total=192.7s
✓ WhisperX: 324.6s audio en 192.7s (whisper=73.0s align=11.5s diarize=108.2s).
```

Si el subprocess falla (venv no creado, HF_TOKEN no exportado, OOM, etc.), Jarvis **NO aborta la sesión**: loguea un warning y preserva los outputs del pipeline live. El backend whisperx es siempre una **mejora opcional al cierre**, nunca un punto crítico.

### Configuración fina

Bloque `[diarize.whisperx]` en el TOML. Lo más útil:

```toml
[diarize.whisperx]
# Si tu CPU está justo, usá modelo más liviano solo para el re-pass.
model = "medium"

# Para alinear con el modelo de diarización del backend pyannote estándar
# (más rápido que el default community-1).
diar_model = "pyannote/speaker-diarization-3.1"

# Si tenés GPU NVIDIA, esto baja el re-pass de minutos a segundos.
device = "cuda"
```

### Auto-tune "live snappy" cuando WhisperX está activo

Cuando se detecta `--diarize whisperx`, Jarvis aplica automáticamente un preset que prioriza la responsividad de la transcripción live, sabiendo que el `.md` final será regenerado por WhisperX con `large-v3` al cierre. El preset cambia (solo si el usuario NO los overrideó):

| Campo | Default | Auto-tune | Por qué |
|---|---|---|---|
| `whisper.model_size` | `large-v3` | **`medium`** | 3× más rápido en GPU; Jaccard 0.953 vs large-v3 (vocab casi idéntico). |
| `audio.min_silence_ms` | 700 | **400** | Cierra chunks 300 ms más rápido tras pausas. |
| `audio.max_chunk_ms` | 30000 | **10000** | En monólogos, mostrar líneas cada 10 s en vez de 30 s. |
| `diarize.whisperx.model` | `auto` (hereda) | **`large-v3`** | Forzar calidad full en el re-pass aunque live haya bajado a medium. |

Resultado típico: líneas en pantalla **~1 s** tras una pausa (vs ~3 s con defaults), mientras el `.md` final mantiene calidad `large-v3` gracias al re-pass.

**Para desactivar el preset** y mantener `large-v3` también en live, basta con setear cualquier campo explícitamente en `~/.config/jarvis/config.toml`:

```toml
[whisper]
model_size = "large-v3"   # ← override explícito; el auto-tune lo respeta
```

O por CLI: `--model large-v3 --diarize whisperx`.

Cuando el preset se aplica, Jarvis lo reporta en stdout al inicio:

```
⚡ WhisperX auto-tune: preset 'live snappy' (re-pass al cierre restaura calidad).
   • whisper.model_size: large-v3 → medium
   • audio.min_silence_ms: 700 → 400
   • audio.max_chunk_ms: 30000 → 10000
   • diarize.whisperx.model: auto → large-v3 (re-pass full calidad)
```

## Configuración

Jarvis lee opcionalmente `~/.config/jarvis/config.toml` (en Linux/macOS;
`%APPDATA%/jarvis/config.toml` en Windows). Todo lo que no esté ahí usa los
defaults del código. Los flags CLI siempre ganan sobre el archivo.

### Empezar desde el ejemplo

El archivo `config.example.toml` (en la raíz del repo) lista **todos** los
campos disponibles con sus defaults y comentarios. Usalo como referencia.
Para crearte el tuyo:

```bash
cp config.example.toml ~/.config/jarvis/config.toml
$EDITOR ~/.config/jarvis/config.toml
```

O dejá que Jarvis te genere un template más breve:

```bash
./jarvis_dual --init-config       # crea ~/.config/jarvis/config.toml
./jarvis_dual --init-config --force   # sobrescribe si ya existe
```

Y para usar un TOML fuera de la ubicación canónica:

```bash
./jarvis_dual --config /ruta/a/mi-config.toml
```

Cuando Jarvis carga un archivo te lo confirma al arrancar con
`📄 Config: …`. Si hay claves desconocidas o tipos inválidos, los reporta
como `⚠️ Config: …` y sigue corriendo con los defaults.

### Lo que casi siempre conviene tocar

```toml
[whisper]
language = "es"               # o "en", o "auto"
proper_nouns = [
  "Jacobo",                   # nombres de tu equipo / clientes recurrentes
  # "María",
  # "BIZSYS",                  # productos / jerga interna
]
```

### Tuneo por síntoma

| Síntoma | Qué tocar | Cómo |
|---|---|---|
| Chunks fragmentados en cada micropausa | `audio.silence_rms` | subir a 350-500 |
| Nunca corta y siempre llega al tope | `audio.silence_rms` | bajar a 150-200 |
| Se pierde el inicio de las palabras | `audio.pre_roll_ms` | subir a 500 |
| Mic suena bajito (`lvl mic=<200`) | PulseAudio primero, después `audio.mic_gain` | `pactl set-source-volume @DEFAULT_SOURCE@ 130%`, luego subir gain a 2.0 |
| Audio del sistema bajo | `audio.system_gain` o `audio.dynaudnorm_g_system` | gain 1.3-1.5; dynaudnorm 18-20 |
| Acentos cuelan palabras inventadas | `whisper.compression_ratio_threshold` | bajar a 2.4 (más estricto) |
| Whisper omite habla válida | `whisper.no_speech_threshold` | bajar a 0.5 |
| Whisper inserta "Subtitles by …" o similares | `whisper.hallucination_blacklist` | ya cubierto por default; extender la lista para casos nuevos |

La referencia completa de cada campo está en `config.example.toml`.

## Plataformas no-Linux

### macOS

Necesitas un dispositivo de loopback virtual (BlackHole 2ch, Loopback, etc.) y
enrutar el audio del sistema a él (multi-output en Audio MIDI Setup).

```bash
ffmpeg -f avfoundation -list_devices true -i ""   # listar índices
export JARVIS_MIC=":0"        # default mic
export JARVIS_MONITOR=":2"    # BlackHole 2ch (ajustar índice)
./jarvis_dual
```

### Windows

```cmd
ffmpeg -f dshow -list_devices true -i dummy
set JARVIS_MIC=audio=Microphone (Realtek)
set JARVIS_MONITOR=audio=Stereo Mix (Realtek)
.venv\Scripts\python.exe jarvis_dual.py
```

## Roadmap

Ver [`JARVIS_ROADMAP.md`](./JARVIS_ROADMAP.md) para el plan completo, incluyendo
la integración con Claude (resúmenes, Q&A histórico via embeddings, etc.).