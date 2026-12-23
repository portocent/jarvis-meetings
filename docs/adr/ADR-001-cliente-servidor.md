> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# ADR-001: Jarvis cliente-servidor (grabar en el portátil, procesar en el PC)

**Estado:** Propuesto (iteración 7) — sin preguntas bloqueantes
**Fecha:** 2026-12-03
**Decide:** el usuario
**Fecha límite:** 2026-12-26 (viaje). Congelar el 2026-12-23.

> **Estado actual del diseño:** ver [PLAN-cliente-servidor.md](PLAN-cliente-servidor.md) y [review/RESOLUCION.md](review/RESOLUCION.md). Este ADR registra la evolución de las decisiones (v1–v3).

## Contexto

- Hoy Jarvis graba y procesa en la misma máquina. WhisperX, pyannote y voiceid necesitan la GPU del PC.
- El usuario viaja con el **MacBook Air** (de reserva, `laptop` con Linux). Debe poder grabar reuniones allí y que el PC de casa las procese.
- El PC debe funcionar como cola: si la GPU está ocupada, ninguna grabación se pierde. Se procesan en orden, una tras otra.
- **Todo dentro de la app.** Sin sincronizadores, sin rsync, sin claves SSH ni configuración aparte. Tailscale es solo la red. El cliente envía grabaciones y metadatos; el servidor (este PC) los procesa con una cola y devuelve los resultados.
- El PC queda encendido 24/7. Tiene que volver solo si se va la luz.
- El usuario quiere **leer** el vault desde el Mac durante el viaje (no editar) y que sus agentes (Claude Code) trabajen con las notas.
- La grabación en el Mac ya está probada y funciona (BlackHole + `--setup-macos-audio`).

Red Tailscale actual (`tailscale status`):

| Equipo | IP | Papel |
|---|---|---|
| `pc` (Linux, GPU) | <tailscale-ip> | Servidor. `sshd` activo, `tailscaled` habilitado, linger activo. |
| `mac` (macOS) | <tailscale-ip> | Cliente de viaje |
| `laptop` (Linux) | <tailscale-ip> | Cliente de reserva |

Lo que ya existe y simplifica el trabajo:

| Pieza | Dónde | Por qué importa |
|---|---|---|
| Grabación con ffmpeg (mic + audio del sistema → 2 WAV) | `jarvis/capture.py` | Funciona en Linux y macOS. No necesita GPU. |
| Enrutado de audio en macOS | `jarvis/macos_audio.py`, `--setup-macos-audio` | Crea el Multi-Output Device con BlackHole y lo activa/restaura en cada grabación. |
| Modo `--mode single` | `jarvis/cli.py:124` | Solo graba y transcribe al cerrar. Ya separa grabar de procesar. |
| `--recover-transcribe SESSION_ID` | `jarvis/cli.py:297` | Reconstruye una sesión completa desde los WAV maestros, **sin preguntar nada**. Es justo el trabajo del servidor. |
| Estado de grabación | `jarvis/recording_state.py` | Permite al servidor saber si hay una grabación local en curso en el PC. |
| `httpx` | ya es dependencia | El cliente puede subir archivos sin añadir librerías. |

Datos reales: una reunión de 47 min = 2 WAV de ~90 MB cada uno (16 kHz mono). En FLAC (sin pérdida) bajan a la mitad, más o menos. El vault ocupa 133 MB.

## Decisión propuesta

1. **Cliente (Mac):** solo graba. Comprime a FLAC, escribe un `manifest.json` con **toda la información de la sesión** (ver abajo) y la deja en `outbox/`. Un hilo de subida envía lo pendiente y reintenta si no hay red. No necesita torch ni GPU.
2. **Servidor de recepción (PC):** HTTP propio escuchando **solo en la IP de Tailscale**. Recibe los archivos, comprueba el sha256 y solo entonces mete la sesión en la cola.
3. **Worker (PC):** **un único proceso** que toma la sesión más antigua de la cola, la procesa y pasa a la siguiente. Corre en el mismo servicio systemd que el servidor (un hilo cada uno).
4. **Vault en el Mac:** la app mantiene una copia local al día por la misma API HTTP; Obsidian del Mac la abre como visor.
5. **Arranque solo tras un corte de luz:** BIOS + desbloqueo del disco con TPM2.
6. **Lenguaje:** Python (ver "Lenguaje").

### Protocolo de subida

```
PUT  /sessions/<id>/files/<nombre>   cuerpo = archivo     → 201
POST /sessions/<id>/commit           cuerpo = manifest     → 202 encolada | 409 falta/sha256 erróneo
GET  /sessions/<id>                  → {estado: recibida|en_cola|procesando|hecha|fallida, posicion, error}
GET  /queue                          → lista de la cola
GET  /vault/index                    → [{ruta, tamaño, sha256}] de los .md y adjuntos
GET  /vault/files/<ruta>             → un archivo del vault (solo lectura)
```

