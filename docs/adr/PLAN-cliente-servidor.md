> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Plan de construcción: Jarvis cliente-servidor

**Versión 3 — para validar antes de empezar.** Diagrama: [arquitectura-cliente-servidor.html](arquitectura-cliente-servidor.html). Decisiones y alternativas: [ADR-001](ADR-001-cliente-servidor.md).
**Fecha límite:** 2026-12-26 (viaje). Código congelado el 2026-12-23.

> **v4 (revisión Goldfish):** [review/RESOLUCION.md](review/RESOLUCION.md) manda sobre este documento donde se contradicen (cliente = `jarvis-cli --record-only`, un solo worker, estado derivado de archivos, transcripción con `--reprocess-whisperx`).

## 1. Qué construimos

| Pieza | Dónde corre | Qué hace |
|---|---|---|
| `jarvis-client` | Mac, Linux de reserva **y el propio PC** (fuera del contenedor: necesita el audio del sistema) | Graba, empaqueta (FLAC + `manifest.json`) y envía al servidor. Avisa de cada cambio de estado. |
| `jarvis-server` | PC (`pc`), **en un contenedor Docker** con GPU | Recibe sesiones, las pasa por un **flujo de pasos** con colas, y sirve la interfaz web. |
| **Panel web** | Dentro de `jarvis-server` | Ver el estado de cada sesión en cada paso, ver las colas y lanzar cualquier paso a demanda. Incluye la bandeja de etiquetado y el visor del vault. |

Se abre en `http://pc:<puerto>/` desde cualquier navegador de la red Tailscale (Mac, iPhone, iPad, el propio PC).

**Fuera de alcance antes del viaje:** cliente Windows; transcripción en vivo en el cliente; escribir en el vault desde fuera; sincronización del vault hecha por la app (se usa el rsync del Mac); reanudación parcial de subidas.

## 2. El flujo: pasos y colas

Cada sesión pasa por estos pasos. Cada paso tiene un **estado visible** y se puede **relanzar a demanda** desde el panel.

| # | Paso | Quién lo hace | Cola | Comando existente que reutiliza |
|---|---|---|---|---|
| 1 | Recepción | servidor | — | (nuevo: subida + verificación sha256) |
| 2 | Transcripción | worker GPU | **GPU** | `retranscribe_session` / `--reprocess-whisperx` |
| 3 | Etiquetado | **tú** | **Bandeja de etiquetado** | lógica de `label_speakers.py` |
| 4 | Resumen | worker ligero | **Ligera** | `--re-finalize` + `--summarize` |
| 5 | Exportación a Obsidian | worker ligero | **Ligera** | `--export-obsidian` |

Acciones extra a demanda (no forman parte del flujo automático):

| Acción | Cola | Comando existente |
|---|---|---|
| Rediarizar solo (pyannote, sin retranscribir) | GPU | `--reprocess-pyannote` |
| Restaurar audio archivado (si se archivó) | Ligera | `--restore-audio` |
| Cambiar título | inmediato | `--set-title` |
| Aprender voces de todas las sesiones etiquetadas | GPU | `--learn-voices` |

**Tres colas, cada una con su propio orden:**
- **GPU:** un único worker. Nunca hay dos trabajos de GPU a la vez.
- **Ligera:** un único worker, en paralelo a la GPU (el resumen usa el LLM, no la GPU). Así una reunión ya etiquetada no espera a que acabe una transcripción de una hora.
- **Bandeja de etiquetado:** no es un worker; son las sesiones que esperan a que tú pongas nombres. Se quedan ahí el tiempo que haga falta.

**Encadenamiento automático:** al terminar un paso, se encola el siguiente.
- Transcripción terminada → bandeja de etiquetado. **Si voiceid reconoció a todos los hablantes, se salta el etiquetado** y va directo al resumen (los nombres se pueden cambiar después desde el panel).
- Etiquetado guardado → resumen.
- Resumen terminado → exportación.
- Exportación terminada → `hecha`.

**Estados de cada paso:** `pendiente` · `en_cola` · `en_curso` · `hecho` · `fallido` · `cancelado` · `desactualizado`.

