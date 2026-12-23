> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Etapa 5 — Revisión de conjunto (Zoom Out + Inventive Catalyst)

*   **Documento:** `docs/designs/PLAN-optimizar-y-publicar.md` (1.185 líneas).
*   **Fecha:** 2026-12-22.
*   **Revisores:** `egm-zoom-out` (estándar `zoom-out-standard`) y
    `egm-inventive-catalyst` (modo REVIEW). Cada uno trabajó en un contexto
    limpio, sin la conversación del diseño.
*   **Contexto que recibieron:**
    *   `docs/adr/PLAN-mejoras-anarlog.md`
    *   `docs/bench/results.tsv`
    *   `docs/CLIENTE-SERVIDOR.md`
    *   `jarvis/cli.py`
    *   `jarvis/export_obsidian.py`
    *   `tools/run_whisperx.py`
    *   `docker-compose.yml`
    *   La copia parcial de anarlog en `~/.cache/jarvis-bench/anarlog-src/`.
*   **Lo que comprobó el orquestador después:**
    *   `docker-compose.yml:16` fija `image: jarvis-server:latest`.
    *   `docker-compose.yml` monta el socket de Tailscale y `/mnt/media/Jarvis_Audio`, y lee un `env_file`.
    *   `scripts/jarvis-record-linux:114-115` tiene el identificador del casco del autor, con su número de serie.
    *   El extra `dev` ya existe en `pyproject.toml`.
    *   `requirements/` tiene además `client.in`, `cuda.in`, `cuda.lock` y `whisperx.in`.

Los dos informes van completos y en orden.

--------------------------------------------------------------------------------

## Informe 1 — Zoom Out

**Veredicto:** pasa con cambios. El contexto alcanza: se entiende qué se quiere (optimizar, ordenar, publicar) y por qué se optimiza. No hay bloqueantes. El problema principal está en la forma del plan, no en las ideas. Todo va en una sola rama larga con una sola puerta de mezcla. Por eso publicar queda detrás del trabajo más largo y arriesgado, y la puerta de validación no prueba la parte del código que más cambia.

Encontré 8 hallazgos mayores y 7 menores (nits).

### Mayores

#### 1. Major: G6 no protege al cliente que graba, y la vuelta atrás no funciona tal como está escrita
**Alcance:** 105-115, 160-171, 221-229, 446-460, 488-491, 674-678, 835-847, 1072-1094.

**Por qué importa:**
- **El riesgo está en el cliente, y la validación prueba el servidor.** El riesgo que el diseño nombra es romper la grabación diaria (105-108). La grabación la hace `jarvis-cli --record-only`, o sea `jarvis/cli.py main()`, justo lo que parte la Fase 4 (1072-1094). Pero G6 y la Fase 5 solo pasan el servidor al worktree (166-167, 223-225, 450-454). El servidor no usa `cli.py`: transcribe con `jarvis/reprocess.py` (`jarvis/remote/tasks.py:136`). El cliente del PC apunta al checkout de `main` (`docs/CLIENTE-SERVIDOR.md:68`). Resultado: las 3 reuniones de validación se graban con el `cli.py` viejo, y el nuevo se estrena en la primera reunión real después de mezclar. Al lanzador `scripts/jarvis-record-linux` que cambia la Fase 1 (835-847) le pasa lo mismo, y ninguna prueba lo cubre. Una grabación perdida no se recupera.
- **La vuelta atrás no hace lo que dice.** `docker-compose.yml:16` fija `image: jarvis-server:latest` en los dos checkouts. Construir desde el worktree sobrescribe `latest`, así que el `docker compose up -d` de 451-452 y 674-675 arrancaría la imagen nueva. Además, Compose nombra el proyecto por la carpeta: `assistant` y `assistant-tuning` dan dos contenedores distintos que chocan en el puerto, porque usan red de host.
- **Los clientes del Mac y del portátil quedan fuera.** La Fase 6, paso 7 (488-491) borra `assistant-cs`. Pero el Mac y el portátil graban desde clones `assistant-cs` de `feat/client-server` (CLIENTE-SERVIDOR.md:80-84, 103-107). Tras reescribir el historial, esos clones no pueden traer cambios del repo nuevo, y el plan no dice cómo se migran.

**Lo más simple:**
- Durante la validación, apuntar `~/.local/bin/jarvis-record` del PC al lanzador del worktree (un `ln -sf`, y otro para volver).
- Escribir las órdenes de cambio y de vuelta: `down` en una carpeta, re-etiquetar `main-1a912c1` como `latest` (o parametrizar la etiqueta en `docker-compose.yml`), y `up -d` en la otra.
- Añadir a la Fase 6 un paso "re-clonar los clientes y rehacer el enlace".