- **Qué envía el cliente** (`manifest.json`): id de sesión, equipo de origen, hora de inicio y fin, título, idioma, modo, marcadores (bookmarks) con su segundo, nombres de los dispositivos de audio, métricas de captura, y el nombre + sha256 + tamaño de cada FLAC. El worker escribe estos datos en la sesión antes de procesarla, para que el resultado sea igual que una grabación local.
- El cliente sube los archivos y después hace `commit`. El servidor verifica cada sha256 contra el manifest y mueve la sesión a `inbox/` con un `rename` atómico. Solo con 202 el cliente marca la sesión como enviada.
- Si la subida se corta, el cliente repite: `PUT` sobrescribe y `commit` repetido devuelve 202 sin duplicar.
- Seguridad: escucha solo en la interfaz de Tailscale (cifrado y equipos autenticados) + token compartido en `Authorization`.
- `http.server` (librería estándar) en el PC y `httpx` en el cliente: **ninguna dependencia nueva**.

> **Actualizado en el plan v2:** el estado pasa a SQLite (librería estándar) con tres colas (GPU, Ligera, Bandeja de etiquetado), estados por paso y un panel web para ver y relanzar cada paso. Ver [PLAN-cliente-servidor.md](PLAN-cliente-servidor.md) §2, §3 y §5. La descripción de abajo es la versión 1.

### La cola es el sistema de archivos

```
~/Jarvis_Queue/
  incoming/<id>/  subida en curso (todavía no confirmada)
  inbox/<id>/     confirmada y verificada, esperando GPU
  processing/<id> la sesión en curso (como máximo una)
  done/<id>.json  marcador por sesión terminada (los datos van a ~/Jarvis_Logs/sessions)
  failed/<id>/    sesión + error.log + número de intentos
```

- `rename` atómico entre carpetas. Al arrancar, el worker devuelve lo de `processing/` a `inbox/`. No se pierde nada.
- Orden FIFO por la fecha de grabación del manifest.
- Pasos por trabajo:
  1. Descomprimir FLAC → WAV en `~/Jarvis_Logs/sessions/<id>/`.
  2. `jarvis --recover-transcribe <id>` en un subproceso (libera la GPU al terminar; un fallo no tumba al worker).
  3. Resumen + exportación a Obsidian (los mismos pasos que hoy al cerrar una sesión).
- Si hay una grabación local en curso en el PC (`recording_state`), el worker espera.

### Ver el vault desde el Mac

**Solución definitiva: copia local que la app mantiene al día + Obsidian como visor.**

Obsidian solo abre carpetas locales; no puede abrir un vault remoto. Lo que ofrece para verlo en otro equipo implica añadir algo: Obsidian Sync (servicio de pago), Publish (web pública) o plugins de la comunidad (Remotely Save con S3/WebDAV, Self-hosted LiveSync con CouchDB). Por eso la app trae los archivos y Obsidian solo los muestra.

- **Sincronización continua (servidor → Mac):** el cliente pide `GET /vault/index` cada pocos minutos mientras el PC esté accesible, y además al terminar cada sesión. Descarga solo lo nuevo o cambiado (por sha256) y borra lo que ya no existe en el PC. Así, lo que escriben los agentes en el PC aparece en el Mac sin hacer nada.
- **Obsidian del Mac abre `~/JarvisVault`.** Se ve igual que en el PC: wikilinks, grafo, Excalidraw. Se sincroniza también `.obsidian/` (plugins y ajustes), excepto `workspace*.json`, que es el estado de las ventanas de cada equipo.
- **Funciona sin conexión** con la última copia.
- **Sin perder ediciones por error:** el cliente guarda el sha256 de lo último que descargó. Si un archivo local cambió desde entonces, no lo sobrescribe: lo mueve a `~/JarvisVault/_cambios_locales/` y avisa. Las ediciones de verdad se hacen en el PC (tú o los agentes).
- **Seguridad del servidor:** solo sirve archivos dentro de `~/obsidian_vault` (rechaza `..` y enlaces que salgan de él), solo con token y no hay endpoint de escritura.

Alternativas descartadas:

| Alternativa | Por qué no |
|---|---|
| Visor propio en el cliente | Habría que reimplementar wikilinks, embeds, Excalidraw y el grafo. Obsidian ya lo hace mejor. |
| Plugins de sincronización de Obsidian | Añaden un servicio (S3, WebDAV, CouchDB) que hay que mantener. |
| Obsidian Sync / Publish | Servicio externo; Publish además es público. |