**Relanzar un paso desactualiza los siguientes**, porque dependen de él:

| Si relanzas… | Pasa a `desactualizado` | Por qué |
|---|---|---|
| Transcripción | etiquetado, resumen, exportación | Los `SPEAKER_xx` pueden cambiar de número |
| Rediarizar | etiquetado, resumen, exportación | Igual |
| Etiquetado (cambiar nombres) | resumen, exportación | Los responsables cambian |
| Resumen | exportación | El contenido de la nota cambia |

Un paso `desactualizado` muestra el botón "Actualizar". Al relanzar la transcripción, voiceid vuelve a sugerir los nombres por huella de voz, así que reetiquetar suele ser confirmar.

## 3. La interfaz

HTML generado en el servidor, con CSS propio (legible en el móvil, modo oscuro) y un poco de JavaScript propio para refrescar el estado cada 5 s. Sin librerías externas ni CDN.

### 3.1 Panel (`/`)

Tabla de sesiones, la más reciente arriba. Una columna por paso, con el estado en color:

```
Sesión                        Origen  Recepción  Transcripción   Etiquetado      Resumen   Obsidian
Seguimiento OPS   28-dic 10:15  mac     ✔          ✔               ⏳ pendiente     ·         ·
Dev check-in      28-dic 09:00  mac     ✔          ▶ en curso 12m  ·               ·         ·
Sync EDI-Bus      27-dic 16:30  mac     ✔          ✔               ✔               ✖ fallido ·
Arquitectura      27-dic 11:00  pc      ✔          ✔               ✔               ✔         ✔
```

- Filtros arriba: **Por etiquetar (n)**, **En curso**, **Fallidas (n)**, **Todas**.
- Cabecera con el estado de las colas: "GPU: 1 en curso, 2 en espera · Ligera: libre · Etiquetado: 3 pendientes".
- Clic en una sesión → detalle.
- **Sesiones antiguas:** al arrancar por primera vez, el servidor recorre `~/Jarvis_Logs/sessions` y las registra con el estado que deducen sus archivos (hay JSON → transcrita; hay `speakers.toml` → etiquetada; hay `summary.md` → resumida). Así el panel muestra todo el histórico y permite relanzar pasos en cualquiera.

### 3.2 Detalle de sesión (`/session/<id>`)

- Metadatos: título (editable), origen, fecha, duración, idioma, marcadores.
- **Una fila por paso:** estado, cuándo empezó y terminó, intentos, error si falló, y botones:
  - Transcripción: **Relanzar** · **Rediarizar solo**
  - Etiquetado: **Etiquetar** / **Cambiar nombres**
  - Resumen: **Relanzar**
  - Obsidian: **Reexportar** · enlace a la nota en el visor
  - Si hay un trabajo en cola o en curso: **Cancelar**
- **Registro (log)** de cada ejecución de cada paso, desplegable. El del paso en curso se actualiza en vivo (últimas líneas).
- Reproductores de audio de las dos pistas.

### 3.3 Colas (`/queues`)

- Por cola (GPU y Ligera): trabajo en curso (sesión, acción, tiempo transcurrido, últimas líneas del log) y lista de espera en orden.
- Acciones: **Cancelar** un trabajo (en curso: se detiene el proceso), **Subir / Bajar** prioridad, **Pausar / Reanudar** la cola (por ejemplo, si necesitas la GPU para otra cosa).
- Historial de los últimos 50 trabajos con su resultado.

### 3.4 Bandeja de etiquetado (`/label`) y etiquetado (`/label/<id>`)

- La bandeja lista las sesiones que esperan nombres, la más antigua primero, con cuántos hablantes faltan.
- La página de una sesión muestra, por cada `SPEAKER_xx`:
  - Tiempo hablado, número de intervenciones, frase de ejemplo.
  - Los 10 fragmentos más largos, con texto y reproductor cada uno (el servidor corta el audio al vuelo con ffmpeg).
  - La sugerencia de voiceid ya rellenada, con su confianza ("Calen · 0,82").
  - Campo de nombre con autocompletado de `people.toml`, o nombre nuevo.
