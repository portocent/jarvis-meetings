# Traspaso: continuar Jarvis cliente-servidor desde el Mac

**Para pegar en Claude Code, en el Mac, abierto en `~/python/assistant-cs`:**

> Lee `docs/HANDOFF-MAC.md` y continúa desde "Pasos en el Mac". Regla principal: no rompas lo que hoy funciona en este Mac, sobre todo los scripts que detectan reuniones y lanzan la grabación automáticamente. Antes de cambiar nada, encuentra esos scripts y dime qué llaman.

---

## Estado al cerrar la sesión del Mac (2026-12-04)

> Lo que sigue debajo es el traspaso original. Esta sección dice qué se hizo y qué queda. La guía de uso al día es [CLIENTE-SERVIDOR.md](CLIENTE-SERVIDOR.md).

**Hecho:**
- **Servidor desplegado** con datos reales en `pc:8766`. El 8765 lo ocupa `clipboard-server.py`.
- **Mac como cliente:**
  - Clon en `~/python/assistant-cs` con su propio venv ligero.
  - `~/.local/bin/jarvis-record` apunta al lanzador de la rama.
  - `[client]` en `config.toml`.
  - LaunchAgent instalado.
  - Atajo **Option+R** vía OmniWM y `~/Applications/Jarvis Grabar.app`.
  - Probado con una grabación real.
- **El Jarvis local** estaba en `~/projects/jarvis`, no en `~/python/assistant`, y no se tocó. El usuario decidió que el Mac ya no procesa.
- **El Mac no tenía** scripts de detección automática de reuniones (paso 0): solo existen en el PC.
- **Arreglos en la rama:**
  - Modo cliente que no se activaba desde el atajo.
  - Micrófono desconectado: graba con el del Mac.
  - Audio del sistema inaudible: se reconstruye el Multi-Output.
  - Fragmentos de sesiones archivadas que no sonaban.
- **Funciones nuevas en el panel:**
  - Botón Unknown al etiquetar.
  - Borrar sesiones (a la papelera, con marca de borrado que también limpia la copia del Mac).
  - **Organizar**: asignación automática con 3 votos, elección manual y workstreams nuevos sugeridos y editables.
  - **Reconstruir huellas de voz**: usa el audio archivado y nunca deja a nadie sin huella.
- **Punto 3 de "Sin hacer"** (botón "Aprender voces"): hecho como "Reconstruir huellas de voz".
- **Punto 5 de "Sin hacer":** no es rsync. Es **Syncthing en las dos direcciones** (`sendreceive` en Mac y PC). Queda pendiente decidir si se deja así.

**Queda:**
1. **Corte de luz (punto 4):** seguir [PC-ARRANQUE-DESATENDIDO.md](PC-ARRANQUE-DESATENDIDO.md) en el PC con acceso físico. Incluye `systemctl enable docker.service`, que **hace falta**: solo estaba el socket.
2. **Pruebas del paso 6:**
   - Reunión real completa hasta Obsidian.
   - Hotspot del móvil.
   - Sin red, con reenvío automático.
3. **Fusionar `feat/client-server` en `main`** con un PR.
4. **Opcional:**
   - Cancelación de eco (roadmap §9.3).
   - Vaciado automático de `sessions/.trash/`.

## Contexto (2026-12-04)

- **Objetivo:** el 2026-12-26 el usuario viaja con este MacBook, que no tiene GPU.
  - El Mac solo graba.
  - El PC de casa (`pc`, Linux, RTX 4070) procesa todo en una cola.
  - La red es Tailscale; no hay herramientas de sincronización.
- **Código:** rama `feat/client-server` de `https://github.com/<owner>/jarvis`.
  - En el PC está en el worktree `~/python/assistant-cs`.
  - `main` no se ha tocado.
- **Diseño:**
  - `docs/adr/ADR-001-cliente-servidor.md` cuenta cómo evolucionó.
  - `docs/adr/PLAN-cliente-servidor.md` es el plan.
  - `docs/adr/review/RESOLUCION.md` recoge la revisión Goldfish (4 revisores) y **manda sobre el plan**.
  - `docs/CLIENTE-SERVIDOR.md` es la guía de instalación y uso.
