> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Etapa 8: revisión de conjunto intermedia (Zoom Out)

*   **Documento:** `docs/designs/PLAN-optimizar-y-publicar.md`, completo. Es la versión revisada después de la etapa 7. La parte de diseño va de la línea 1 a la 935, y el plan detallado de la 936 al final.
*   **Fecha:** 2026-12-22.
*   **Revisor:** `egm-zoom-out`, con contexto limpio y el estándar `zoom-out-standard`.
*   **Contexto:** el mismo de las etapas 5 y 7, más `zoom_out_report.md`, para comparar con lo que se encontró en la etapa 5.
*   **Comprobado por el orquestador:**
    *   **Si Qwen3 falla, el trabajo pasa a Whisper sin avisar.** En `tools/run_whisperx.py:394-396`, el runner solo escribe un aviso en el log y sigue con Whisper (M2).
    *   **Solo los modelos de pyannote deciden si se trabaja sin red.** En `run_whisperx.py`, `repos_needed` sale de `_required_pyannote_repos()`, y después se fija `HF_HUB_OFFLINE=1` (M6).

| 🔴 Blocker | 🟡 Major | 🟢 Nit |
|---|---|---|
| 1 | 10 | 12 |

Identificadores: `zoomout8-1-*`.

--------------------------------------------------------------------------------

**Veredicto: el plan todavía no pasa.** Hay 1 bloqueante, 10 mayores y 12 menores.

- **Lo que está bien:** el contexto alcanza. Se entiende qué se quiere hacer y por qué, y el plan sigue atacando el problema de fondo.
- **Lo que se arregló a medias:** la parte de diseño ya resuelve cuatro cosas: la vuelta atrás, el compose que sirve en otra máquina, el audio de ejemplo y la instalación limpia. Casi nada de eso llegó al plan detallado.
- **Lo que trae riesgos nuevos:** el segundo servidor, 3e y el guardián. El texto los da por cubiertos, pero no lo están.

---

## Bloqueante

### B1. El plan detallado ya no implementa lo que dice la parte de diseño
**Alcance:** líneas 936-1412 frente a 297-705.

**Qué está mal:** quien siga el plan detallado no construye varias piezas que exigen G2, G5 y G6, y en otras hace lo contrario de lo que dice la parte de diseño:

| # | Parte de diseño | Plan detallado |
|---|---|---|
| 1 | La clave de mayo se revoca en la Fase 0 (373-375), y en la Fase 6 solo se comprueba (654). | "Revocar la clave" sigue en la Fase 6 (1381). |
| 2 | Servidor de prueba: el compose lee `JARVIS_IMAGE_TAG` y `JARVIS_QUEUE_DIR`, con su propio `.env` y `~/jarvis-test` (377-398). | No aparece. Sigue la línea "Etiquetar … `jarvis-server:main-536eb00`" (948), que viene de la vuelta atrás que ya se quitó. |
| 3 | Línea base: 3 corridas, tiempo por fase separando la carga, y picos de VRAM y RAM (399-405). | Una sola fila "clean timing", sin medir nada más (950-955). |
| 4 | Compose para otra máquina: cinco cambios y `docker-compose.tailscale.yml` (434-451). | No hay entrada para `docker-compose.yml`, para el archivo de Tailscale ni para `.env.example`. Solo dice "se aplica el mapa" (1052). |
| 5 | El mapa de reemplazos se arma en la Fase 6 (655-664), y el guardián lo lee "si existe" (461-462). | Se crea en la Fase 1 y se aplica a los archivos (961-977). |
| 6 | Guardián: modo `--tree`, sin distinguir mayúsculas, tres fuentes (también workstreams y hubs) y un hook `pre-push` que falla si faltan las listas (452-468). | No tiene `--tree`, porque ese es el modo por defecto. Distingue mayúsculas en los nombres. Usa dos fuentes. No hay hook, solo una regla en CONTRIBUTING (985-1005, 1128-1129). |
| 7 | Audio de ejemplo en `examples/sample/`, con `ATTRIBUTION.md` (477-480). | No aparece. |
| 8 | `pyproject.toml`: el extra `dev` ya existe, se borra el extra `server` y `requires-python` pasa a `>=3.13` (488, 494, 499). | Dice "un extra nuevo, `dev`" (1105-1107). No dice nada de `server` ni de `requires-python`. |
| 9 | Se borran `requirements/cuda.in`, `cuda.lock` y `whisperx.in`, y se tocan `setup.sh` y `Dockerfile.test-cpu` (492). | No están en la lista de borrado (1112-1120). |
| 10 | 3a: se arregla `HF_HUB_CACHE` en `run_whisperx.py` (dos sitios) y en `voiceid.py`, y se mide en la instalación limpia de la Fase 5 (539-549). | Solo cambian el README e `install.md`, y se mide en la Fase 3 (1223-1231). |
| 11 | 3b: primero se prueba un lote mayor (551). | El lote mayor no aparece, y sí aparece un cambio a `eval_bench.py` (1245-1249). |
| 12 | 3e (583-589). | No aparece, ni siquiera en el plan de verificación. |
| 13 | La actualización del índice pasa a `index.py` (611). | `_update_index` va a `ledger.py` (1339). |
| 14 | La prueba de salida idéntica (615-618). | No está ni en la Fase 4 ni en el plan de verificación (1386-1412). |
| 15 | `SECURITY.md` (896-897). | No aparece. |
| 16 | La línea que avisa del idioma va en `docs/adr/` y en `docs/designs/` (526-528). | Solo va en `docs/adr/` (1215-1219). |
| 17 | G2: 3 corridas, la mediana, y una bajada mayor que la diferencia entre corridas (157-163). | "Una fila por medición" (1291). El plan de verificación solo pide el 5 % (1402-1403). |