Pendiente: el Mac **parece** tener ya un rsync programado (130 conexiones SSH en 30 días, cada 15–60 min). Si copia solo del PC al Mac, se mantiene y la sincronización propia de la app pasa a "después del viaje". Si copia hacia el PC, hay que dejarla en un solo sentido antes del viaje.

### Visor web (cualquier equipo de la red Tailscale)

Para cuando no hay copia local: el iPhone, el iPad, un equipo prestado con Tailscale, o el Mac sin el rsync.

- **Lo sirve el mismo servidor** (`jarvis serve`), en `http://pc:<puerto>/vault/`. Solo lectura.
- **Qué muestra:**
  - Árbol de carpetas y página de inicio (`Index.md`).
  - Markdown renderizado con `markdown-it-py` (ya instalado como dependencia de `rich`; se declara explícitamente).
  - Wikilinks `[[Nota]]` y `[[Nota|alias]]` resueltos por nombre de archivo, como Obsidian. Imágenes embebidas `![[imagen.png]]`.
  - Frontmatter como tabla; listas de tareas como casillas (solo lectura).
  - Enlaces entrantes (backlinks) al pie de cada nota.
  - Búsqueda por texto en todo el vault.
  - Excalidraw y drawio: enlace de descarga, no se dibujan.
- **Diseño:** una plantilla HTML con CSS propio, legible en el móvil y con modo oscuro. Sin JavaScript de terceros ni CDN: funciona aunque el PC no tenga salida a internet.
- **Acceso sin contraseña, pero solo para ti:** el servidor pregunta a Tailscale quién se conecta (`tailscale whois <ip>`) y solo deja pasar a los usuarios de `allowed_logins` en `config.toml`. Es necesario porque en la red hay un equipo de otro usuario (`phone`). Los endpoints de la API siguen pidiendo además el token.
- **Seguridad:** solo archivos dentro de `~/obsidian_vault` (rechaza `..` y enlaces que salgan de él); el HTML de las notas se escapa (sin HTML crudo).

Alternativa descartada: servir los `.md` y renderizar en el navegador con una librería JavaScript. Necesita JS externo y no resuelve wikilinks ni backlinks sin reimplementarlos igual.

### Agentes trabajando con las notas

- Los agentes se lanzan **en el PC** (en remoto): trabajan sobre el vault original, con los skills y las sesiones.
- Un solo sitio escribe en el vault (el PC), así que no hay conflictos. Lo que crean llega al Mac en la siguiente sincronización.
- Un agente en el Mac también puede leer `~/JarvisVault` para consultas rápidas.

### Que el PC vuelva solo tras un corte de luz

Hallazgo: el disco del PC está cifrado con LUKS (`nvme1n1p2 → root`). **Tras un corte de luz, el PC se queda parado pidiendo la contraseña del disco**, antes de que arranquen Tailscale y Jarvis. Esto hay que resolverlo antes del viaje.

1. **BIOS/UEFI:** "Restore on AC Power Loss" = **Power On**. El PC se enciende solo cuando vuelve la luz. No hace falta ningún aparato.
2. **Desbloqueo con TPM2:** `systemd-cryptenroll --tpm2-device=auto --tpm2-pcrs=7` en la partición LUKS. El PC tiene TPM (`/sys/class/tpm/tpm0`). El disco sigue cifrado si alguien lo saca del equipo, pero arranca sin contraseña en esta placa. La contraseña actual se mantiene como respaldo.
   - Requiere el hook `sd-encrypt` en mkinitcpio (comprobar en Omarchy) y regenerar el initramfs.
   - Riesgo: una actualización de firmware o de Secure Boot cambia el PCR 7 y vuelve a pedir la contraseña. No actualizar BIOS antes del viaje.
3. **Ya está:** `tailscaled` habilitado y linger activo, así que el servicio de usuario `jarvis-server` arranca sin iniciar sesión.
4. **Opcional:** un SAI pequeño evita reinicios por microcortes. Un enchufe inteligente no hace falta si el paso 1 funciona.
5. **Prueba obligatoria:** desenchufar el PC, volver a enchufar y comprobar desde el Mac que `GET /queue` responde.

Si aun así el PC no vuelve, las grabaciones esperan en el `outbox/` del Mac. No se pierde nada, solo se retrasa.

## Lenguaje

**Seguir en Python.**

- La grabación (`capture.py`, `macos_audio.py`, el helper Swift) ya funciona y está probada. Otro lenguaje obliga a reescribirla.
- El servidor tiene que llamar a WhisperX, pyannote y voiceid, que son Python.
- El código nuevo es pequeño: servidor (~150 líneas), worker (~100), cliente de subida (~100).
- Go o Rust tendrían sentido solo para un cliente de **un solo ejecutable** en Windows o para no instalar Python en el Mac. Ninguna de las dos cosas es necesaria antes del 26 de diciembre.