#### 2. Major: publicar queda detrás de la optimización y de partir archivos, sin necesidad
**Alcance:** 258-288 (diagrama), 263-270, 567-577, 782-833, 943-957.

**Por qué importa:**
- **El orden contradice las reglas del propio diseño.** Según la regla 1 (263-266), mover código, borrar archivos y reescribir docs solo necesita pruebas y `ruff`. Aun así, las Fases 1 y 2 esperan en la rama hasta la puerta de 3 reuniones reales (Fase 5). Y la Fase 6 (publicar) depende de esa mezcla (285-287). Además, la Fase 1 cambia nombres en unos 41 archivos (782-833), entre ellos `export_obsidian.py` y 17 pruebas. La Fase 2 reescribe el README entero. Las dos chocan con cualquier arreglo que entre en `main`, y aun así van primero. Eso contradice la regla 2 (267-270).
- **La separación de ramas la crea el propio plan.** La rama larga genera el problema que luego hay que mitigar (110-112).
- **Falta la opción intermedia.** La Alternativa C (567-577) solo compara "todo en `main`" contra "todo en el worktree".

**Lo más simple:** mezclar en `main` las Fases 1 y 2 en cuanto pasen pruebas y `ruff`, salvo el cambio del lanzador, que necesita una grabación real. Publicar desde ahí. Dejar el worktree y la puerta de reuniones reales solo para lo que cambia la salida o la grabación: 3b y la Fase 4.

#### 3. Major: no se decide qué partes de Jarvis se publican antes de ordenarlas
**Alcance:** 64-80, 139-149, 177-179, 427-444, 525-533, 943-971, 1064-1094.

**Por qué importa:**
- **Hoy se usa un solo camino.** Los lanzadores diarios usan `--mode single --diarize whisperx` y, en modo cliente, `--record-only` (`scripts/jarvis-record-linux:103-109,144`; `scripts/jarvis-record-macos:142`).
- **Hay mucho código que no usa nadie, o solo un modo de reserva:**
  - El modo en vivo (`--mode batch`) con `jarvis/whisper_backends/` (faster, mlx) solo lo usa el modo local de reserva del Mac (`JARVIS_LOCAL=1`, `jarvis-record-macos:119-130`), y el Mac ya no procesa nada (CLIENTE-SERVIDOR.md:100).
  - `--diarize pyannote` y `jarvis/diarize_pyannote.py` no los usa ningún lanzador.
  - Parakeet ya salió de la imagen (`docker/Dockerfile.server:41-42`) y empata con Whisper en cWER (`docs/adr/PLAN-mejoras-anarlog.md:124`).
  - El README todavía promete Windows (`README.md:34-36`).
- **D5 no cubre esto.** Decide el hardware (525-533), no los modos.
- **Partir sin borrar solo cambia el desorden de sitio.** Publicar convierte cada modo en algo que hay que mantener. La Fase 4 lleva todos los modos a `record_session.py`, con un dataclass `state` que guarda las variables locales de `main()` (1074-1081).
- **Borrar primero es lo más barato para G4.** Encoge `main()` antes de partirla. Encoge la reescritura del README, que incluye unas 900 líneas de diarización (966). Y quita dependencias, como el extra `mac` (`pyproject.toml:50-52`). No choca con el no-objetivo de 177-179, porque el flujo por defecto no cambia.

**Propuesta:** una decisión nueva, D6, con la lista de modos que se quedan. El resto se borra en la Fase 2, que no cambia la salida. La Fase 4 parte solo lo que quede.

#### 4. Major: la configuración de despliegue sigue atada a la máquina del autor (CUJ 2)
**Alcance:** 94-95, 231-239, 310, 313-318, 1042-1048.

**Por qué importa:** el plan solo cambia la ruta de `$HOME` en `.env.example` (310) y añade el archivo de CPU. Pero `docker-compose.yml` tiene varias cosas del autor:
- monta el socket de Tailscale (línea 43);
- lee los secretos de `~/.config/environment.d/jarvis.conf` (33). Si ese archivo no existe, `compose up` falla;
- usa por defecto `/mnt/media/Jarvis_Audio` (42). Si no existe, Docker crea la carpeta como root;
- fija `TZ` a la zona del autor (25).

Además:
- **El `~` en `.env` casi seguro no funciona.** Compose no expande `~` en los valores de `.env`, y `JARVIS_HOME` se usa también como `HOME` y como ruta dentro del contenedor.
- **El lanzador lleva datos del autor.** `scripts/jarvis-record-linux:114-115` tiene el identificador del casco Jabra del autor, con su número de serie. Eso contradice "sus scripts ya son genéricos" (313-316).

El estándar señala justo esto como antipatrón: configuración de despliegue fija en el código.