- Botones: **Guardar y resumir** · **Guardar para luego** (guarda lo que hay y sigue en la bandeja) · **Resumir sin etiquetar**.
- Al guardar, igual que el etiquetador de hoy: `<id>.speakers.toml`, persona en `people.toml`, registro de huella de voz.

### 3.5 Visor del vault (`/vault/`)

Árbol, markdown con wikilinks (`[[Nota]]`, `[[Nota|alias]]`), imágenes embebidas, frontmatter como tabla, backlinks, búsqueda. Excalidraw y drawio como enlace de descarga. Solo lectura. Render con `markdown-it-py` (ya instalado como dependencia de `rich`; se declara explícitamente).

### 3.6 Desde el Mac (`jarvis-client`)

- `record`: graba (lo lanza el atajo de siempre, ver §4).
- `status`: resumen en texto de tus sesiones y sus pasos.
- `open [id]`: abre el panel (o el detalle de una sesión) en el navegador.
- Agente en segundo plano (LaunchAgent): sube pendientes, consulta el estado cada 5 min y notifica cada cambio importante: "Lista para etiquetar", "Hecha", "Falló la transcripción".

## 4. Cómo se inicia la grabación en el Mac

Igual que hoy en los dos equipos: el atajo lanza `scripts/jarvis-record-macos` en el Mac y `jarvis-record` (`SUPER+R`) en el PC, que abren una terminal. Cambia lo de dentro:

| Paso | Hoy (todo local) | Con servidor |
|---|---|---|
| Grabar | `jarvis-cli` (con modelo en vivo) | `jarvis-client record` (sin modelo) |
| Marcadores | `echo "texto" > /tmp/jarvis.fifo` o `SIGUSR1` | igual |
| Parar | Ctrl+C | igual |
| Título | pregunta opcional al cerrar | igual; va al manifest |
| Etiquetar, resumir, Obsidian | en la terminal, al momento | en el servidor, por el flujo; desde el panel cuando quieras |
| Final | ventana abierta con rutas | "Enviada (GPU: posición 2)" o "Sin conexión: se enviará sola" + enlace al panel |

El lanzador elige el modo solo: con `[client] server_url` en `config.toml` usa el servidor; sin él, el flujo local de siempre. `JARVIS_LOCAL=1` fuerza el local.

**En el PC también:** `SUPER+R` graba con `jarvis-client record` y envía a `http://127.0.0.1:<puerto>`. La grabación ya no usa la GPU, así que la cola GPU no tiene que esperar a que termines de grabar. El lanzador de Linux (`~/.local/bin/jarvis-record`, hoy fuera del repositorio) pasa a `scripts/jarvis-record-linux`.

## 5. Dónde se guarda el estado

**SQLite** (librería estándar de Python) en `~/Jarvis_Queue/jarvis.db`, en modo WAL. Sustituye a la cola de carpetas de la versión 1: con tres colas, prioridades, cancelación, historial y estados por paso, las carpetas se vuelven difíciles de mantener coherentes; una base de datos lo resuelve con transacciones.

```
sessions(id, origen, título, started_at, recibida_at, meta_json)
steps(session_id, paso, estado, intentos, actualizado_at, error)      -- una fila por sesión y paso
jobs(id, session_id, acción, cola, prioridad, estado, origen_peticion, -- automático | manual
     creado_at, empezado_at, terminado_at, log_path, pid)
queues(nombre, pausada)
```

- El worker toma trabajo con una transacción: el de mayor prioridad y, a igual prioridad, el más antiguo.
- Al arrancar: trabajos `en_curso` vuelven a `en_cola` (el PC se reinició o el proceso murió).
- Los archivos siguen donde están hoy (`~/Jarvis_Logs/sessions/<id>/`). La subida usa `~/Jarvis_Queue/incoming/<id>/` hasta que se verifica.
- Logs de cada trabajo: `~/Jarvis_Queue/logs/<job_id>.log`.

**Cómo se ejecuta cada acción:** el worker lanza el comando de Jarvis que ya existe en un subproceso (`jarvis-cli --summarize <id>`, `--reprocess-whisperx <id>`…), con la salida al log del trabajo. Ventajas: no se duplica lógica, la memoria de la GPU se libera al terminar, un fallo no tumba al servidor, y **cancelar** es terminar ese proceso.

