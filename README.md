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
├── jarvis_dual.py        # entry point (shim que llama al paquete)
├── jarvis/
│   ├── __init__.py
│   ├── config.py         # dataclasses de configuración + autodetect de device
│   ├── configfile.py     # loader TOML (~/.config/jarvis/config.toml)
│   ├── detect.py         # detección de dispositivos y ventana activa
│   ├── capture.py        # dos ffmpeg paralelos + VAD por stream
│   ├── transcribe.py     # worker faster-whisper + filtros (alucinaciones)
│   ├── storage.py        # JSON / TXT / SRT / MD por sesión
│   ├── display.py        # status bar en terminal
│   ├── bookmarks.py      # SIGUSR1 + FIFO listener
│   ├── diarize.py        # interfaz diarización + NoopDiarizer
│   └── cli.py            # argparse + orquestación
├── config.example.toml   # referencia exhaustiva de todos los campos
├── JARVIS_ROADMAP.md     # checklist de mejoras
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

### Vocabulario propio para una sola sesión

```bash
python jarvis_dual.py --names "Jacobo, María, BIZSYS"
# o desde archivo (un nombre por línea, '#' para comentar):
python jarvis_dual.py --names-file ~/equipo.txt
```

Los nombres pasados por flag se **acumulan** con los del TOML.

### Listar dispositivos de audio detectados

```bash
python jarvis_dual.py --list-sources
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
python jarvis_dual.py --init-config       # crea ~/.config/jarvis/config.toml
python jarvis_dual.py --init-config --force   # sobrescribe si ya existe
```

Y para usar un TOML fuera de la ubicación canónica:

```bash
python jarvis_dual.py --config /ruta/a/mi-config.toml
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