**Lo más simple:**
- Hacer opcionales los montajes personales (Tailscale, archivo de audio), con un override en `examples/`, como el de CPU.
- Usar `${JARVIS_HOME:-${HOME}}` en `docker-compose.yml`.
- Comprobarlo pronto con `docker compose config` en una máquina sin esas rutas, no recién en la prueba final (1178-1179).

#### 5. Major: el audio de ejemplo y la instalación desde cero no tienen fase
**Alcance:** 158-159, 236, 446-491, 1178-1179.

**Por qué importa:** G5 y el CUJ 2 dependen de "un audio de ejemplo publicable". Ninguna fase dice cuál es, con qué licencia, ni dónde vive. La prueba de instalar desde cero solo aparece en el Plan de Verificación (1178-1179). No está en la Fase 5 (448-460) ni en la Fase 6 (464-491), y es la prueba que demuestra que se puede publicar.

**Se puede reutilizar lo que ya existe:**
- AMI es CC BY 4.0, y `eval_bench.py prepare` ya lo descarga y reconstruye. Un trozo corto sirve como ejemplo.
- El panel ya tiene "Importar una grabación" (`jarvis/remote/server.py:531`). La persona nueva puede transcribir el ejemplo sin instalar el cliente.

**Propuesta:** añadir a la Fase 6, antes de "Subir", el paso "instalación limpia siguiendo solo el README".

#### 6. Major: la consolidación de dependencias se deja archivos, y el extra `dev` ya existe
**Alcance:** 72-74, 140-141, 348-355, 870-887.

**Por qué importa:**
- **Quedan listas sueltas.** G4 promete una sola fuente, pero el inventario y la lista de borrado ignoran estos archivos de `requirements/`:
  - `client.in` copia exacto las dependencias base de `pyproject.toml`, y es lo que CLIENTE-SERVIDOR.md:82 y 105 manda instalar;
  - `cuda.in` y `cuda.lock`, que su README ya llama obsoletos;
  - `whisperx.in`, que es un stub obsoleto.
- **El extra `dev` ya existe.** "Un extra nuevo `dev`" (349-350, 873-874) ya está en `pyproject.toml:46-49`, con las mismas versiones que `requirements-dev.txt`. El paso se reduce a borrar ese archivo y apuntar el CI a `.[dev]`.
- **El recuento no cuadra.** El texto dice "cuatro archivos más en la raíz" (73), pero la Fase 2 borra cinco.

#### 7. Major: 3c (Qwen3 en ONNX) es especulativo y no responde la pregunta que dice responder
**Alcance:** 192-214, 400-404, 553-565, 1025-1040.

**Por qué importa:**
- **No cambia nada en esta tarea.** El propio diseño dice que PyTorch se queda, porque whisperx y pyannote lo importan (213-214, 559-560). También dice que Qwen3 pesa lo mismo (561) y que quitar PyTorch no entra (403-404). Aunque 3c salga bien, aquí no cambia nada.
- **Mide la pieza que no decide.** Lo que decide la pregunta "Sin PyTorch" son las conversiones de pyannote y wav2vec2 y la reescritura de ese código, no Qwen3.
- **Deja código en `main` para un diseño futuro.** "Si cumple, se quedan para el diseño sin PyTorch" (1040) mete en `main` un cuarto backend de ASR y un entorno nuevo. Además, el cambio no es tan "igual que Parakeet" como parece: `run_external_asr` solo presta las librerías de CUDA cuando el ASR se llama `parakeet` (`tools/run_whisperx.py:377-380`), y `eval_bench.py` tiene sus propias `choices` (499).

**Lo más simple:** sacar 3c de esta tarea. Si se quiere el dato, hacerlo como prueba desechable que solo deja una fila en `results.tsv` y no se mezcla.

#### 8. Major: D2 (reescribir el historial) se apoya en una comparación sesgada, y falta decir para quién se publica
**Alcance:** 20-26, 473-487, 504-509, 596-606, 728-739, 1144-1146.

**Por qué importa:**
- **La desventaja de F también aplica a D2.** La Alternativa F tiene como contra "el repo privado tiene que quedarse privado para siempre" (602). Pero D2 también deja el repo privado como archivo (486-487). La única diferencia real es tener historial y `git blame` en público.
- **D2 cuesta mucho y su riesgo no tiene vuelta atrás.** A cambio, D2 trae: un mapa de reemplazos con reglas (728-739), la búsqueda de variantes (469-472), filter-repo, la traducción de identificadores (478-481), un ciclo de doble escaneo y re-clonar cada copia. Y deja un riesgo para siempre: un nombre de un colega escrito de otra forma queda público.
- **Sin el porqué, no se puede pesar.** El Overview dice qué se publica, pero no por qué ni para quién. Sin eso no se puede saber si el historial público vale ese costo.
- **Detalle técnico:** `git filter-repo` ya reescribe solo los hashes abreviados que aparecen en los mensajes de commit. Solo los archivos necesitarían la traducción.