## 5b. El contenedor

Objetivo: que el servidor no dependa de las versiones de Python, CUDA o librerías del sistema (Arch se actualiza a menudo).

| Aspecto | Decisión |
|---|---|
| Imagen | `docker/Dockerfile.server`: base `nvidia/cuda:12.6.3` (la misma que ya usa `Dockerfile.test-gpu`), Python fijado, ffmpeg, Jarvis con `.[server]` desde un lock (`requirements/server.lock`, generado con `uv pip compile`). |
| Arranque | `docker-compose.yml`: `restart: unless-stopped`, GPU reservada (`--gpus all`). **Comprobado:** un contenedor CUDA ve la RTX 4070 en este PC. |
| Red | `network_mode: host`. El servidor escucha en la IP de Tailscale y en `127.0.0.1`, en el puerto configurado. Con red de host, el servidor ve la IP real de quien se conecta, que hace falta para `whois`. |
| Puerto | Parámetro: `JARVIS_PORT` (variable de entorno, en `.env` junto al compose) → `[server] port` → `--port`. Por defecto 8765. |
| Identidad | Se monta el socket `/var/run/tailscale/tailscaled.sock` y se consulta la LocalAPI de Tailscale (`/localapi/v0/whois`) por HTTP sobre el socket. No hace falta el programa `tailscale` dentro de la imagen. |
| Usuario | El proceso corre con tu UID/GID (1000), para que los archivos que escribe sigan siendo tuyos. |
| Tamaño | ~7 GB, casi todo librerías CUDA para la GPU (medido en el `.venv` actual: `nvidia/*` 4,1 GB, `torch` 1,7 GB, `triton` 0,5 GB). **Los modelos (8,9 GB en `~/.cache`) no van en la imagen**: se montan. Las dependencias van en una capa propia: cambiar código de Jarvis solo reconstruye una capa de pocos MB. Cuando el contenedor funcione, el `.venv` de 7,3 GB del host se sustituye por uno ligero de cliente, así que el disco total queda igual. |
| Volúmenes | `~/Jarvis_Logs` (sesiones), `~/obsidian_vault` (exportación), `~/.config/jarvis` (config, `people.toml`, secretos en `env`), `~/Jarvis_Queue` (SQLite, subidas, logs), `~/.cache/huggingface` y `~/.cache/torch` (modelos: no se descargan otra vez ni van dentro de la imagen). |
| Arranque tras corte de luz | **Hallazgo:** el servicio `docker` está deshabilitado. Hay que `systemctl enable docker`; si no, tras un reinicio el contenedor no vuelve. |
| Actualizar | `docker compose build && docker compose up -d`. Los trabajos en curso vuelven a la cola al arrancar. |

**Por qué el cliente no va en contenedor:** necesita el audio del sistema (PipeWire en el PC; CoreAudio y BlackHole en el Mac). Docker en macOS corre dentro de una máquina virtual que no ve el audio del Mac. El cliente es ligero (sin torch), así que el problema de versiones es pequeño.

## 6. Archivos

### Nuevos — paquete `jarvis/remote/`

| Archivo | Responsabilidad | Aprox. |
|---|---|---|
| `protocol.py` | `manifest.json` (dataclass + validación), sha256 por bloques, nombres de archivo permitidos. Compartido cliente/servidor. | 80 |
| `store.py` | SQLite: esquema, sesiones, pasos, trabajos, colas; tomar el siguiente trabajo; recuperación al arrancar; importación del histórico. | 220 |
| `pipeline.py` | Pasos, acciones y su comando, cola de cada acción, encadenamiento automático, reglas de "desactualizado". | 150 |
| `worker.py` | Un worker por cola (GPU y Ligera): toma trabajo, lanza el subproceso, escribe log, actualiza estado, cancela. | 150 |
| `server.py` | `ThreadingHTTPServer`: enrutado, autenticación (token para la API, `tailscale whois` para la web), comprobación de `Origin` en los POST, arranque de workers. Entrada `jarvis-server`. | 250 |
| `web/panel.py` | Páginas del panel, detalle de sesión y colas; endpoints JSON para el refresco. | 300 |
| `web/labeler.py` | Bandeja y página de etiquetado; recorte de audio; guardado. | 220 |
| `web/viewer.py` | Visor del vault. | 250 |
| `web/static/style.css`, `web/static/app.js` | Estilo (móvil + oscuro) y refresco cada 5 s. | 200 |
| `client.py` | `jarvis-client`: `record`, `push`, `status`, `open`, `agent`; notificaciones. | 250 |

