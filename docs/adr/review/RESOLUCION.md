> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Resolución de la revisión Goldfish (plan v4)

Revisores (contexto limpio, perfiles del plugin EGM): zoom-out, crítico de diseño, preparación para implementar, verificación contra el código. Informes completos en esta carpeta. **Este documento manda sobre el PLAN v3 donde se contradicen.**

## Cambios de diseño aceptados

| # | Hallazgo | Decisión v4 |
|---|---|---|
| 1 | El cliente reescribía la grabación que ya existe en `cli.main` (zoom-out B1, readiness B3, codebase 5) | El cliente **es `jarvis-cli`** con un flag nuevo `--record-only`: graba igual que hoy (`--mode single`, dispositivos, BlackHole, marcadores, título al cerrar), escribe el JSON de la sesión (metadatos + marcadores, sin segmentos) en `~/Jarvis_Outbox/<id>/` y **no** diariza, ni resume, ni archiva. Después `jarvis.remote.client` empaqueta y sube. Cambio en `cli.py`: una rama pequeña. |
| 2 | `--recover-transcribe` hace doble pasada y no admite relanzar (codebase B1, readiness B1) | La transcripción usa `reprocess_session_with_whisperx` (lo mismo que `--reprocess-whisperx`): ya conserva título, idioma y marcadores del JSON, hace copia de seguridad y ejecuta voiceid. No se toca `recovery.py`. |
| 3 | Nadie convertía FLAC → WAV (todos) | El trabajo de transcripción decodifica `*.flac` → `*.wav` (16 kHz mono) antes de procesar. |
| 4 | Mover de `incoming/` a sesiones no es atómico entre volúmenes (crítico B2) | Las subidas van a `~/Jarvis_Logs/.incoming/<id>/`, en el mismo sistema de archivos que `~/Jarvis_Logs/sessions/`: el `rename` es atómico. |
| 5 | Nombres viejos tras retranscribir (crítico B1) | Antes de retranscribir, `speakers.toml` y `voiceid.json` se mueven a `*.bak-<fecha>`; voiceid vuelve a rellenar las voces conocidas. |
| 6 | `--summarize` exporta solo (config `auto_on_summarize = true`) y no hace nada si el hash no cambió (codebase 2-3, readiness B1) | Paso Resumen = `re_finalize_session` + `summarize_session(force=True)` con la exportación automática **desactivada en memoria**. Paso Obsidian = `export_session_to_obsidian` aparte: un error de exportación se ve. |
| 7 | Dos workers: carreras en `people.toml`, voice store y vault (zoom-out M2, crítico 3) | **Un solo worker**, con prioridad y pausa. Un trabajo de resumen urgente espera como mucho a que termine el trabajo en curso. Elimina las escrituras concurrentes sin necesidad de bloqueos de archivo. |
| 8 | Guardar etiquetas desde la web necesita GPU (huella de voz) y escribe `people.toml` (crítico 3, readiness B2) | "Guardar" encola un trabajo `apply_labels` con prioridad alta: escribe `speakers.toml` y `people.toml` (función extraída de `label_speakers.py`), registra las huellas de voz y encadena el resumen. La web nunca carga torch. |
| 9 | La tabla `steps` duplica el estado que ya está en los archivos (zoom-out M1) | SQLite guarda **solo trabajos y el registro de origen** de cada sesión. El estado de cada paso se **deriva** de los archivos (JSON con segmentos, `speakers.toml` con nombres, `summary.md`, `summary.hash`) y de los trabajos. Sin importación de histórico: el panel lee `~/Jarvis_Logs/sessions` directamente. |
| 10 | "Todos reconocidos" es cierto por defecto si la diarización falla (crítico 5) | Se salta el etiquetado solo si hay **al menos un** hablante (que no sea el mic ni `SPEAKER_UNKNOWN`) y **todos** tienen nombre de voiceid (umbral de voiceid). Cero hablantes con audio de "otros" no silencioso → bandeja de etiquetado. |
| 11 | DNS rebinding, 127.0.0.1 sin identidad, ids sin validar (crítico 4, readiness 5) | Lista blanca de cabecera `Host`; `Origin` obligatorio en POST; 127.0.0.1 = confiable (mismo equipo); IPs de Tailscale = `whois` contra `allowed_logins`; ids validados con la expresión de sesión; HTML con Jinja2 (autoescape; ya viene con torch). |
| 12 | Safari/iOS no reproducen audio sin HTTP Range (crítico 4) | Las rutas de audio responden a `Range` (206). |
| 13 | Contenedor: secretos, `HOME`, archivo de audio, zona horaria (codebase 4, readiness 4) | Volúmenes montados **en la misma ruta** que en el host, `HOME=/home/<usuario>`, `TZ` del host, `/mnt/media/Jarvis_Audio` y `~/.cache/jarvis` montados, secretos desde `~/.config/environment.d/jarvis.conf` (`env_file`). El token del servidor va por variable de entorno, no en `config.toml`. |
| 14 | Cancelar deja procesos hijos con la GPU (crítico 3, readiness 5) | Cada trabajo corre en su propio grupo de procesos; cancelar = `killpg` (SIGTERM, SIGKILL a los 10 s). |
| 15 | `--learn-voices` sin `--rebuild` suma muestras repetidas (codebase 2, readiness) | La acción "Aprender voces" usa siempre `--rebuild`. |
| 16 | Quitar el `.venv` completo del PC rompe el modo local (crítico 5, readiness 5) | El `.venv` del PC **se queda**. `JARVIS_LOCAL=1` sigue funcionando y usa la GPU fuera de la cola (documentado). |
| 17 | La acción "Rediarizar solo" usa pyannote, que no es tu backend | Eliminada. Se relanza la transcripción completa con WhisperX. |
| 18 | Clientes Linux sin subidor en segundo plano (crítico 5) | `jarvis-client agent` funciona en Mac (LaunchAgent) y Linux (servicio systemd de usuario). En el PC la subida es a `127.0.0.1` al terminar la grabación. |
| 19 | La imagen duplicaba el `.venv` con un `chmod -R` en otra capa | Corregido (13,1 GB → ~7 GB). |

## Hallazgos no aceptados

| Hallazgo | Por qué no |
|---|---|
| Sustituir la autenticación por `tailscale serve` + cabeceras de identidad (zoom-out M3) | Añade configuración de Tailscale fuera de la app (el usuario pidió "nada extra"); `whois` por el socket ya funciona y se prueba desde el contenedor. |
| Quitar prioridad y pausa (zoom-out M2) | El usuario las pidió antes del viaje. Con un solo worker no añaden carreras. |
| Quitar el salto automático del etiquetado (crítico 5) | Decisión explícita del usuario; se endurece la regla (fila 10). |