**Propuesta:** escribir el propósito de la publicación y volver a comparar D2 con F.

### Nits

#### 9. Nit: el guardián de datos privados puede ser mucho más pequeño
**Alcance:** 326-337, 747-774, 895-896, 1162-1165.

- **Lo permanente cabe en una prueba.** La necesidad de siempre es que los archivos actuales no tengan esas palabras. `git grep -l -w -F -f <lista>` lo cubre e imprime solo rutas. Basta una prueba de unas 15 líneas que arme la lista con `load_people()` y la lista privada. No hace falta un `tools/private_scan.py` con reglas numeradas, ni una autoprueba de un escáner propio.
- **`--history` se usa una sola vez.** Es para la Fase 6, y ahí basta con `git log --all -p` y `--format=%B` pasados por `grep -c`, más gitleaks.
- **La regla de CONTRIBUTING no sirve a nadie más.** Pide a terceros correr una herramienta que sin las listas del autor no hace nada (895-896). Mejor un hook `pre-push` local en la máquina del autor.

#### 10. Nit: 3b toca `eval_bench.py` sin necesidad
**Alcance:** 1007-1008, 1012-1016.

- `eval_bench.py run` ya pasa al runner todo lo que va después de `--` y lo guarda en la columna `runner_args` (`tools/eval_bench.py:479-483, 369, 388`). El punto 3 de la Fase 3 sobra.
- Mantener `--diarize-precision` después de adoptar fp16 "para poder comparar" es especulativo. Mejor cambiar el valor por defecto y borrar la opción. La fila del bench queda como registro.

#### 11. Nit: 3d se puede recortar, y su prueba está en la fase equivocada
**Alcance:** 405-423, 455-458, 1058.

- Medir también Qwen3 en CPU (408-409, 1058) es trabajo extra para usuarios que todavía no existen.
- La prueba de CPU en la Fase 5 (455-458) bloquea la mezcla que protege la grabación diaria, aunque no tiene nada que ver con ella. Su sitio es la Fase 6, junto a la instalación limpia (hallazgo 5).

#### 12. Nit: la Fase 4 baja al nivel de funciones, y eso se va a quedar viejo
**Alcance:** 437-441, 1064-1081, 1092-1094, 1096-1121.

- **Demasiado detalle.** Hay una tabla de unas 40 funciones privadas, nombres de helpers (`add_*_args`, `prepare_recording(args, cfg)`) y líneas de parches de prueba. Todo eso caduca, porque la Fase 4 va al final, después de los arreglos de `main` (267-270). Basta con la regla: un módulo por tipo de nota, y la fachada guarda la API pública.
- **Seis o siete módulos.** El plan técnico habla de seis (439-441). El detallado añade `architecture.py` (1101).
- **Choca con nombres que ya existen.** `ledger.py` recibe `_update_index` (1106), pero ya existe `jarvis/obsidian/index.py`, y ese paquete hoy se ordena por mecanismo (paths, managed, wikilinks, index), no por tipo de nota. Hay que decir cómo conviven las dos formas.
- **La fachada re-exporta nombres privados.** Eso deja el archivo viejo como la puerta de entrada que verá el lector del CUJ 4. Mejor actualizar los imports de las pruebas.
- **Partir `parse_args()` no la simplifica.** Separarla en cinco funciones (1064-1070) no quita complejidad: son declaraciones lineales de argparse.

#### 13. Nit: el CUJ 4 y G4 prometen más de lo que hace el plan
**Alcance:** 143-145, 248-254.

- El ejemplo del CUJ 4 ("cómo se asignan los nombres a los hablantes") lleva a `voiceid.py` (1.284 líneas), `label_speakers.py` (1.552) y `people.py`. Ninguno de esos se parte.
- "Ningún archivo de Python mezcla varias responsabilidades" (143) promete los diez archivos, pero el plan solo parte dos.

**Propuesta:** estrechar la meta a lo planeado, o elegir un ejemplo de CUJ que la Fase 4 sí sirva.

#### 14. Nit: mover los scripts a `tools/bench/` aporta poco
**Alcance:** 359-367, 909-930.

- `tools/README.md` ya cumple la meta (148-149) por sí solo.
- Mover los scripts obliga a tocar rutas (`ROOT` de `eval_bench.py`, el `sys.path` de `names_check.py`, pruebas).
- El bench sigue entrando en la imagen igual, porque `docker/Dockerfile.server:47` copia `tools` entero.

#### 15. Nit: algunos datos de referencia no se pueden encontrar o no coinciden
- **No existe una fila `1a912c1`** en `docs/bench/results.tsv` (119-120, 296-297, 686-687, 1168-1169). Las cifras de la línea base están en la fila `d1def1a-dirty` (línea 16 del TSV).
- **G2 está definido de dos formas.** En 132-134 se mide sobre la reunión de 39 minutos; en 299-302 y en la Alternativa K (657-664), sobre AMI.
- **El conteo de `tools/` no cuadra.** Hay 18 archivos, no 19 (75).
- **La "congelación del 2026-12-23"** solo aparece en la Alternativa C (573). No se dice si el plan tiene que respetarla.