### Modificados

| Archivo | Cambio |
|---|---|
| `pyproject.toml` | Dependencias pesadas a `[project.optional-dependencies].server`. Base: numpy, httpx, pydantic, pyyaml, markdown-it-py. Scripts `jarvis-client` y `jarvis-server`. `web/static/*` como datos del paquete. **Instalación del PC:** `uv pip install -e '.[server]'`. |
| `jarvis/recovery.py` | `retranscribe_session(..., meta=None)`: usa título, idioma, hora y marcadores del manifest. |
| `jarvis/label_speakers.py` | Sacar a una función el guardado de un nombre (persona + huella de voz), para la terminal y la web. Sin cambiar la terminal. |
| `jarvis/config.py` + `configfile.py` | Secciones `[server]` y `[client]`. |
| `scripts/jarvis-record-macos` | Modo servidor (§4). |
| `~/.local/bin/jarvis-record` | Pasa al repo como `scripts/jarvis-record-linux`, con modo servidor; el enlace en `~/.local/bin` se mantiene. |
| `README.md` | Sección "Cliente-servidor". |

### Otros nuevos

`docker/Dockerfile.server`, `docker-compose.yml`, `.env.example` (`JARVIS_PORT`), `requirements/server.lock`, `scripts/jarvis-record-linux`, `scripts/com.jarvis.client.plist` (LaunchAgent del Mac), `tests/remote/…`.

**Total aproximado: ~2.000 líneas + tests.** No se toca `cli.py`.

## 7. Formato `manifest.json`

```json
{
  "version": 1,
  "session_id": "session_20261228_101500",
  "client_host": "mac",
  "started_at": "2026-12-28T10:15:00-05:00",
  "ended_at": "2026-12-28T11:02:13-05:00",
  "title": "Seguimiento OPS",
  "language": "es",
  "mode": "single",
  "bookmarks": [{"label": "decisión precio", "offset_s": 1284.5}],
  "devices": {"mic": "MacBook Air Microphone", "system": "BlackHole 2ch"},
  "capture_metrics": {"mic_rms_p50": 812, "others_rms_p50": 640},
  "files": [
    {"name": "session_20261228_101500.mic.flac",    "size": 41234567, "sha256": "…"},
    {"name": "session_20261228_101500.others.flac", "size": 40987654, "sha256": "…"}
  ]
}
```

Nombres permitidos: `<session_id>.(mic|others).flac`. Se mantiene el formato de id actual. Id ya existente con otro `client_host` → 409.

## 8. API y rutas (puerto configurable, solo en la IP de Tailscale y 127.0.0.1)

**API del cliente** (token `Authorization: Bearer`, comparado con `hmac.compare_digest`):

| Ruta | Respuesta |
|---|---|
| `PUT /api/sessions/<id>/files/<nombre>` | 201. `.part` y rename al terminar. 400 nombre no permitido; 413 > 2 GB. |
| `POST /api/sessions/<id>/commit` | 202 (registrada, transcripción en cola) · 409 falta archivo o sha256 distinto · 507 poco disco. Repetido → 202 sin duplicar. |
| `GET /api/sessions/<id>` | Estado de cada paso + URL del panel. |
| `GET /api/sessions?changed_since=<t>` | Cambios para las notificaciones del agente. |

**Web** (`tailscale whois` contra `allowed_logins`; los POST además comprueban `Origin`):

