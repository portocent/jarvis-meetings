# Jarvis cliente-servidor: instalación y uso

El PC con GPU (`pc`) procesa. Cualquier otro equipo de tu red Tailscale (el MacBook, el portátil Linux o el propio PC) solo graba y envía.

- **Diseño y decisiones:** [adr/ADR-001-cliente-servidor.md](adr/ADR-001-cliente-servidor.md), [adr/PLAN-cliente-servidor.md](adr/PLAN-cliente-servidor.md) y [adr/review/RESOLUCION.md](adr/review/RESOLUCION.md) (esta última manda).
- **Diagrama:** [adr/arquitectura-cliente-servidor.html](adr/arquitectura-cliente-servidor.html).

## Cómo funciona

1. **Grabar.** El atajo de siempre lanza `jarvis-cli --record-only`. Graba igual que hoy (micrófono, audio del sistema, marcadores y título), pero no carga ningún modelo.
2. **Enviar.** Al parar, el cliente convierte el audio a FLAC (sin pérdida, ocupa un 35–50 %), escribe un `manifest.json` con la suma sha256 de cada archivo y lo sube al servidor. Si no hay red, la grabación espera en `~/Jarvis_Outbox` y el agente la reenvía sola.
3. **Encolar.** El servidor comprueba cada sha256 y solo entonces acepta la sesión y la mete en la cola. Hay **un único worker**: un trabajo cada vez, primero los de mayor prioridad y, a igual prioridad, los más antiguos.
4. **Pasos:**

| Paso | Qué hace | Encadena |
|---|---|---|
| Transcripción | Convierte FLAC → WAV, pasa WhisperX, pyannote y voiceid (lo mismo que `--reprocess-whisperx`) | Si voiceid reconoció a todos → resumen. Si no → bandeja de etiquetado |
| Etiquetado | Tú, en la web (`/label`) | "Guardar y resumir" → resumen (pasa delante en la cola) |
| Resumen | `re-finalize` con nombres + resumen con el LLM | → Obsidian |
| Obsidian | Exporta la nota al vault | — |

Cada paso se ve en el panel y se puede relanzar. Si relanzas la transcripción, los nombres anteriores se guardan en `*.speakers.toml.bak-<fecha>` y voiceid vuelve a rellenar las voces conocidas.

## 1. Servidor (el PC con GPU)

Solo hay que hacerlo una vez.

```bash
# Créala antes de arrancar; si no, Docker la crea como root.
mkdir -p ~/Jarvis_Queue

cd ~/python/assistant          # o el worktree assistant-cs mientras lo pruebas
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(32))"   # → copia el valor
$EDITOR .env                   # JARVIS_TOKEN=<valor>, JARVIS_PORT (en pc: 8766, ver abajo)

docker compose build           # la primera vez descarga ~7 GB (CUDA + torch)
docker compose up -d
docker compose logs -f         # debe mostrar "listening on http://<tailscale-ip>:8766/"
```

Después abre **http://pc:8766/** desde cualquier navegador de tu red Tailscale.

**Puerto en `pc`: 8766.** El 8765 (el valor por defecto) lo ocupa otro servicio del PC (`clipboard-server.py`). En `.env` está `JARVIS_PORT=8766`, y los clientes usan `server_url = "http://pc:8766"`.

**Arranque automático tras un corte de luz.** El contenedor tiene `restart: unless-stopped`, pero solo vuelve si arranca el demonio de Docker, y en este PC solo está habilitado `docker.socket`, que no lo arranca hasta que alguien usa el socket. Hacen falta tres cosas: `docker.service` habilitado, la BIOS en "Power On" al volver la corriente y el desbloqueo del disco con TPM2. Los pasos están en **[PC-ARRANQUE-DESATENDIDO.md](PC-ARRANQUE-DESATENDIDO.md)**.

- **Quién puede entrar en la web:** desde el propio PC (`127.0.0.1`), siempre. Desde Tailscale, solo el dueño del nodo, comprobado con `whois`. Para permitir a otro usuario, añádelo a `allowed_logins` en `[server]` de `config.toml`.
- **GPU ocupada:** si otro programa (un juego, un LLM local) deja menos de 6 GB libres en la GPU, las transcripciones esperan en la cola y empiezan solas cuando se libera. El resto de pasos (resúmenes, etiquetas, Obsidian) sigue. El panel lo muestra arriba («GPU ocupada · 3,2 GB libres de 6 GB»). El umbral es `gpu_min_free_gb` en `[server]` de `config.toml` (0 = no esperar nunca).
- **Puerto:** `JARVIS_PORT` en `.env`, o `--port`.
- **Actualizar el código:** `docker compose build && docker compose up -d`. Solo se reconstruye la capa de código (unos MB). Si había trabajos en curso, vuelven a la cola al arrancar.
- **Volúmenes:** se montan **en la misma ruta** que en el host (`~/Jarvis_Logs`, `~/.config/jarvis`, `~/obsidian_vault`, cachés de modelos, `/mnt/media/Jarvis_Audio`), con `HOME` apuntando a tu home. Así las rutas de `config.toml` valen igual dentro y fuera del contenedor.
- **Secretos:** `HF_TOKEN` y `GEMINI_API_KEY` se leen de `~/.config/environment.d/jarvis.conf`, el mismo archivo que ya usa tu escritorio.