### Lo que conviene no cambiar
- El rechazo de Rust y de quitar PyTorch está bien medido (61-62, 550-551, 563-565).
- La regla de que solo lo que cambia la salida pasa por el bench (263-266) es correcta.
- 3a mide antes de tocar nada, y 3b ataca el cuello de botella medido (397-399).
- La fachada de `export_obsidian.py` sigue el patrón que ya existe (`jarvis/obsidian/__init__.py`).
- `docker-compose.cpu.yml` con `!reset` y la misma imagen es la solución mínima.

**Lo que no comprobó el revisor:**
- Sin shell, no pudo contar las 483 pruebas ni los 138 commits.
- Tampoco midió el tamaño de anarlog (241 MB, 349.000 líneas) ni probó `docker compose config`. Lo del `~` en `.env` y lo del `env_file` que falta salen de cómo funciona Compose, no de una ejecución.

--------------------------------------------------------------------------------

## Informe 2 — Inventive Catalyst (TRIZ, modo REVIEW)

**Veredicto:** sí hay falsos compromisos. Hay 5 Major y 4 Nit.

### Hallazgo 1 — Major
1. **Severidad:** Major
2. **Alcance:** "Solo hay una GPU y una cola" (113-115), G6 (160-171), Fase 0 (293-295), Fase 5 (450-452) y la vuelta atrás de los requisitos no funcionales (674-678).
3. **Falso compromiso:** el diseño da por hecho que el servidor del worktree y el de main no pueden correr a la vez porque "comparten el puerto 8766 y la cola". Por eso valida pasando el servidor de producción al worktree, con vuelta atrás por imagen. Pero el puerto y la cola son configuración: `JARVIS_PORT` y `JARVIS_QUEUE_DIR` se leen del entorno (`jarvis/remote/settings.py:85-90`, `docker-compose.yml:26-28`). Lo único que de verdad hay solo uno es la GPU, y la cola ya espera cuando está ocupada (`worker.py:120-141`).
   - **La vuelta atrás no recupera los datos.** El servidor del worktree escribe en el mismo vault, en `~/.config/jarvis` (personas, huellas de voz) y en la misma cola (`docker-compose.yml:35-42`), y Syncthing lo copia a todos los equipos (línea 185). Si una nota de persona o el índice se estropean durante las 3 reuniones, `docker compose up -d` no lo arregla.
   - **Ese comando tampoco vuelve a `main-1a912c1`.** `docker-compose.yml:16` fija `image: jarvis-server:latest`. Construir en el worktree sobrescribe esa etiqueta. Y `jarvis-server:tuning` (294-295) no existe si no se cambia el compose, y ese cambio no está en el plan detallado.
4. **Resolución propuesta:** Cheap Dispensables + Segmentation, es decir, un servidor de prueba desechable que corre al lado del de producción.
   - Es un segundo proyecto de compose desde el worktree, con su propio `.env`: otro puerto, un `JARVIS_HOME` y un vault temporales, una copia de `~/.config/jarvis` y los modelos montados en solo lectura.
   - Main sigue grabando y procesando sin pararse.
   - Al servidor de prueba se le reenvían las mismas reuniones reales (el cliente guarda los FLAC 7 días, CLIENTE-SERVIDOR.md:117) y se compara su vault con el real.
   - La imagen toma la etiqueta de una variable, por ejemplo `jarvis-server:${JARVIS_TAG:-latest}`.
5. **Costes que introduce:**
   - Dos colas que miran la GPU por separado pueden ver memoria libre a la vez, y dos Qwen3 de unos 7 GB no caben en 12 GB. Hay que pausar la cola de prueba mientras main trabaja.
   - Si Qwen3 se queda sin memoria, cae a Whisper sin dar error (`run_whisperx.py:394-396`) y la comparación empeora sin causa real. Hay que vigilar el campo `asr` de la salida.
   - Cada resumen del LLM se paga dos veces.
   - La copia de la configuración se queda vieja.
   - No prueba el cliente (ver Hallazgo 4).