**Por qué importa:** el plan detallado es lo que se sigue al programar. Hoy no tiene tareas para G5 (el compose para otra máquina y el audio de ejemplo), para G6 (el servidor de prueba) ni para 3e. Y en seis puntos obliga a quien programa a elegir entre dos versiones.

**Arreglo:** rehacer el plan detallado de las Fases 0, 1 y 3 con una entrada por archivo, siguiendo la tabla, y borrar las líneas 948, 1106, 1245-1249 y 1381.

---

## Mayores

### M1. Al mezclar, producción pierde Tailscale y la carpeta de audio
**Alcance:** 434-443, 646-650, 1367-1373; `docker-compose.yml:42-43`.

**Qué está mal:**
- La Fase 1 saca el socket de Tailscale a `docker-compose.tailscale.yml` y cambia la carpeta de audio por defecto. El texto dice que "el `.env` del autor" lo resuelve (438-443), pero ningún paso cambia ese `.env`.
- El revisor miró qué claves tiene el `.env` de producción: tiene `TZ`, pero no `COMPOSE_FILE` ni `JARVIS_AUDIO_ARCHIVE`.
- `~/.config/jarvis/config.toml:98` dice `audio_archive_dir = "/mnt/media/Jarvis_Audio"`.

**Por qué importa:**
- **Se pierde Tailscale.** Después del `up` del paso 7 de la Fase 5, el contenedor ya no monta el socket. Según el propio diseño (447-449), entonces solo escucha en 127.0.0.1. El Mac y el portátil dejan de llegar al servidor, y sus grabaciones se quedan en el outbox.
- **Se pierde la carpeta de audio.** `/mnt/media/Jarvis_Audio` deja de montarse. El archivado se salta sin avisar (`jarvis/commands/sessions.py:365`), y los fragmentos antiguos no suenan en `/label`.
- **La validación no lo ve.** El `.env` de prueba se copia del de producción en la Fase 0, y tampoco lleva `COMPOSE_FILE`.

**Arreglo:**
- En el paso 7, antes del `up`, añadir esas dos líneas al `.env` de producción.
- Exigir que `docker compose config` dé lo mismo antes y después de mezclar, salvo la imagen. No hace falta escribir código.

### M2. Los dos servidores comparten la GPU, y el fallo no es el que dice la tabla de riesgos
**Alcance:** 395-398, 878, 880, 751-752; `settings.py:31-34`; `run_whisperx.py:389-396`; `asr_qwen3.py:73-87`.

**Qué está mal:**
- **El fallo es otro.** La fila 3 de la tabla de riesgos (880) dice que "el trabajo falla y se reintenta". No es así:
  - Si falta memoria, Qwen3 baja el lote hasta 1, y eso lo hace más lento.
  - Si aun así falla, el runner pasa a Whisper con solo un aviso en el log. El trabajo termina como correcto, pero con peor texto.
  - El bench se protege de esto (`eval_bench.py:379-380`), pero producción no.