| Ruta | Qué es |
|---|---|
| `GET /` | Panel |
| `GET /session/<id>` | Detalle |
| `POST /session/<id>/action` (`acción=retranscribir\|rediarizar\|resumir\|exportar\|restaurar_audio\|titulo`) | Encola la acción (o la ejecuta, si es inmediata). |
| `GET /queues` · `POST /queues/<cola>/pause\|resume` | Colas |
| `POST /jobs/<id>/cancel\|up\|down` | Gestión de trabajos |
| `GET /jobs/<id>/log` | Log (texto; se pide por trozos para el refresco) |
| `GET /label` · `GET /label/<id>` · `GET /label/<id>/clip/<speaker>/<n>` · `POST /label/<id>` | Etiquetado |
| `GET /vault/…` | Visor |
| `GET /api/ui/state` | JSON para el refresco cada 5 s |

## 9. Configuración (`~/.config/jarvis/config.toml`)

```toml
[server]                       # en el PC
bind = ["tailscale", "127.0.0.1"]   # "tailscale" = IP de la interfaz tailscale0
port = 8765                    # lo sobrescribe JARVIS_PORT o --port
token = "…"                    # generado por jarvis-server --init
queue_dir = "~/Jarvis_Queue"
allowed_logins = ["<tu usuario de Tailscale>"]
min_free_gb = 5
auto_retries = 1               # reintentos automáticos por trabajo antes de "fallido"

[client]                       # en el Mac
server_url = "http://pc:8765"   # en el PC: http://127.0.0.1:8765
token = "…"
outbox_dir = "~/Jarvis_Outbox"
keep_days = 7                  # FLAC locales tras "hecha"
poll_minutes = 5
```

## 10. Errores y casos límite

| Situación | Comportamiento |
|---|---|
| Sin red o PC apagado | La sesión espera en el `outbox/` del Mac; el agente reintenta cada 5 min. |
| Subida cortada | `.part` en `incoming/`; el reintento lo sobrescribe. `.part` de más de 24 h se borran. |
| sha256 distinto | 409 con el archivo culpable; el cliente lo vuelve a subir. |
| PC reiniciado con trabajos en curso | Vuelven a `en_cola` al arrancar. |
| Un trabajo falla | Log guardado; `auto_retries` reintentos; después `fallido` + aviso. Botón "Relanzar". |
| Cancelar un trabajo en curso | SIGTERM al proceso (SIGKILL a los 10 s); paso `cancelado`; los archivos de la sesión no se tocan. |
| Fallo del LLM | Paso Resumen `fallido`; la transcripción y las etiquetas se conservan. |
| Nadie etiqueta | Se queda en la bandeja sin límite; el panel y `jarvis-client status` lo muestran. |
| Doble clic en "Guardar" o en una acción | Si ya hay un trabajo igual en cola o en curso para esa sesión, no se duplica. |
| Relanzar transcripción con etiquetas hechas | El panel avisa de que etiquetado y resumen quedarán desactualizados y pide confirmar. |
| Audio archivado | "Relanzar transcripción" encola antes "Restaurar audio". |
| Disco casi lleno | 507 en el `commit`; la sesión sigue a salvo en el Mac. |
| `../` o enlace simbólico fuera del vault o de la sesión | 404. |
| HTML dentro de una nota o un título | Se escapa siempre. |

## 11. Tests

- **Store:** orden por prioridad y antigüedad; recuperación al arrancar; importación del histórico deduce bien los estados; un trabajo igual no se duplica.
- **Pipeline:** cada paso encadena el siguiente; relanzar transcripción desactualiza etiquetado, resumen y exportación; relanzar resumen solo desactualiza exportación.
- **Workers:** con un comando falso, la cola GPU nunca ejecuta dos trabajos a la vez; GPU y Ligera sí en paralelo; cancelar detiene el proceso; pausar detiene la toma de trabajos; prioridad respetada.
- **Contenedor:** `docker compose up` con `JARVIS_PORT=9100` escucha en 9100; dentro del contenedor `torch.cuda.is_available()`; los archivos escritos son del UID 1000.
- **Etiquetado automático:** con todos los hablantes reconocidos por voiceid, la sesión pasa de transcripción a resumen sin entrar en la bandeja.
- **API:** subida + commit → 202 y transcripción en cola; sha256 erróneo → 409; commit repetido → 202 sin duplicar; token erróneo → 401; nombre no permitido → 400.
- **Web:** usuario no permitido → 403; POST con `Origin` ajeno → 403; una acción encola el trabajo correcto; HTML de un título se escapa.
- **Etiquetado:** guardar → `speakers.toml`, persona en `people.toml`, resumen encolado; "guardar para luego" la deja en la bandeja; el etiquetador de terminal sigue pasando sus tests.
- **Visor:** wikilinks y backlinks correctos; `../` → 404.
- **Cliente:** manifest correcto; servidor caído → sigue en `outbox/`; purga tras `keep_days`.
- **Instalación ligera:** `import jarvis.remote.client` sin `torch` en `sys.modules`.