### Hallazgo 2 — Major
1. **Severidad:** Major
2. **Alcance:** "Qué se puede medir" (99-103), "El riesgo para el uso diario" (105-112), Non-Goals (180-181), regla 2 (267-270), Alternativa C (577) y Fase 4 (427-444).
3. **Falso compromiso:** el diseño parte de que la exportación no se puede medir y de que las 483 pruebas no cubren una reunión real. De ahí salen dos concesiones. La primera: partir `export_obsidian.py` (2.402 líneas) se valida solo con pruebas sintéticas y 3 reuniones. La segunda: todo se queda en el worktree hasta el final, aceptando que las ramas se separen. Pero en un cambio que no debe alterar la salida, la equivalencia sí se puede medir:
   - Ni `export_obsidian.py` ni `jarvis/obsidian/` leen el reloj (no hay llamadas a now/today).
   - Ya existe una exportación por lotes que puede escribir en otro vault: `export_sessions_to_obsidian(cfg, session_ids, *, sessions_root, vault_override, people_path)` (`export_obsidian.py:2252-2259`).
   - El resumen ya está guardado en cada sesión, así que no hace falta llamar al LLM.
4. **Resolución propuesta:** Preliminary Action, una salida de referencia (golden master).
   - En `1a912c1` se exportan las últimas N sesiones reales a un vault vacío y el resultado se guarda fuera del repo.
   - Después de cada fase que no cambia lo que hace Jarvis (1, 2 y 4) se repite la exportación, y `diff -r` tiene que salir vacío.
   - Con esa red, esas fases pueden mezclarse en main una a una en cuanto pasan, y el worktree queda solo para la Fase 3. La separación de ramas (108-112) deja de ser un coste.
5. **Costes que introduce:**
   - La referencia tiene datos privados: vive fuera del repo y no corre en el CI público.
   - Mide igualdad, no calidad. Cada cambio de salida hecho a propósito obliga a regenerar la referencia y revisar el diff.
   - Un vault vacío no prueba la actualización de notas que ya tienen ediciones tuyas. Para cubrirlo, se parte de una copia del vault real.
   - Mezclar antes hace que main reciba cambios antes, aunque sean más pequeños.

### Hallazgo 3 — Major
1. **Severidad:** Major
2. **Alcance:** "La velocidad" (52-62), 3b (397-399), "Fuera de la fase" (424-425) y la VRAM de D5 (526-527).
3. **Falso compromiso:** el tiempo se trata como una suma de fases en serie (40 + 37 + 11 + 5 ≈ 96 s). La única mejora de GPU que se plantea es la media precisión, que según el propio diseño puede bajar la calidad. Pero las dos fases grandes no dependen una de la otra:
   - Qwen3 corre en un subproceso y el runner lo espera bloqueado (`subprocess.run`, `run_whisperx.py:389`).
   - La diarización solo usa el audio (`run_whisperx.py:646`). Las dos salidas se juntan al final, en `assign_word_speakers` (línea 651).
   - El bench lo confirma: el DER es 0,1350 con todos los ASR de `results.tsv` (large-v3, turbo, Parakeet y Qwen3).
   - Se hacen en serie para caber en GPUs de 8 a 12 GB (`run_whisperx.py:4-6`), y Qwen3 ya usa unos 7 GB con contexto (`PLAN-mejoras-anarlog.md:127`). El choque real es velocidad contra VRAM, no velocidad contra calidad.
4. **Resolución propuesta:** Dynamics.
   - Se lanza Qwen3 con `Popen`, se diariza mientras tanto en el proceso padre, se espera a que termine y se alinea.
   - Solo se solapa si `gpu_free_gb()` (`worker.py:30`) deja sitio para los dos, por ejemplo 10 GB o más. Si no, se sigue en serie como hoy.
   - En el mejor caso, la reunión de 39 minutos pasa de unos 96 s a unos 56 s (5 + max(40, 37) + 11). La ganancia real será menor porque compiten por la GPU, y G2 la mide.
   - No cambia ningún número, así que G1 debería salir igual por construcción, al revés que 3b. Puede entrar como un punto 3e.
5. **Costes que introduce:**
   - El tiempo y el pico de VRAM dependen de la máquina, y hay dos caminos que probar.
   - Con poca memoria, un fallo de Qwen3 cae a Whisper sin avisar (394-396).
   - El umbral `gpu_min_free_gb` (hoy 6 GB) tiene que subir cuando se solapa.
   - La fila del bench tiene que decir en qué modo corrió.
   - En CPU (3d) no conviene solapar: las dos fases pelean por los mismos núcleos.

### Hallazgo 4 — Major
1. **Severidad:** Major
2. **Alcance:** G6 (160-167), CUJ 1 (223-229), Fase 4 de `cli.py` (429-436, 1072-1081), Fase 5 (446-460) y Fase 6, paso 7 (486-491).
3. **Falso compromiso (fallo sin cubrir):** la validación solo cambia el servidor, pero la Fase 4 reescribe el bucle de grabación de `main()` (unas 770 líneas que pasan a `record_session.py`). Es el camino del cliente de cada día: `--record-only` pasa por `main()` y termina en `hand_off` (`jarvis/cli.py:1658-1659` y `2241-2245`).
   - Un trabajo del servidor que falla se puede relanzar. Una grabación perdida, no. El único código que puede perder datos sin remedio es el único que G6 no prueba con reuniones reales.
   - El paso 7 de la Fase 6 borra `assistant-cs`, que es desde donde graban el portátil Linux y el Mac: `~/.local/bin/jarvis-record` apunta ahí (CLIENTE-SERVIDOR.md:80-84 y 103-107). Esos clones además apuntan al repo privado, que queda archivado (486-487). El plan no dice cuándo se cambian los clientes.
