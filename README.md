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
├── jarvis_dual.py       # entry point (shim que llama al paquete)
├── jarvis/
│   ├── __init__.py
│   ├── config.py        # dataclasses de configuración + autodetect de device
│   ├── detect.py        # detección de dispositivos y ventana activa
│   ├── capture.py       # dos ffmpeg paralelos + VAD por stream
│   ├── transcribe.py    # worker faster-whisper
│   ├── storage.py       # JSON / TXT / SRT / MD por sesión
│   ├── display.py       # status bar en terminal
│   ├── bookmarks.py     # SIGUSR1 + FIFO listener
│   └── cli.py           # argparse + orquestación
├── JARVIS_ROADMAP.md    # checklist de mejoras
└── README.md
```

## Requisitos

- Python ≥ 3.10 (probado en 3.14)
- `ffmpeg` en `PATH`
- `faster-whisper` + `numpy`
- Linux: PipeWire o PulseAudio (`pactl`)
- macOS: [BlackHole](https://github.com/ExistentialAudio/BlackHole) o similar
  para capturar el audio del sistema
- Windows: dispositivo de captura con loopback (Stereo Mix, etc.)
- GPU NVIDIA (opcional): autodetecta CUDA y usa `float16`; si no hay GPU,
  cae a CPU `int8`.

## Uso rápido

### Interactivo (default)

```bash
python jarvis_dual.py
# Pregunta idioma (es/en/auto) → modo → empieza a grabar.
# Ctrl+C para terminar.
```

### Con flags (sin prompts)

```bash
python jarvis_dual.py --lang en --mode batch --title "Sprint Retro" --no-confirm
```

### Forzar CPU

```bash
python jarvis_dual.py --device cpu --model medium
```

### Cambiar modelo

```bash
python jarvis_dual.py --model large-v3-turbo --compute-type float16
```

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

Integración recomendada en Hyprland:

```ini
bind = SUPER, B, exec, echo "bookmark" > /tmp/jarvis.fifo
```

## Salidas

Cada sesión genera en `~/Jarvis_Logs/sessions/`:

- `session_*.mic.wav` — master del micrófono (respaldo)
- `session_*.others.wav` — master del audio del sistema
- `session_*.txt` — transcripción plana con timestamps
- `session_*.srt` — subtítulos
- `session_*.json` — segmentos + metadata + bookmarks (entrada para el LLM)
- `session_*.md` — markdown estructurado con header, stats por hablante,
  bookmarks, transcript y quality flags

Más un log diario acumulado en `~/Jarvis_Logs/jarvis_log_YYYY-MM-DD.txt`.

## Configuración fina

Los parámetros principales viven en `jarvis/config.py` como dataclasses:

- **`AudioConfig`** — ganancias, umbrales VAD, parámetros de filtros ffmpeg.
- **`WhisperConfig`** — modelo, device, beam, umbrales de calidad,
  temperatura fallback.
- **`PathsConfig`** — rutas de logs y sesiones.

Tunear sugerido:

- Si tu mic capta mucho ruido: subir `silence_rms` a 350-500.
- Si pierdes el inicio de palabras: subir `pre_roll_ms` a 500.
- Si el audio del sistema es muy bajo: subir `system_gain` o `dynaudnorm_g_system`.
- Si los acentos cuelan palabras inventadas: relajar `compression_ratio_threshold`
  (más estricto) a 2.4.

## Plataformas no-Linux

### macOS

Necesitas un dispositivo de loopback virtual (BlackHole 2ch, Loopback, etc.) y
enrutar el audio del sistema a él (multi-output en Audio MIDI Setup).

```bash
ffmpeg -f avfoundation -list_devices true -i ""   # listar índices
export JARVIS_MIC=":0"        # default mic
export JARVIS_MONITOR=":2"    # BlackHole 2ch (ajustar índice)
python jarvis_dual.py
```

### Windows

```cmd
ffmpeg -f dshow -list_devices true -i dummy
set JARVIS_MIC=audio=Microphone (Realtek)
set JARVIS_MONITOR=audio=Stereo Mix (Realtek)
python jarvis_dual.py
```

## Roadmap

Ver [`JARVIS_ROADMAP.md`](./JARVIS_ROADMAP.md) para el plan completo, incluyendo
la integración con Claude (resúmenes, Q&A histórico via embeddings, etc.).