- **La cola no impide que coincidan.** La cola espera mientras queden menos de 6 GB libres (`gpu_min_free_gb`), pero el pico de Qwen3 es de 7,6 GB (`settings.py:31-34`). Mientras un servidor diariza, el otro puede ver sitio y arrancar Qwen3. 3e lo empeora.
- **La prueba citada no mira esto.** La fila 1 (878) dice que la salida idéntica de la Fase 4 "lo detecta antes". Esa prueba compara la exportación entre `main` y el worktree, no lo que escribe el servidor de prueba.
- **Falta el viaje.** Empieza el 2026-12-26 (ADR-001:6), y el plan no dice si el servidor de prueba sigue encendido mientras el autor está fuera.

**Por qué importa:** el servidor de prueba puede empeorar las notas de producción sin avisar, y G6 promete justo no tocarlas.

**Arreglo, sin código:**
- El servidor de prueba solo se arranca durante una sesión de validación y se para al acabar.
- Mientras corre, la cola de producción se pausa desde el panel.
- Nunca queda encendido durante el viaje.
- Corregir las filas 1 y 3 de la tabla de riesgos.

### M3. La grabación real con el cliente del worktree acaba en el vault de prueba y no tiene respaldo
**Alcance:** 632-634, 1367-1373; `CLIENTE-SERVIDOR.md:57-63`; `settings.py:111-112`.

**Qué está mal:**
- **No se dice cómo apuntar al servidor de prueba.** El cliente lee `server_url` de `~/.config/jarvis/config.toml`, que es el mismo para los dos checkouts. Ya existe la variable `JARVIS_SERVER_URL`; basta con nombrarla en el plan.
- **La nota no llega al vault real.** La nota de esa reunión real se guarda en `~/jarvis-test`, así que el CUJ 1 falla para ella.
- **Se puede perder la grabación.** Si el `cli.py` nuevo falla a mitad de la reunión, la grabación se pierde. Es el único fallo de todo el plan que no tiene vuelta atrás, y la tabla de riesgos no lo nombra.

**Arreglo:**
- Con el cliente del worktree, grabar una llamada de prueba (por ejemplo, un audio de AMI por los altavoces) o una reunión que también grabe otro equipo.
- Si se graba una reunión real, mandar después el FLAC a producción con `JARVIS_SERVER_URL`.
- Añadir este caso a la tabla de riesgos.

### M4. 3e añade un segundo camino al runner, sin tareas, y su promesa de calidad no se cumple
**Alcance:** 583-589, 550-553. En el plan detallado no aparece.

**Qué está mal:**
- **La calidad sí puede cambiar.** "No cambia ninguna cifra de calidad" (585-586) solo es cierto si no falta memoria. Si Qwen3 se queda sin memoria mientras el proceso padre diariza, el trabajo pasa a Whisper sin avisar (M2). En paralelo eso es más probable.
- **La regla de "la suma de los dos picos" (588-589) tiene dos huecos:**
  - Usa picos medidos antes de 3b, y 3b sube el pico de los embeddings.
  - No dice dónde se guardan esos picos.
- **Faltan dos detalles:** cómo dice la fila del bench si corrió en serie o en paralelo, y qué pasa en CPU.

**Arreglo, la versión más pequeña:**
- Hacer 3e después de 3b.
- Si Qwen3 falla mientras corre en paralelo, repetirlo en serie antes de pasar a Whisper.
- Poner el modo (en serie o en paralelo) en la etiqueta de la fila del bench. En CPU, siempre en serie.
- Añadir al plan detallado los archivos, la prueba y la fila.

### M5. La Fase 0 pide medidas que el código no da y que no se pueden tomar "en 536eb00"
**Alcance:** 399-405, 950-955, 904-906.

**Qué está mal:**
- **El código no las da.** El runner solo guarda los tiempos de `whisper`, `align`, `diarize` y `total` (`run_whisperx.py:683-688`), y `results.tsv` no tiene columnas de VRAM ni de RAM.
- **Medirlas es código nuevo.** Separar la carga del proceso, y medir el pico de cada fase, también el de Qwen3, que corre en un subproceso, pide cambios en el runner, en `asr_qwen3.py` y en el bench. Ese código no existe en `536eb00`.
- **Una de ellas no se usa.** Ninguna decisión depende de separar la carga del proceso: 590-592 deja fuera la carga de librerías.

**Arreglo:**
- La línea base son 3 corridas del bench actual en `536eb00`, sin tocar código. Los segundos de cada fase ya están en `timings`, dentro de cada `hyp.json`.
- La VRAM se mide desde fuera con `nvidia-smi --query-gpu=memory.used --format=csv -lms 500` mientras corre el bench, y se cruza con las horas del log.
- La RAM se mide con `/usr/bin/time -v`.
- Se quita la separación entre carga y proceso.