## Opciones consideradas (transporte)

### Opción A: HTTP propio sobre Tailscale — **recomendada**

| Dimensión | Valoración |
|---|---|
| Complejidad | Media-baja: 4 endpoints con la librería estándar |
| Dependencias nuevas | Ninguna |
| Confirmación | Directa: el 202 significa "verificado y en cola" |
| Estado de la cola | `GET /sessions/<id>` y `GET /queue` desde el Mac |

### Opción B: scp/ssh sobre Tailscale

**Contras:** gestionar claves; errores como códigos de salida y texto; el cliente tendría una shell completa en el PC.

### Opción C: Taildrop

Descartada: sin confirmación de procesamiento ni estado de la cola.

## Consecuencias

- **Más fácil:** grabar en cualquier máquina; encolar reuniones sin vigilar la GPU; reprocesar (volver a meter la sesión en `inbox/`); ver estado y notas desde el Mac.
- **Más difícil:**
  - Sin transcripción en vivo en el Mac.
  - Los hablantes desconocidos quedan como `SPEAKER_xx` hasta etiquetarlos en el PC (`--label-speakers`) al volver.
  - El espejo del vault en el Mac es de solo lectura.
- **Empaquetado:** hay que mover torch, whisperx, etc. a un extra `[server]` y comprobar que la grabación no importa torch.
- **Revisar después:** reanudación parcial de subidas; Opus en lugar de FLAC; vault bidireccional con git (si un día hay que editar en el Mac); captura en Windows; aviso al móvil.

## Calendario (3 → 26 de diciembre)

**Semana 1 (4–10 dic) — PC**
1. [ ] Mover dependencias pesadas a `[project.optional-dependencies].server`.
2. [ ] `jarvis serve`: recepción HTTP (4 endpoints, token, solo IP Tailscale) + worker + recuperación al arrancar.
3. [ ] Unidad systemd de usuario `jarvis-server.service`.
4. [ ] Tests: sha256 erróneo → 409 sin encolar; commit repetido → 202 sin duplicar; reinicio a mitad de trabajo; FIFO; token incorrecto → 401.

**Semana 2 (11–17 dic) — Mac**
1. [ ] Instalación ligera en el Mac (venv sin torch). La grabación ya funciona; solo cambia la instalación.
2. [ ] `jarvis --client`: graba (`--mode single`, sin modelo) → FLAC → `manifest.json` → `outbox/`.
3. [ ] Subida con reintentos (al terminar y con `jarvis push`); `jarvis status`.
4. [ ] Prueba de punta a punta **desde otra red** (hotspot del móvil) con una reunión real.

**Semana 3 (18–23 dic) — Robustez**
1. [ ] Visor web: árbol, render con wikilinks/embeds/backlinks, búsqueda, CSS móvil + oscuro, acceso por `tailscale whois`. Tests: `..` y enlaces fuera del vault → 404; usuario no permitido → 403; wikilink resuelto al archivo correcto.
2. [ ] Revisar el rsync del Mac (dirección). Si copia del PC al Mac, se queda; la sincronización propia de la app (`/vault/index` + protección de cambios locales) pasa a después del viaje.
3. [ ] BIOS "Power On" + TPM2 + prueba de desenchufar.
4. [ ] Aviso en el Mac cuando una sesión pasa a `hecha` (`osascript -e 'display notification …'`). El cliente ya consulta el estado; sin servicios externos.
5. [ ] El cliente borra sus FLAC cuando el estado es `hecha` (guardar N días, configurable).
6. [ ] `jarvis queue` / `jarvis queue retry <id>` en el PC.

**24–25 dic — Margen.** Nada nuevo. Solo arreglos.

## Decisiones cerradas en las iteraciones

| Tema | Decisión |
|---|---|
| Alcance | Todo dentro de la app; Tailscale solo como red |
| Transporte | HTTP propio sobre Tailscale |
| Cliente | MacBook Air (Linux de reserva); grabación actual ya probada |
| Lenguaje | Python |
| Vault en el Mac | Copia local (rsync existente o sincronización de la app) + Obsidian como visor |
| Vault en cualquier otro sitio | Visor web de solo lectura en el servidor, acceso por identidad de Tailscale |
| Agentes | Se lanzan en el PC; en el Mac pueden leer la copia local |
| Avisos | Notificación local en el Mac; nada externo |
| Corte de luz | BIOS "Power On" + desbloqueo LUKS con TPM2 |

## Preguntas abiertas

1. Dirección del rsync que ya corre en el Mac (salida de `crontab -l` / LaunchAgents).

Ninguna bloqueante. Pendiente comprobar al empezar: que mkinitcpio use `sd-encrypt` (necesario para TPM2).