## 12. Orden de trabajo

| # | Tarea | Terminado cuando… | Semana |
|---|---|---|---|
| 1 | Separar dependencias (`[server]`) + lock | Test de instalación ligera en verde; el PC sigue funcionando. | 1 |
| 2 | Contenedor: `Dockerfile.server`, compose, volúmenes, `JARVIS_PORT`, `systemctl enable docker` | `docker compose up` → `jarvis-cli --summarize <id>` funciona **dentro** del contenedor con GPU y archivos del UID 1000. | 1 |
| 3 | `protocol.py`, `store.py`, `pipeline.py` | Tests de store y pipeline en verde. | 1 |
| 4 | `worker.py` (dos colas, prioridad, cancelar, pausar) | Tests de workers en verde. | 1 |
| 5 | `server.py`: API del cliente + `retranscribe_session(meta=…)` + importación del histórico | Una sesión en FLAC subida con `curl` acaba transcrita con su título y marcadores; el histórico aparece con sus estados. | 1 |
| 6 | Panel + detalle de sesión + colas (con prioridad y pausa) | Desde el navegador del Mac: log en vivo, relanzar un resumen, cancelar, subir prioridad, pausar la GPU. | 2 |
| 7 | Bandeja y página de etiquetado + salto automático | Reunión real → la etiqueto desde el navegador → el resumen asigna tareas a nombres reales; con voces conocidas no pasa por la bandeja. | 2 |
| 8 | `client.py record/push/status/open` + lanzadores macOS y Linux | Reunión real en el Mac y en el PC (`SUPER+R`), de punta a punta. | 2 |
| 9 | Prueba desde otra red | Lo mismo con el Mac en el hotspot del móvil. | 2 |
| 10 | Agente del Mac + notificaciones + purga | Aviso "Lista para etiquetar" y "Hecha" sin tocar nada. | 3 |
| 11 | Visor del vault | Desde el iPhone: `Index.md` → reunión → tema por wikilinks; `phone` recibe 403. | 3 |
| 12 | Corte de luz: BIOS + TPM2 | Desenchufar → vuelve solo → el panel responde desde el Mac. | 3 |
| 13 | Rsync del Mac + README | Rsync confirmado del PC al Mac; cliente instalado desde cero con el README. | 3 |
| — | Margen | 24–25 dic: solo arreglos. | — |

**Imprescindible para el viaje: tareas 1–9** (incluye prioridad y pausa de colas). Si vamos tarde, se recorta en este orden: visor del vault (queda el rsync) → agente del Mac (quedan `jarvis-client status` y el panel).

## 13. Decisiones de la versión 3

| Pregunta | Decisión |
|---|---|
| Grabaciones del PC en el mismo flujo | Sí: `SUPER+R` usa `jarvis-client` contra `127.0.0.1`. |
| Confirmar voces | Si voiceid reconoce a todos, se salta el etiquetado. |
| Prioridad y pausa de colas | Antes del viaje. |
| Puerto | Parámetro (`JARVIS_PORT` / `[server] port` / `--port`). |
| Versiones | El servidor corre en un contenedor Docker con GPU. |

## 14. Decisiones finales

| Pregunta | Decisión |
|---|---|
| Umbral para saltar el etiquetado | El mismo que ya usa voiceid para asignar automáticamente. |
| LLM local | No. Solo la API externa actual, con los secretos de `~/.config/jarvis/env`. |
| Tamaño de imagen | Modelos montados como volúmenes (ya existen en `~/.cache`). La imagen solo lleva CUDA + torch + Jarvis. |

Sin puntos abiertos.