### M6. G3 y 3a prometen descargas al momento de usarlas, pero la política sin red las bloquea
**Alcance:** 164-167, 546-549; `run_whisperx.py:141-152, 374, 422-445`.

**Qué está mal:**
- **Qué pasa hoy.** El runner decide si sale a la red mirando solo los modelos de pyannote. Después de la primera corrida fija `HF_HUB_OFFLINE=1` durante 30 días, y el subproceso del ASR hereda esa variable.
- **La reserva no se descarga.** En una instalación nueva, si Qwen3 falla, Whisper turbo no se puede descargar y el trabajo muere. Es lo más probable en la GPU de 8 GB que pide el README, porque el pico de Qwen3 es de 7,6 GB.
- **El español tampoco.** Pasa lo mismo con la primera reunión en español: su wav2vec2 viene de Hugging Face.
- **La revisión lo empeoró.** El Catalyst ya lo avisó en la etapa 5 (hallazgo 7), y la revisión añadió justo la frase contraria: "lo descarga la primera vez".

**Por qué importa:** el CUJ 2 falla en la segunda o tercera reunión de un usuario nuevo. La Fase 5 solo prueba la primera.

**Arreglo, una de dos:**
- Que `repos_needed` incluya el modelo de reserva y el wav2vec2 del idioma cuando no están en la caché. Son unas pocas líneas, con su prueba.
- O contar turbo como parte de la configuración, descargarlo al instalar y reescribir G3 como "la configuración por defecto y su reserva".

### M7. La condición para mezclar creció con pruebas de publicación, y la instalación limpia prueba menos de lo que dice
**Alcance:** 193-200, 635-645, 850-861.

**Qué está mal:**
- **Bloquean la mezcla sin probar la grabación.** G6 existe para proteger la grabación diaria. Los pasos 5 (modo CPU) y 6 (instalación limpia) no prueban la grabación, pero bloquean la mezcla y alargan la vida de la rama. Ese es justo el costo que acepta la Alternativa L. El nit 11 de la etapa 5 ya lo señalaba; ahora es peor.
- **Solo protege el día de la prueba.** La frase "es lo único que impide que el modo CPU se rompa" (637-638) solo vale ese día.
- **El mismo PC no es una máquina nueva.** La instalación limpia se hace con otro usuario en el mismo PC. Ese PC ya tiene el driver, el NVIDIA Container Toolkit, Compose y la imagen base `nvidia/cuda`, así que nada de eso se prueba.
- **Falta el camino sin GPU.** Tampoco lo prueba, y G5 dice "en otra máquina" (27, 190-192).

**Arreglo:**
- Mover los pasos 5 y 6 a la Fase 6, antes de "Subir".
- Escribir en *Risks & Limits* qué no prueba una instalación hecha en el mismo PC.
- Medir el tamaño con `docker image ls` y con la caché de modelos.

### M8. El guardián creció, y las dos partes del documento lo describen distinto
**Alcance:** 452-468, 980-1007, 1128-1129, 184-187.

**Qué está mal:**
- **Las dos versiones no coinciden.** Las diferencias están en B1, fila 6.
- **Falla siempre, por diseño.** `--history` recorre `git log --all -p`, que imprime la línea `Author: … <correo>` de cada commit. El correo está en la lista privada (974), y G5 lo acepta como autor de los commits (186-187). El guardián falla en los 138 commits.
- **Creció en vez de achicarse.** La etapa 5 (nit 9) pidió reducirlo. Ahora tiene dos modos, tres fuentes, reglas con `!`, una prueba propia, un hook y una regla en CONTRIBUTING.

**Arreglo:**
- **Una prueba de pytest.** Arma la lista con `load_people()`, `workstream_catalog()` (`jarvis/pipelines/workstream.py:39`, que ya da los nombres de los hubs) y la lista privada, y corre `git grep -l -w -i -F -f <lista>`.
- **Cuándo se salta.** La prueba se salta si faltan las listas, salvo cuando el hook `pre-push` fija una variable de entorno; en ese caso falla.
- **En la Fase 6.** `git log --all -p --format=%B | grep -c -w -i -F -f <lista>` (sin las cabeceras de los commits), más gitleaks.
- **Lo que sobra.** `tools/private_scan.py` y la regla de CONTRIBUTING.

### M9. 3c deja en `main` un backend que el servidor no puede usar
**Alcance:** 554-559, 1258-1273, 224-251.