## 2. Cliente en el propio PC (`SUPER+R`)

Añade esto a `~/.config/jarvis/config.toml`:

```toml
[client]
server_url = "http://127.0.0.1:8766"
token = "<el mismo JARVIS_TOKEN>"
```

Después apunta el atajo al lanzador del repositorio, que ya tiene el modo cliente:

```bash
ln -sf ~/python/assistant/scripts/jarvis-record-linux ~/.local/bin/jarvis-record
```

- `SUPER+R` sigue igual. Al parar, en vez de abrir el etiquetador en la terminal, envía la grabación y te dice dónde seguirla.
- `JARVIS_LOCAL=1 jarvis-record` fuerza el flujo local de siempre. **Ojo:** ese modo usa la GPU fuera de la cola.
- Opcional en el PC: `scripts/install-client-agent.sh` instala el agente, que avisa con `notify-send` cuando una reunión está lista para etiquetar o terminada.

### Otro equipo Linux (portátil)

El mismo lanzador sirve en cualquier Linux con PipeWire. Si el Jabra está conectado lo usa; si no, usa `[audio] mic_device_name` / `monitor_device_name` de `config.toml` o, sin ellos, el micrófono y la salida por defecto. El lanzador abre Ghostty con `uwsm-app` (Omarchy); en otro escritorio, cambia la última línea de `scripts/jarvis-record-linux`.

```bash
cd ~/python && git clone -b feat/client-server https://github.com/<owner>/jarvis assistant-cs
cd assistant-cs
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -r requirements/client.in
# entorno ligero: numpy + httpx + rich, sin torch. Hace falta ffmpeg y pactl en el sistema.
ln -sf ~/python/assistant-cs/scripts/jarvis-record-linux ~/.local/bin/jarvis-record
scripts/install-client-agent.sh       # journalctl --user -u jarvis-client-agent -f
```

En `~/.config/jarvis/config.toml`:

```toml
[client]
server_url = "http://pc:8766"
token = "<el mismo JARVIS_TOKEN>"
```

En Omarchy, el atajo va en `~/.config/hypr/bindings.conf`: `bindd = SUPER, R, Jarvis record, exec, $HOME/.local/bin/jarvis-record` (con la ruta completa de tu home).

## 3. Cliente en el MacBook

Así está montado el Mac (2026-12-04). El Jarvis local de antes (`~/projects/jarvis`) no se tocó; el Mac ya no procesa nada.

```bash
cd ~/python && git clone -b feat/client-server https://github.com/<owner>/jarvis assistant-cs
cd assistant-cs
uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -r requirements/client.in
# entorno ligero propio: numpy + httpx + rich, sin torch; no comparte nada con el Jarvis local
ln -s ~/python/assistant-cs/scripts/jarvis-record-macos ~/.local/bin/jarvis-record
```

Añade esto a `~/.config/jarvis/config.toml` en el Mac (el Jarvis local solo avisa `unknown section '[client]' ignored`):

```toml
[client]
server_url = "http://pc:8766"
token = "<el mismo JARVIS_TOKEN>"
# outbox_dir = "~/Jarvis_Outbox"   # dónde esperan las grabaciones no enviadas
# keep_days = 7                    # días que se guardan los FLAC tras procesarse
```

Instala el agente (LaunchAgent: envía lo pendiente, sigue el estado, avisa, borra copias viejas y las de sesiones borradas en el panel):

```bash
scripts/install-client-agent.sh       # log en ~/Library/Logs/jarvis-client.log
```

**Atajo Option+R.** Lo gestiona OmniWM: en `~/.config/omniwm/settings.luau` hay un atajo `openApp.com.example.jarvis` que abre `~/Applications/Jarvis Grabar.app`, una mini app que ejecuta `~/.local/bin/jarvis-record`. Se abre Terminal y se para con Ctrl+C. Cmd+R no se usa porque es "recargar" en los navegadores y "Responder" en Outlook. Si el atajo no responde, revisa en OmniWM → Hotkeys que "Open Jarvis Grabar" tenga Option+R.