- **Cómo funciona:**
  - **Grabar:** `jarvis-cli --record-only` usa la misma captura de siempre (BlackHole, marcadores, título). Luego `jarvis.remote.client.hand_off` convierte a FLAC, escribe el manifest con sha256 y sube por HTTP a `jarvis-server`. Si no hay red, la grabación espera en `~/Jarvis_Outbox`.
  - **Servidor:** corre en Docker con GPU. Tiene un solo worker y la cola en SQLite.
  - **Pasos del servidor:** transcribir (`reprocess_session_with_whisperx`), etiquetar (en la web, `/label`; se salta si voiceid reconoce a todos), resumir y exportar a Obsidian.
  - **Panel web:** `http://pc:<puerto>/`, con panel, etiquetado, cola y visor del vault.
- **Decisiones fijas del usuario:**
  - Todo dentro de la app; Tailscale es solo la red.
  - El servidor va en contenedor.
  - El puerto es un parámetro.
  - Hay una interfaz para ver y relanzar cada paso.
  - El etiquetado es web.
  - La prioridad y la pausa de la cola van antes del viaje.
  - Los modelos se montan como volúmenes.

## Estado

**Probado en el PC** (entorno aislado en el scratchpad; los datos reales no se tocaron):
- Grabación real con `--record-only`, también desde un venv ligero sin torch.
- Subida y verificación.
- Transcripción, diarización y voiceid en el host y en el contenedor.
- Salto automático del etiquetado, etiquetado web, resumen y exportación.
- Retranscribir apartando los nombres anteriores.
- Acceso por `whois` de Tailscale desde el contenedor.
- `pytest tests` → 403 tests pasan.

**Sin hacer:**
1. **El servidor no está desplegado con datos reales.** En el PC (o por `ssh pc`, que tiene `sshd` activo):
   ```bash
   cd ~/python/assistant-cs && mkdir -p ~/Jarvis_Queue
   cp .env.example .env && python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   # poner ese valor en JARVIS_TOKEN dentro de .env (y JARVIS_HOME=/home/<usuario>)
   docker compose build && docker compose up -d && docker compose logs -f
   ```
   La imagen ya existe en el PC como `jarvis-server:dev`; `compose build` la etiqueta como `latest` usando la caché. **Pide confirmación al usuario antes de levantarlo**: es el primer arranque contra sus datos reales.
2. **El Mac real no está probado:** grabación con BlackHole en modo cliente, LaunchAgent y envío desde otra red.
3. **No hay botón en el panel para "Aprender voces".** La acción existe (`learn_voices`).
4. **Corte de luz:** BIOS "Power On" y desbloqueo LUKS con TPM2 en el PC. Docker ya arranca por `docker.socket`.
5. **Rsync que el Mac ya tiene con el vault:** confirmar que solo copia del PC al Mac.

## Pasos en el Mac

### 0. Primero, no romper nada (obligatorio)

En el Mac hay scripts que **detectan reuniones y lanzan la grabación solos**. En el PC son `jarvis-call-watcher` → `jarvis-join-meeting` → `~/.local/bin/jarvis-record`, con `JARVIS_TITLE` y la parada por `jarvis_status.sh stop`. En el Mac pueden ser otros: búscalos antes de tocar nada:

```bash
ls -la ~/.local/bin | grep -i jarvis
grep -rl "jarvis" ~/Library/LaunchAgents ~/.hammerspoon ~/.config/skhd ~/.skhdrc ~/.config/raycast 2>/dev/null
crontab -l 2>/dev/null | grep -i jarvis
readlink ~/.local/bin/jarvis-record
```

Anota qué ejecuta cada uno (ruta del lanzador, variables como `JARVIS_TITLE`, cómo paran la grabación) y **no cambies esos scripts**. El plan es que sigan llamando a `~/.local/bin/jarvis-record`. Lo único que cambia es a dónde apunta ese enlace, y se vuelve atrás en un segundo.

### 1. Clon aparte (el Jarvis actual del Mac no se toca)

```bash
cd ~/python && git clone -b feat/client-server https://github.com/<owner>/jarvis assistant-cs
cd assistant-cs && ln -s ~/python/assistant/.venv .venv   # reutiliza el venv actual: no instala nada
.venv/bin/python -c "import jarvis.remote.client, httpx, rich; print('ok')"
```