**Qué está mal:**
- **El plan detallado hace más que medir.** La parte de diseño dice "solo medir", pero el plan detallado toca:
  - `EXTERNAL_ASR`;
  - las opciones de `--asr` (`run_whisperx.py:311`);
  - el préstamo de las librerías de CUDA, que hoy solo se hace para `parakeet` (377-380);
  - las opciones de `eval_bench.py:499`.
  - Y además dice "si cumple, se quedan" (1273).
- **El servidor no lo puede usar.** Ese backend vive en un venv del host, fuera de la imagen. Le pasa lo mismo que a Parakeet (`docker/Dockerfile.server:41-42`).
- **No responde la pregunta.** La pregunta "Sin PyTorch" la deciden pyannote y wav2vec2, no Qwen3 (557-558).

**Arreglo, reutilizando lo que ya existe:**
- El script de ONNX se corre fuera de la rama.
- El runner toma sus segmentos con `--asr-segments` (`run_whisperx.py:309`).
- `eval_bench.py score --hyp-name` los puntúa (493-494), como se hizo en las filas 13-15 de `results.tsv`.
- Así no se toca código de producción.

### M10. Sigue sin decidirse qué modos se publican (etapa 5, M3)
**Alcance:** 594-603, 1305-1324.

**Qué está mal:**
- No hay una decisión D6 ni una alternativa rechazada sobre esto.
- La Fase 4 lleva todos los modos a `record_session.py`, con una dataclass `state`.
- Hay tres cosas sin dueño: el extra `mac` (`pyproject.toml:50-52`), `--mode batch` y `--diarize pyannote`. Al publicarlas, pasan a ser mantenimiento.

**Arreglo:** escribir una línea que lo decida. Una opción es borrar en la Fase 2, antes de partir los archivos, lo que no usa ningún lanzador. La otra es apuntarlo como alternativa rechazada, con su motivo.

---

## Menores

**N1. `JARVIS_QUEUE_DIR` sobra y queda a medias (381-383).**
- Con `JARVIS_HOME=~/jarvis-test`, la cola ya es otra.
- Si alguien fija `JARVIS_QUEUE_DIR`, `docker-compose.yml:36` sigue montando `${JARVIS_HOME}/Jarvis_Queue`, así que la cola queda dentro del contenedor y no en el disco.
- Solo hace falta `JARVIS_IMAGE_TAG`.

**N2. La comparación de la Fase 5 puede fallar aunque el código esté bien (389-394, 628-631).**
- Las copias de `~/.config/jarvis` y del vault se hacen en la Fase 0, así que llegan viejas a la Fase 5.
- "Tienen que coincidir" choca con el margen de 0,2 de G1 si se adopta la media precisión.
- Los nombres del vault real pueden venir de etiquetas puestas a mano.
- Arreglo:
  - Hacer las copias en el paso 3.
  - Comparar las palabras y las etiquetas automáticas del runner, con el margen de G1.
  - Reenviar las reuniones con "Importar una grabación" (`server.py:531`).

**N3. El identificador del casco, con su número de serie, sigue en `scripts/jarvis-record-linux:114-115` y en varios docs.**
- Ninguna de las fuentes del guardián lo cubre.
- Las líneas 419-421 dicen que los scripts "ya son genéricos".
- Arreglo: añadirlo a la lista privada, y leer el dispositivo de `[audio] mic_device_name`, que ya existe (`CLIENTE-SERVIDOR.md:77`).

**N4. `requirements/client.in` repite las tres dependencias de `pyproject.toml:27-31`.**
- Así el cliente tiene dos fuentes de dependencias, en contra de G4 (169-171).
- Arreglo: en `docs/CLIENTE-SERVIDOR.md` y en `scripts/setup-macos.sh:108`, cambiar `-r requirements/client.in` por `uv pip install -e .`, y borrar el archivo.

**N5. gitleaks en el CI (469-470, 1096-1099) va a encontrar la clave de mayo.**
- La clave sigue en el historial privado hasta la Fase 6.
- Arreglo: un `.gitleaksignore` con las dos huellas de esa clave, que se borra al reescribir el historial.

**N6. El orden de las comprobaciones en la Fase 6.**
- El paso 4 cambia archivos, y el paso 5 exige que el árbol sea idéntico al original. La comparación tiene que hacerse antes del paso 4.
- La búsqueda de variantes (661-664) también puede cambiar el árbol. Debería hacerse en la Fase 1, al armar el mapa.