4. **Resolución propuesta:** Beforehand Cushioning + Segmentation.
   - (a) G6 añade 3 grabaciones reales hechas con el cliente del worktree. Mientras tanto, una grabación de respaldo sencilla de las mismas fuentes (`pw-record` o `ffmpeg`) corre en paralelo y solo se usa si el cliente nuevo falla.
   - (b) El bucle se parte en dos pasos: primero se mueve el bloque tal cual a una sola función, con un diff de solo movimiento, y después se trocea.
   - (c) Antes del paso 7 se rehacen los clientes desde el repo público y se cambian sus enlaces.
5. **Costes que introduce:**
   - Durante la validación se usa el doble de disco y de CPU.
   - La copia de respaldo no se sube sola: si hace falta, se recupera a mano.
   - En el Mac, solo un proceso puede cambiar la salida a "Jarvis Multi-Output" (CLIENTE-SERVIDOR.md:131), así que el respaldo solo lee.
   - Partir en dos pasos son dos rondas de revisión.

### Hallazgo 5 — Major
1. **Severidad:** Major
2. **Alcance:** D2 (504-509), Alternativa F (603-606), Fase 6, pasos 2, 3 y 5 (465-484), y el escáner `private_scan.py` (752-756).
3. **Falso compromiso:** el riesgo de D2 se da por cubierto con "la búsqueda de variantes y la doble comprobación". Las dos comprobaciones no son independientes:
   - El guardián lee el mismo catálogo que generó los reemplazos y busca palabras enteras con mayúscula (752-756).
   - Una variante que la búsqueda por erratas del paso 2 no encontró pasa también el paso 5. Lo mismo un nombre en minúscula, como un nombre de archivo o un wikilink.
   - La búsqueda por erratas (469-472) alimenta los reemplazos, pero no forma parte de la comprobación final.
   - `--replace-text` solo cambia el contenido de los archivos. No renombra rutas (hace falta `--path-rename` o `--filename-callback`) ni cambia el autor y el correo de cada commit (hace falta `--mailmap`). Eso contradice "el reemplazo de texto lo cubre todo" (476-477).
   - Hay que correr `git log --all --format='%ae%n%ce' | sort -u` y `git log --all --name-only` para ver si algún autor o alguna ruta lleva un dato privado.
4. **Resolución propuesta:** Inversion. La comprobación final usa una lista de lo permitido en vez de una de lo prohibido.
   - Del historial reescrito (contenido, rutas, mensajes y autores) se sacan todas las palabras que parezcan nombres propios y todos los trozos de ruta.
   - Se quitan las del diccionario, los identificadores del código, el elenco inventado y una lista revisada de nombres técnicos.
   - Lo que queda se revisa a mano una vez. Así sale también lo que no está en ningún catálogo.
   - El modo `--history` suma la búsqueda por erratas de `names_check.py`.
5. **Costes que introduce:** la primera lista de restos será larga (librerías, lugares, productos) y llevará unas horas revisarla. La lista de permitidos hay que mantenerla si se vuelve a usar, y si es demasiado generosa da una seguridad falsa.

### Hallazgo 6 — Nit
1. **Severidad:** Nit
2. **Alcance:** el guardián de la Fase 1 (334-337), su prueba (770-772) y la privacidad en los requisitos no funcionales (670-673).
3. **Falso compromiso:** como las listas son privadas, el guardián se salta en el CI público. La protección contra el riesgo principal falta justo donde pasa cada push. Cualquier clon sin las listas se salta la prueba sin avisar: el Mac, el portátil o el clon del repo público de la Fase 6. Una parte ya está resuelta: la salida da el número de regla y nunca la palabra (760-762), así que puede correr en un log público.
4. **Resolución propuesta:** Extraction. Las listas se guardan como secreto de GitHub Actions; el CI las escribe en un archivo temporal y pasa el escáner en cada push de tus ramas. En local, fuera del CI, la prueba avisa si faltan las listas en vez de saltarse en silencio.
5. **Costes que introduce:**
   - Los secretos no llegan a los PR que vienen de forks. Es aceptable, porque un tercero no conoce los nombres.
   - El secreto se queda viejo cada vez que añades a alguien a `people.toml`, y hace falta un script que lo regenere.
   - "La línea" de la línea 760 tiene que ser el número de línea y no su texto. Si no, el log público filtra la palabra.

