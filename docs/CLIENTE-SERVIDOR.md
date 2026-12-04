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
$EDITOR .env                   # JARVIS_TOKEN=<valor>, JARVIS_PORT si no quieres 8765

docker compose build           # la primera vez descarga ~7 GB (CUDA + torch)
docker compose up -d
docker compose logs -f         # debe mostrar "listening on http://<tailscale-ip>:8765/"
```

Después abre **http://pc:8765/** desde cualquier navegador de tu red Tailscale.

**Arranque automático.** El contenedor tiene `restart: unless-stopped`: vuelve en cuanto arranca Docker. En este PC Docker arranca por *socket activation*:
- `docker.socket` está habilitado; `docker.service` no.
- Docker se inicia la primera vez que algo usa su socket, normalmente al iniciar tu sesión de escritorio.

Opcional: `sudo systemctl enable docker` lo arranca con el sistema, sin esperar a que alguien use el socket. Sirve de seguro si el PC reinicia sin que nadie inicie sesión. La prueba que decide si hace falta es desenchufar el PC, volver a enchufarlo sin tocar nada y comprobar desde el Mac que el panel responde.

- **Quién puede entrar en la web:** desde el propio PC (`127.0.0.1`), siempre. Desde Tailscale, solo el dueño del nodo, comprobado con `whois`. Para permitir a otro usuario, añádelo a `allowed_logins` en `[server]` de `config.toml`.
- **Puerto:** `JARVIS_PORT` en `.env`, o `--port`.
- **Actualizar el código:** `docker compose build && docker compose up -d`. Solo se reconstruye la capa de código (unos MB). Si había trabajos en curso, vuelven a la cola al arrancar.
- **Volúmenes:** se montan **en la misma ruta** que en el host (`~/Jarvis_Logs`, `~/.config/jarvis`, `~/obsidian_vault`, cachés de modelos, `/mnt/media/Jarvis_Audio`), con `HOME` apuntando a tu home. Así las rutas de `config.toml` valen igual dentro y fuera del contenedor.
- **Secretos:** `HF_TOKEN` y `GEMINI_API_KEY` se leen de `~/.config/environment.d/jarvis.conf`, el mismo archivo que ya usa tu escritorio.

## 2. Cliente en el propio PC (`SUPER+R`)

Añade esto a `~/.config/jarvis/config.toml`:

```toml
[client]
server_url = "http://127.0.0.1:8765"
token = "<el mismo JARVIS_TOKEN>"
```

Después apunta el atajo al lanzador del repositorio, que ya tiene el modo cliente:

```bash
ln -sf ~/python/assistant/scripts/jarvis-record-linux ~/.local/bin/jarvis-record
```

- `SUPER+R` sigue igual. Al parar, en vez de abrir el etiquetador en la terminal, envía la grabación y te dice dónde seguirla.
- `JARVIS_LOCAL=1 jarvis-record` fuerza el flujo local de siempre. **Ojo:** ese modo usa la GPU fuera de la cola.
- Opcional en el PC: `scripts/install-client-agent.sh` instala el agente, que avisa con `notify-send` cuando una reunión está lista para etiquetar o terminada.

## 3. Cliente en el MacBook

```bash
cd ~/python/assistant && git pull     # o la rama, cuando esté fusionada
./scripts/setup-macos.sh --client     # entorno ligero: numpy + httpx + rich (~65 MB, sin torch)
```

El entorno completo que ya tienes en el Mac también sirve. `--client` solo hace falta si quieres uno ligero.

Añade esto a `~/.config/jarvis/config.toml` en el Mac:

```toml
[client]
server_url = "http://pc:8765"
token = "<el mismo JARVIS_TOKEN>"
# outbox_dir = "~/Jarvis_Outbox"   # dónde esperan las grabaciones no enviadas
# keep_days = 7                    # días que se guardan los FLAC tras procesarse
```

Instala el agente (LaunchAgent: envía lo pendiente, sigue el estado, avisa y borra copias viejas):

```bash
scripts/install-client-agent.sh       # log en ~/Library/Logs/jarvis-client.log
```

El atajo (skhd, Atajos o Raycast) sigue lanzando `scripts/jarvis-record-macos`. Con `[client] server_url` configurado, graba en modo cliente sin hacer nada más.

## 4. Uso diario

| Quiero… | Dónde |
|---|---|
| Ver todas las reuniones y en qué paso están | `http://pc:8765/` (filtros: por etiquetar, en curso, con fallos) |
| Poner nombres a los hablantes | **Etiquetar** → la reunión → escuchar fragmentos → "Guardar y resumir" (o "Guardar para luego") |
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
| El PC no vuelve tras un corte de luz | En orden: la BIOS ("Restore on AC Power Loss = Power On"); el desbloqueo del disco cifrado (ver el ADR, "Que el PC vuelva solo"); que llegue a la sesión de escritorio, o que `docker.service` esté habilitado. |

## 6. Qué está probado y qué no

**Probado en este PC el 2026-12-03/04:**
- Grabación real con `--record-only`, desde el entorno completo y desde el ligero sin torch.
- Subida, verificación y cola.
- Transcripción con WhisperX, pyannote y voiceid en el host y dentro del contenedor con GPU.
- Salto automático del etiquetado, etiquetado web con registro de voz, resumen con el LLM y exportación a Obsidian.
- Retranscribir apartando los nombres anteriores.
- Acceso por Tailscale con `whois` desde el contenedor.
- Todo con datos copiados a un entorno aislado; tus sesiones, tu vault y tu `people.toml` reales no se tocaron.

**Sin probar:**
- El Mac real (grabación con BlackHole y LaunchAgent).
- El servidor contra tus datos reales.
- Subidas desde otra red.
- Corte de luz.