**N7. Quitar el usuario de GitHub de los docs (416-417) no sirve si el repo público vive en esa misma cuenta.** Hay que decidirlo.

**N8. 3b: el cambio a `eval_bench.py` sobra.**
- `eval_bench.py` ya pasa al runner lo que va después de `--` y lo guarda en `runner_args` (479-483, 388). Por eso la entrada 1245-1249 no hace falta.
- Mantener `--diarize-precision` "para comparar" (1241) es especulativo.

**N9. Quedan dos cosas sueltas en 3d.**
- Nadie pide medir Qwen3 en CPU (562-564).
- En CPU, el bench usa `int8` (`eval_bench.py:364`), y la referencia es turbo en GPU con fp16 (567-569). El plan no dice qué pasa si sale más de 0,2 puntos peor. Hay que escribir "se documenta y no bloquea".

**N10. La Fase 4 baja al nivel de funciones (1297-1339).**
- La tabla de 41 funciones privadas se queda vieja con cada arreglo que entre en `main` (309-312).
- Basta con la regla: un módulo por tipo de nota, y la fachada mantiene la API pública.
- El recuento tampoco cuadra: el diseño dice "unos 20" (613) y el plan detallado "18 y las pruebas" (1348). Hoy son 23 los archivos `.py` que nombran `export_obsidian`.

**N11. `tools/bench/` (507, 1142-1160) aporta poco frente a `tools/README.md`, y obliga a cambiar rutas y pruebas.** Sigue abierto desde el nit 14 de la etapa 5.

**N12. CUJ 2 y el README.**
- El plan no dice cómo sube el audio de ejemplo un usuario que solo tiene el servidor. Se hace con "Importar una grabación" (`panel.html:31`).
- El README fija "8 GB de VRAM libres" (1181) antes de que la Fase 0 lo mida (904-906).

---

## Estado de los hallazgos de la etapa 5

| Etapa 5 | Ahora |
|---|---|
| M1: cliente, vuelta atrás y clones | A medias. La vuelta atrás y los clones están resueltos. La grabación con el cliente del worktree tiene huecos (M3), y queda suelta la etiqueta `main-536eb00` (948). |
| M2: publicar queda detrás de todo | Cerrado con una decisión (Alternativa L). La condición para mezclar creció (M7). |
| M3: qué modos se publican | Abierto (M10). |
| M4: compose atado a la máquina | Resuelto en la parte de diseño. Falta en el plan detallado (B1), falta cambiar el `.env` (M1) y el casco sigue (N3). |
| M5: audio de ejemplo e instalación limpia | Ya tienen fase, pero el plan detallado no las recoge (B1) y la prueba es más débil de lo que dice (M7). |
| M6: dependencias | Resuelto en la parte de diseño, salvo `client.in` (N4). El plan detallado lo contradice (B1). |
| M7: 3c | A medias (M9). |
| M8: D2 frente a F | Resuelto. |
| N9: guardián | Peor (M8). |
| N10: 3b y `eval_bench` | Abierto (N8). |
| N11: 3d y la prueba de CPU | Peor (M7, N9). |
| N12: Fase 4 | Abierto (N10). Lo de `ledger` frente a `index` ahora es una contradicción entre las dos partes (B1). |
| N13: CUJ 4 | Resuelto. |
| N14: `tools/bench/` | Abierto (N11). |
| N15: datos de referencia | Resuelto, salvo la congelación y el viaje (M2). |

---

## Lo que no pudo verificar el revisor

- No ejecutó git ni pytest. No contó los 138 commits ni las 483 pruebas, y no vio qué rango de commits revisa gitleaks-action v2 en un push (N5).
- No comprobó qué hace el servidor con `bind = "tailscale"` cuando no tiene el socket. M1 se apoya en lo que dice el propio diseño (447-449).
- No midió la VRAM de pyannote, ni si cabe junto a Qwen3 en la GPU del PC (M4).
- No comprobó qué hace el agente de cliente del PC con `~/Jarvis_Outbox` cuando el cliente del worktree sube al servidor de prueba (M3).
- Del `.env` de producción solo miró qué claves tiene (`TZ` sí; `COMPOSE_FILE` y `JARVIS_AUDIO_ARCHIVE` no), no sus valores.
- No verificó la licencia de AMI ni las de los modelos.

**Según el revisor, los dos puntos más graves son M1 y M3:** pueden cortar la grabación diaria o hacer perder una reunión. El resto cuesta tiempo, no datos.