**Al grabar, el lanzador:**
- Entra en el repo antes de las comprobaciones (la terminal se abre en `$HOME`, donde no se puede importar `jarvis`).
- Si el micrófono guardado (`mic_device_name`) no está conectado, graba con el del MacBook y avisa, en lugar de abortar.
- Cambia la salida del sistema a "Jarvis Multi-Output", que **se reconstruye en cada sesión** alrededor de la salida activa (altavoces, auriculares o AirPods), y la restaura al terminar.

**Eco:** sin diadema, el micrófono capta lo que suena por los altavoces y las voces de los demás quedan también en tu pista. Usa diadema; la cancelación de eco está apuntada en el roadmap (§9.3).

## 4. Uso diario

| Quiero… | Dónde |
|---|---|
| Ver todas las reuniones y en qué paso están | `http://pc:8766/` (filtros: por etiquetar, en curso, con fallos) |
| Poner nombres a los hablantes | **Etiquetar** → la reunión → escuchar fragmentos → "Guardar y resumir" (o "Guardar para luego"). **Unknown** marca a quien no se puede identificar |
| Reconstruir las huellas de voz (tras corregir etiquetas antiguas) | **Etiquetar** → "Reconstruir huellas de voz". Usa también el audio archivado; si alguien fuera a perder su huella, no guarda nada, y antes de guardar deja `voices.bak-<fecha>` |
| Asignar reuniones sin workstream | **Organizar** → "Asignar automáticamente" (solo asigna si el modelo da 3 veces el mismo hub) o el desplegable de cada reunión |
| Crear un workstream que propone el automático | **Organizar** → "Workstreams nuevos sugeridos": todos los campos son editables; las personas salen de `people.toml` |
| Borrar una reunión (por ejemplo, de prueba) | Detalle de la reunión → "Borrar sesión". Va a `sessions/.trash/` (recuperable); la nota de Obsidian no se toca |
| Relanzar un paso | Detalle de la reunión → botón del paso |
| Ver qué se está ejecutando y su log en vivo | **Cola** |
| Subir o bajar prioridad, quitar un trabajo, pausar la cola | **Cola** |
| Leer el vault desde el iPhone, el iPad o un equipo sin rsync | **Vault** (solo lectura, con wikilinks y enlaces entrantes) |
| Saber desde la terminal del Mac cómo van mis reuniones | `jarvis-client status` |
| Abrir el panel | `jarvis-client open [session_id]` |
| Forzar el envío de lo pendiente | `jarvis-client push` |

## 5. Problemas frecuentes

| Síntoma | Causa y solución |
|---|---|
| "Server not reachable" al terminar de grabar | El PC está apagado o sin Tailscale. La grabación queda en `~/Jarvis_Outbox` y el agente la envía al volver la conexión. |
| La transcripción falla con "no speech found" | El audio está en silencio. Revisa que BlackHole o el monitor estén bien enrutados. |
| La web responde 403 | Entras desde un usuario de Tailscale que no está en `allowed_logins`. |
| La web responde 421 | Entras por un nombre de host que el servidor no conoce. Usa `pc`, la IP de Tailscale o añade el nombre en `JARVIS_ALLOWED_HOSTS`. |
| El PC no vuelve tras un corte de luz | Sigue [PC-ARRANQUE-DESATENDIDO.md](PC-ARRANQUE-DESATENDIDO.md): BIOS, `docker.service` y desbloqueo con TPM2. |
| No se oye el audio del Mac mientras grabas | "Jarvis Multi-Output" estaba creado con otra salida. Ya se reconstruye en cada sesión; si vuelve a pasar, revisa en Configuración de Audio MIDI de qué dispositivos se compone. |
| Los fragmentos de una reunión antigua no suenan | Su audio está archivado en `/mnt/media/Jarvis_Audio`: comprueba que el disco esté montado en el PC. |

## 6. Qué está probado y qué no

**Probado en el PC el 2026-12-03/04** (entorno aislado): grabación con `--record-only`, subida y cola, WhisperX + pyannote + voiceid en el contenedor con GPU, etiquetado web, resumen, exportación y retranscribir.

**Probado con datos reales el 2026-12-04:**
- Servidor desplegado en `pc:8766` contra tus datos reales.
- Mac real como cliente: atajo Option+R → grabación con BlackHole → FLAC → subida → transcripción en el PC.
- Etiquetado web con audio archivado, borrado de sesiones y Organizar (incluida la creación de un workstream sugerido).

**Sin probar:**
- Una reunión real completa desde el Mac hasta Obsidian (las grabaciones de prueba se borraron antes del resumen).
- Subidas desde otra red (hotspot del móvil).
- Grabar sin red y que el agente envíe la sesión sola al volver la conexión.
- Corte de luz (ver [PC-ARRANQUE-DESATENDIDO.md](PC-ARRANQUE-DESATENDIDO.md)).