### Hallazgo 7 — Nit
1. **Severidad:** Nit
2. **Alcance:** G3 (135-138), "Whisper turbo, de reserva" (42) y Fase 3a (392-396).
3. **Falso compromiso:** G3 y 3a cuentan como ventaja que no se descargue Whisper turbo, pero turbo es la reserva de Qwen3.
   - El runner decide si se queda sin red mirando solo los repos de pyannote (`run_whisperx.py:149-152` y `441-445`). Esa decisión vale para todo el proceso, y el subproceso de ASR la hereda (línea 374).
   - En una instalación nueva, desde la segunda reunión y durante 30 días, si Qwen3 falla Whisper no se puede descargar y el trabajo falla en vez de seguir con la reserva.
   - "Descargar solo lo que se usa" y "tener una reserva" chocan, y el diseño no lo dice.
4. **Resolución propuesta:** Dynamics en la decisión de red: `repos_needed` incluye los modelos que esa corrida va a cargar de verdad, también la reserva cuando salta. Otra vía sin descarga: que la reserva sea el mismo Qwen3 con un lote menor o en CPU.
5. **Costes que introduce:** el runner podría salir a la red a mitad de un trabajo, saltándose la política de hoy, y descargar 1,6 GB en ese momento; sin red falla igual. Qwen3 en CPU es lento. Los idiomas que Qwen3 no soporta siguen necesitando Whisper.

### Hallazgo 8 — Nit
1. **Severidad:** Nit
2. **Alcance:** G3 (135), "Docker sin GPU" en 3d (414-418) y Future Improvements (695-696).
3. **Falso compromiso:** G3 dice "solo lo que usa", pero el modo CPU descarga la imagen con CUDA, unos 6 GB que no usa, "para no mantener dos imágenes". Ese coste es menor de lo que se supone: el Dockerfile ya es uno solo, y en macOS el repo ya instala desde `base.in` sin lock, según la plataforma (`requirements/README.md:30-32`).
4. **Resolución propuesta:** Dynamics en el build: un `ARG` en `docker/Dockerfile.server` elige el índice de torch, CUDA o CPU. GPU sigue con `base.lock`, y CPU instala desde `base.in` o desde su propio `cpu.lock`. Lo mínimo sería cambiar G3 a "solo los modelos que usa", que es lo que mide.
5. **Costes que introduce:** la variante CPU pierde la reproducibilidad exacta o suma un segundo lock que regenerar. El CI tiene que construir las dos o la de CPU se rompe sin aviso, el mismo riesgo que ya señalan las líneas 456-458.

### Hallazgo 9 — Nit
1. **Severidad:** Nit
2. **Alcance:** las mediciones base de la Fase 0 (296-302, 717-722) y la Fase 3 (389-390).
3. **Falso compromiso:** G2 se mide "sin nada más en la GPU", pero el servidor de main sigue en marcha y su cola usa la GPU cuando llega una reunión. La fila de 306 s ya salió con ruido por algo parecido. El plan no dice cómo se asegura que la GPU esté libre.
4. **Resolución propuesta:** Intermediary. Se pausa la cola desde el panel mientras corre el bench (CLIENTE-SERVIDOR.md:147), y en la fila se guarda la memoria libre de la GPU al empezar y al terminar.
5. **Costes que introduce:** las reuniones esperan mientras dura el bench. Si se olvida reanudar la cola, las notas se retrasan; conviene que se reanude sola pasado un tiempo.

### Contradicción menor sin patrón TRIZ
G4 dice que hay "una sola fuente" de dependencias (140-141), pero la Fase 2 (348-355, 879-884) deja en `requirements/` cuatro archivos:
- `client.in`, con el que instalan los clientes (CLIENTE-SERVIDOR.md:82 y 105), que repite las dependencias base de `pyproject.toml`.
- `cuda.in`, `cuda.lock` y `whisperx.in`, marcados como obsoletos en `requirements/README.md:12-14`.

### Lo que no es un falso compromiso
- **Rust (Alternativa A):** el tiempo de GPU es el mismo en cualquier lenguaje. Es un límite real.
- **Quitar PyTorch (Alternativa B):** se aplaza con una prueba barata (3c), bien acotada.
- **Worktree frente a freeze (Alternativa C):** decisión razonable. El Hallazgo 2 permite bajar su coste.
- **D1 y D3:** sus pros y contras son reales y están declarados.

### Qué no comprobó el revisor
- No corrió git, así que las rutas y los autores del historial (Hallazgo 5) quedan como órdenes por correr.
- No midió la VRAM ni la ganancia de solapar las fases (Hallazgo 3).
- Que la exportación sea determinista solo lo comprobó buscando llamadas al reloj.

**Riesgo:** los Hallazgos 1 y 4 son los que pueden romper la grabación diaria o el vault durante la validación.