Comprueba que `~/python/assistant` es de verdad donde está el Jarvis del Mac. Si no lo es, ajusta la ruta.

### 2. Configuración

Añade a `~/.config/jarvis/config.toml`. El Jarvis antiguo solo mostrará "unknown section ignored".

```toml
[client]
server_url = "http://pc:8765"
token = "<JARVIS_TOKEN del .env del PC>"
```

Comprueba con: `.venv/bin/python -m jarvis.remote.client status`.

### 3. Prueba manual antes de cambiar el atajo

```bash
./jarvis-cli --no-confirm --record-only --title "prueba mac"     # 1-2 min; habla y pon audio; Ctrl+C
```

Debe comprimir a FLAC, subir y mostrar la URL. Después abre `http://pc:8765/` y sigue la sesión: transcripción, etiquetado y resumen.

Si `--record-only` falla en macOS, **arréglalo en la rama**: `jarvis/cli.py` (`_apply_record_only`) y `jarvis/remote/client.py`.

### 4. Cambiar el lanzador (reversible)

```bash
ls -la ~/.local/bin/jarvis-record        # apunta hoy a ~/python/assistant/scripts/jarvis-record-macos
ln -sf ~/python/assistant-cs/scripts/jarvis-record-macos ~/.local/bin/jarvis-record
```

- Así el atajo y los scripts automáticos usan el modo cliente sin cambiar.
- Para volver atrás: `ln -sf ~/python/assistant/scripts/jarvis-record-macos ~/.local/bin/jarvis-record`.
- `JARVIS_LOCAL=1` fuerza el flujo local (MLX en el Mac) si el PC no responde durante el viaje.

**Verifica** que el lanzador del Mac respeta `JARVIS_TITLE` y lo que usen los scripts automáticos. Si el Mac tiene un equivalente de `jarvis-join-meeting` que pasa el título de otra forma, adapta `scripts/jarvis-record-macos`, no el script automático.

### 5. Agente en segundo plano

```bash
scripts/install-client-agent.sh       # LaunchAgent; log en ~/Library/Logs/jarvis-client.log
```

### 6. Pruebas antes del viaje

1. Reunión real con la wifi de casa → etiquetar desde el navegador del Mac → resumen con responsables correctos.
2. Lo mismo con el Mac en el **hotspot del móvil**.
3. Grabar sin red (wifi apagada) → la sesión queda en `~/Jarvis_Outbox` → al volver la red, el agente la envía sola.
4. Una reunión lanzada **por los scripts automáticos**, no a mano.

## Referencia rápida del código nuevo

| Archivo | Qué hace |
|---|---|
| `jarvis/cli.py` | Flag `--record-only` y `_apply_record_only()`; al cerrar llama a `remote.client.hand_off` |
| `jarvis/remote/protocol.py` | Manifest, sha256, nombres permitidos |
| `jarvis/remote/settings.py` | `[server]` / `[client]` en `config.toml`, más variables de entorno `JARVIS_*` |
| `jarvis/remote/client.py` | Empaquetar, subir, `push` / `status` / `open` / `agent`, notificaciones |
| `jarvis/remote/server.py` | HTTP, autenticación (token, Host, Origin, `whois`), rutas |
| `jarvis/remote/store.py` | SQLite: trabajos y origen de cada sesión |
| `jarvis/remote/pipeline.py` | Encadenamiento y estado derivado de los archivos |
| `jarvis/remote/worker.py` | Un worker; cada trabajo es un subproceso en su propio grupo de procesos |
| `jarvis/remote/tasks.py` | Acciones: transcribe, apply_labels, summarize, export, set_title, learn_voices |
| `jarvis/remote/web/` | Plantillas Jinja2, etiquetador, visor del vault, CSS/JS |
| `docker/Dockerfile.server`, `docker-compose.yml` | Contenedor con GPU, volúmenes en la misma ruta que en el host |
| `scripts/jarvis-record-macos`, `scripts/jarvis-record-linux` | Lanzadores con modo cliente cuando hay `[client] server_url` |
| `scripts/install-client-agent.sh` | LaunchAgent (Mac) o servicio systemd de usuario (Linux) |
| `tests/remote/` | Tests de la cola, el worker, el servidor y el visor |
