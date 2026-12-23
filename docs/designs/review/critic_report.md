> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Etapa 7 — Revisión crítica (diseño, estructura y estilo), ronda 1

*   **Documento:** `docs/designs/PLAN-optimizar-y-publicar.md`.
*   **Alcance:** la parte de diseño (FeatureRange), líneas 1 a 702.
*   **Fecha:** 2026-12-22.
*   **Revisores:** los tres trabajaron en contextos limpios.

    | Revisor | Estándar |
    |---|---|
    | `egm-design` | `feature-spec-standard` |
    | `egm-structural` | `feature-spec-standard` |
    | `egm-style` | ninguno |

*   **Contexto que recibieron:** el mismo de la etapa 5.
    *   `docs/adr/PLAN-mejoras-anarlog.md`
    *   `docs/bench/results.tsv`
    *   `docs/CLIENTE-SERVIDOR.md`
    *   `jarvis/cli.py`
    *   `jarvis/export_obsidian.py`
    *   `tools/run_whisperx.py`
    *   `docker-compose.yml`
    *   La copia parcial de anarlog.
*   **Estado de los revisores:** los tres terminaron (`completed`).
*   **Lo que comprobó el orquestador:**
    *   **El orden de arranque.** `jarvis/remote/server.py` llama a `start_worker()` antes de `serve()`, y `store.recover_running()` devuelve a la cola los trabajos en curso. Así que un segundo contenedor puede devolver a la cola el trabajo del primero antes de fallar al abrir el puerto (B2 de diseño).
    *   **La caché de Hugging Face.** `tools/run_whisperx.py:157` y `:179` construyen la ruta con `Path.home()/.cache/huggingface` y no miran `HF_HOME` (M7 de diseño).

| Revisor | 🔴 Blocker | 🟡 Major | 🟢 Nit |
|---|---|---|---|
| `egm-design` | 2 | 16 | 7 |
| `egm-structural` | 0 | 8 | 12 |
| `egm-style` | 2 | 16 | 21 |

Identificadores de los hallazgos: `design-1-*`, `structural-1-*` y `style-1-*`.

--------------------------------------------------------------------------------

## Informe 1 — Design critic (`egm-design`)

**Veredicto: no aprobar todavía.** Hay 2 bloqueantes, los dos sobre la vuelta atrás durante la validación. El estándar de feature spec se cumple en problema, metas, no-metas, plan y alternativas. Falla en dos puntos: no hay una sección de riesgos y límites, y los rechazos de alternativas se atribuyen al autor sin enlazar nada.

### 🔴 Bloqueantes

**B1. Los datos reales no tienen copia de seguridad, y no se compara la salida antes de validar.**
*Líneas: 105–108, 160–171, 263–266, 446–454, 670–678.*
- **Qué pasa.** En la Fase 5, el servidor del worktree escribe sobre los datos reales:
  - el vault;
  - las sesiones y los `speakers.toml`;
  - `~/.config/jarvis` (voces, `people.toml`).

  `export_obsidian.py` reescribe las notas en su sitio. Tiene 9 llamadas a `write_text` y ninguna hace copia (`jarvis/export_obsidian.py:985–2175`). Syncthing sincroniza en los dos sentidos (línea 185), así que un error se copia a todos los equipos. La "Vuelta atrás" (674–678) solo cubre la imagen y git, no los datos.
- **Contradicción interna.** La regla 1 (265–266) dice que para mover código "basta con las pruebas y con ruff". Pero las líneas 105–108 reconocen que las pruebas no cubren una reunión real y que un cambio de estructura grande puede romperla sin que ninguna falle. Eso es justo lo que hace la Fase 4 con los seis tipos de nota. Tres reuniones reales (línea 166) no recorren los seis tipos.
- **Qué hacer.**
  1. Antes del paso 3 de la Fase 5, hacer una copia del vault, de las sesiones, de `~/.config/jarvis` y de la base de la cola. Escribir cómo se restaura en la "Vuelta atrás".
  2. Añadir una prueba de salida idéntica: exportar N sesiones existentes a un vault temporal, una vez con `main` y otra con el worktree, y exigir `diff -r` vacío. Es barato, cubre los seis tipos de nota y es la prueba real de que la Fase 4 "no cambia lo que hace".

**B2. La vuelta atrás con "un `docker compose up -d`" no funciona como se describe, y puede dejar dos servidores sobre la misma cola.**
*Líneas: 113–115, 169–170, 292–295, 450–452, 674–675.*
- **El nombre de la imagen.** `docker-compose.yml:16` fija `image: jarvis-server:latest`. Construir en el worktree sobrescribe `latest`, así que un `up -d` desde `main` arranca la imagen del worktree. Para tener `jarvis-server:tuning` hay que cambiar el compose, y ese cambio acabaría mezclado en `main`.
- **Los dos proyectos de compose.** Cada directorio es un proyecto de compose distinto, así que `up -d` en uno no para el otro.
- **El orden de arranque del servidor.** `jarvis-server` arranca el worker antes de intentar abrir el puerto (`jarvis/remote/server.py:782–783`). Al arrancar el worker se llama a `recover_running()` (`jarvis/remote/store.py:334–344`), que devuelve a la cola todos los trabajos en curso. Consecuencias del segundo contenedor:
  - devuelve a la cola el trabajo que el primero está procesando;
  - puede tomar un trabajo antes de fallar en el puerto 8766;
  - con `restart: unless-stopped`, repite todo esto en bucle.
- **El problema de fondo.** La línea 115 dice que los dos servidores no pueden convivir, pero nada lo impide.
- **Qué hacer.**
  1. Parametrizar la etiqueta: `image: jarvis-server:${JARVIS_IMAGE_TAG:-latest}`.
  2. Escribir el cambio de servidor como "`docker compose down` en el otro directorio, y después `up -d`".
  3. Que el servidor tome un candado exclusivo (`flock`) sobre el directorio de la cola antes de `recover_running()`, para que dos servidores nunca la compartan.

### 🟡 Mayores

**M1. La fila de línea base citada no existe, y la justificación del margen está mal.**
*Líneas: 119–131, 170–171, 296–297, 686–687.*
- **La fila.** `docs/bench/results.tsv` no tiene ninguna fila de `1a912c1`. Las cifras de G1 (18,25 / 19,23 / 13,50 / 10,10) son las de la fila 16, `d1def1a-dirty`, medida con cambios sin commit. La Fase 0 repite la medida de velocidad, pero no la de calidad.
- **El margen.** "Cuatro veces la diferencia entre dos corridas iguales (0,03–0,05)" no se sostiene:
  - La única pareja con diferencia es la de las filas 12 y 16, y son entornos distintos (un venv aparte frente al venv principal con torch 2.8).
  - Las repeticiones idénticas (filas 3 y 9, 4 y 11, 8 y 10) dan 0,00 de diferencia.
- **La base se mueve.** Los arreglos de `main` que se traen antes de cada validación (170–171) cambian la línea base.
- **Qué hacer.**
  1. Repetir también la medida de calidad en `1a912c1` limpio y guardar la fila con ese identificador.
  2. En cada validación, comparar contra el bench de la base común con `main`.

**M2. El umbral del 5 % de G2 es menor que la variación medida entre corridas, y no está claro de qué "total" se habla.**
*Líneas: 52–62, 132–134, 296–302, 424–425, 657–664.*
- **El ruido.** La misma configuración dio turbo 223 s frente a 197 s (filas 4 y 11, un 12 %) y Parakeet 241 frente a 249 (un 3 %). Una sola corrida no distingue un 5 %.
- **Qué reunión.** G2 habla de la reunión de 39 minutos, pero la Fase 0 y la Alternativa K dicen que G2 se mide en AMI.
- **Qué total.** No se aclara si es la fase de GPU (96 s) o el CUJ 1 completo (voiceid, LLM y exportación).
- **La tabla.** Las fases suman 93 s, no 96.
- **Qué hacer.**
  1. Definir el total como `runner_s` sobre las 4 reuniones de AMI.
  2. Usar al menos 3 corridas con la GPU libre y quedarse con la mediana. Otra opción: juzgar cada fase con los tiempos que `run_whisperx.py` ya registra (`t_whisper`, `t_align`, `t_d`).

**M3. Faltan alternativas de velocidad; el único cambio real de velocidad es la media precisión.**
*Líneas: 61–62, 397–399, 424–425, 535–665.*
- **Diarizar en paralelo.** `tools/run_whisperx.py` ejecuta en serie la transcripción, la alineación y la diarización (aprox. líneas 560–640). La diarización solo necesita el audio: el DER es 0,1350 en todas las filas, sea cual sea el ASR. Correrla en paralelo con la transcripción y la alineación ahorraría hasta ~37 s de 96 (~38 %), sin cambiar ninguna cifra, así que cumple G1 por construcción. Hay que comprobar la VRAM: Qwen3 llega a ~7,6 GB según `jarvis/remote/settings.py:31–34`, más pyannote, en 12 GB.
- **La carga de modelos.** `t_d` incluye construir el pipeline de pyannote. Cada trabajo es un subproceso que vuelve a cargar los modelos (`jarvis/diarize_whisperx.py:331`). El desglose no separa la carga de la inferencia, así que los "5 s de librerías" se quedan cortos como costo fijo.
- **El tamaño de lote** de los embeddings es otra palanca que no cambia la calidad y conviene mirar antes que la media precisión.
- **Qué hacer:** añadir estas opciones como alternativas con números, o como un punto 3e. Si no se hacen, explicar por qué.

**M4. El inventario de dependencias está mal, y G4 tal como está escrita rompería la construcción.**
*Líneas: 72–74, 139–141, 348–355.*
- **En la raíz hay 5 archivos, no 4:** `requirements.txt`, `-cuda`, `-whisperx`, `-dev` y `uv.lock`.
- **`requirements/` tiene cinco archivos que el plan no menciona:**
  - `client.in`
  - `cuda.in`
  - `cuda.lock`
  - `whisperx.in`
  - `overrides.txt`
- **Lo que se rompería si se borran "las listas sueltas":**
  - `overrides.txt` lo necesita `docker/Dockerfile.server:31–33`.
  - `client.in` es la instalación del cliente que documenta `docs/CLIENTE-SERVIDOR.md:82` y `:105`.
- **`pyproject.toml`:**
  - Ya tiene el extra `dev` (líneas 46–49), así que no es "nuevo".
  - El extra `server` (34–45) repite lo de `base.in` y le falta `qwen-asr`, el ASR por defecto. Ya hay dos fuentes del servidor y no coinciden.
  - El extra `mac` no se menciona.
- **Qué hacer.** Escribir una tabla con cada archivo y su destino (se queda, se borra o se fusiona). Mantener `overrides.txt`. Decidir qué pasa con el extra `server`.

**M5. El CUJ 2 no puede pasar con el docker-compose actual, y el cambio a `~` de la Fase 1 lo rompe.**
*Líneas: 94–95, 158–159, 231–239, 310.*
- **El `docker-compose.yml` depende de la máquina del autor:**
  - `env_file` es obligatorio en `~/.config/environment.d/jarvis.conf` (32–33), y compose falla si no existe.
  - Monta el socket de Tailscale (43). Sin Tailscale, Docker crea un directorio en esa ruta del host.
  - `TZ=America/Bogota` (26) y `/mnt/media/Jarvis_Audio` (42) vienen por defecto.
- **El servidor solo escucha en Tailscale y en 127.0.0.1** (`settings.py:25`; `server.py:6–12`). Un cliente remoto necesita Tailscale, y eso no figura como requisito.
- **`JARVIS_HOME=~` en `.env.example`** (línea 310): compose no expande `~` en las rutas del contenedor ni en `HOME`. Además, el compose depende de que las rutas sean absolutas e iguales dentro y fuera del contenedor (`docker-compose.yml:8–10`).
- **Falta mencionar** el NVIDIA Container Toolkit y que `!reset` pide Compose 2.24 o posterior.
- **Qué hacer.** Añadir una tarea "compose portable":
  - `env_file` con `required: false`;
  - Tailscale en un archivo aparte que se añade solo si se usa;
  - marcadores `/home/<usuario>` o `${HOME}`;
  - Tailscale como requisito documentado para el cliente remoto.

**M6. Ninguna fase comprueba el criterio de instalación nueva de G5.**
*Líneas: 158–159, 231–239, 446–460.*
- **La Fase 5** corre todo en la máquina del autor, con las cachés llenas.
- **Ya existe una base para esta prueba:** `docker/Dockerfile.test-cpu`, `Dockerfile.test-gpu` y `test-reproducibility.sh`. Prueban la vía nativa `scripts/setup.sh`, y el plan no dice si esa vía sigue soportada.
- **El "audio de ejemplo publicable"** no dice de dónde sale ni con qué licencia. Un trozo de AMI es CC BY 4.0 y pide atribución. Una grabación propia pide el permiso de quienes hablan.
- **Qué hacer.** Añadir un paso en la Fase 5: seguir solo el README en un contenedor o una VM limpia, con un HOME nuevo. Decidir qué pasa con `setup.sh` y decir de dónde sale la muestra.

**M7. El método de 3a no aísla las cachés.**
*Líneas: 135–138, 392–396.*
- **Ruta fija de Hugging Face.** `run_whisperx.py:155–159` y `:176–185` construyen la ruta de la caché con `Path.home()/.cache/huggingface`, sin mirar `HF_HOME`. `~/.cache/jarvis/hf_last_check.json` (línea 138) decide si se trabaja sin conexión. Consecuencia: con un `HF_HOME` temporal y la caché real llena, el runner fuerza `HF_HUB_OFFLINE=1` (419–445), y pyannote falla o la medida sale mal.
- **Lo que no pasa por Hugging Face:** el wav2vec2 en inglés se descarga con torchaudio a `TORCH_HOME` (compose, líneas 30 y 40), y el tokenizador nltk está dentro de la imagen.
- **Un bug para el CUJ 2:** la ruta fija también afecta a cualquiera que configure `HF_HOME`.
- **Qué hacer:** medir con un HOME nuevo (o un contenedor con volúmenes vacíos), contar las cachés de HF y de torch, y usar las constantes de `huggingface_hub` en lugar de la ruta fija.

**M8. El requisito de VRAM de D5 no está medido y choca con el umbral de la cola.**
*Líneas: 113–115, 525–527.*
- **Las cifras:**
  - D5 pide 8 GB de VRAM libres.
  - `settings.py:31–34` dice que Qwen3 llega a ~7,6 GB y que la cola espera solo si quedan menos de 6 GB.
  - `docs/adr/PLAN-mejoras-anarlog.md:127` habla de ~7 GB con contexto.
- **El problema:** ninguna fase mide el mínimo, y una tarjeta de 8 GB nunca tiene 8 GB libres.
- **Qué hacer:** medir el pico de cada fase en la Fase 0 y alinear `gpu_min_free_gb` con lo que diga el README.

**M9. El inventario de datos personales está incompleto.**
*Líneas: 84–91, 153–155, 306–325, 381–383, 470.*
- **Categorías que faltan:**
  - el contenido de las reuniones: nombres de workstreams y hubs, proyectos, títulos de reuniones y fragmentos de transcripción en fixtures y docs;
  - nombres de máquina;
  - el usuario de GitHub y el bundle id (CLIENTE-SERVIDOR.md:80, 103, 126).
- **Carpetas que faltan.** La Fase 1 limpia `docs/adr/` y `docs/adr/review/`, pero no:
  - `docs/designs/` ni `docs/designs/review/`, que ya existen (`comprehension_report.md`, `zoom_out_report.md`);
  - `arquitectura-cliente-servidor.html/.json`.
- **El propio diseño filtra datos.** Este documento se queda público (381–383), y la línea 470 pone como ejemplo una errata de un nombre real que aparece en 17 archivos. El guardián compara nombres exactos, así que no la detectaría.
- **Qué hacer:** que el guardián cargue también los nombres de los hubs del vault, como ya hace con las personas; añadir `docs/designs/` a la limpieza; cambiar el ejemplo de la línea 470 por uno inventado.

**M10. El guardián protege poco.**
*Líneas: 326–337, 482–484, 672.*
- **Se salta en silencio:** nunca corre en el CI, ni en el Mac o el portátil si allí faltan las listas.
- **No ve variantes:** busca nombres exactos, sin erratas ni apodos (solo la Fase 6 usa la comparación por erratas).
- **Da falsos positivos:** los nombres cortos coinciden con partes de palabras comunes.
- **Se llama de dos formas:** "una prueba nueva" (326) y `tools/private_scan.py` (672). Además, un pytest no puede revisar "todo el historial" (482).
- **Qué hacer:** un solo script con dos modos (árbol de archivos e historial), que busque palabras completas. Que corra como hook pre-push y que falle, en vez de saltarse, cuando falten las listas en las máquinas del autor.

**M11. La reescritura del historial solo busca lo que falta, no lo que sobra.**
*Líneas: 465–484, 504–509, 596–606.*
- **Falsos positivos.** `--replace-text` reemplaza subcadenas literales. Un nombre corto dentro de una palabra se cambia en los 138 commits, también en el código.
- **Una comprobación barata.** El HEAD ya queda limpio tras la Fase 1, así que el árbol del HEAD reescrito tiene que ser idéntico al original. Exigir `git diff <HEAD viejo> <HEAD nuevo>` vacío y correr las pruebas sobre el HEAD reescrito.
- **Los metadatos de los commits.** `--replace-text` no toca el autor ni el correo de cada commit. Si G5 incluye ese correo, hace falta `--mailmap`. Hay que aclararlo.
- **Qué ramas se publican.** filter-repo reescribe todas las referencias. `commit-map` no traduce los identificadores `-dirty`.

**M12. La Fase 6 rompe las máquinas del CUJ 1, y no hay plan de migración.**
*Líneas: 485–491.*
- **El Mac y el portátil** graban desde clones llamados `assistant-cs`. El enlace `~/.local/bin/jarvis-record` y el agente de cliente apuntan dentro de esos clones (CLIENTE-SERVIDOR.md:80–85, 103–107, 120–123).
- **El servidor** arranca `docker compose` desde `~/python/assistant`, con un `.env` que no está en git.
- **El skill externo** `organize-vault` llama scripts de `tools/` por su ruta (362–364).
- **Qué hacer:** una lista de pasos por máquina: clonar el repo nuevo en la misma ruta, copiar `.env`, reconstruir y probar una grabación antes de borrar el clon viejo.

**M13. La clave de Hugging Face se revoca al final, sin motivo.**
*Líneas: 84–87, 151–152, 287, 464.*
- **Qué pasa.** La clave no se usa (línea 86), así que revocarla no cuesta nada. Cualquier retraso (el viaje, la congelación, un fallo en la Fase 5) alarga la exposición.
- **Qué hacer:** pasarla a la Fase 0 y comprobar si todavía es válida.

**M14. Las alternativas se rechazan "por el autor" sin enlace, y dos solo por preferencia.**
*Líneas: 550, 563, 575, 584, 593, 603, 615, 631, 645, 653, 662.*
- **Lo que dice el estándar:** prohíbe atribuir un rechazo a un mantenedor sin enlazar su issue, discusión o PR. Las 11 alternativas dicen "Rechazado por el autor".
- **Dos rechazos sin compromiso técnico.**
  - F (603): solo dice que el autor prefiere conservar la historia.
  - G (615–617): repite la decisión en vez de justificarla.
- **F merece números.** Elimina por completo el riesgo que el propio documento llama principal (línea 670). Su costo hay que ponerlo frente a lo que exige reescribir: los pasos 2–7 de la Fase 6 y volver a clonar en todas las máquinas.
- **Qué hacer:** quitar la atribución o enlazar la decisión, y dar el compromiso concreto en F y G.

**M15. No se evalúa mezclar fase por fase.**
*Líneas: 160–171, 258–288, 567–577.*
- **Qué pasa.** Las fases 1 a 4 se mezclan de una vez. Las fases 1 y 2 no cambian el comportamiento; mezclarlas antes reduciría la separación entre ramas, que es el riesgo que la regla 2 intenta controlar.
- **El tiempo.** No hay estimación de cuánto vive el worktree, y la congelación y el viaje (573–574) sugieren semanas.
- **Qué hacer:** evaluar la mezcla por fase como alternativa, o explicar por qué no, y dar una duración estimada.

**M16. Falta la sección de riesgos y límites, y no se habla de seguridad.**
*Líneas: 668–678. Lo exige el apartado "Risks & Limits" del estándar.*
- **Qué hay hoy.** Los requisitos no funcionales solo cubren la privacidad y la vuelta atrás.
- **Qué falta: la seguridad de un servidor que van a instalar terceros.**
  - el modelo actual es de un solo usuario dentro de Tailscale (`server.py:6–12`), con HTTP sin cifrar y un token;
  - el contenedor recibe el socket de Tailscale;
  - no se dice qué pasa si alguien configura `JARVIS_BIND=0.0.0.0`;
  - no hay un SECURITY.md;
  - el CI corre en cada push a cualquier rama y en los PR de forks (`.github/workflows/tests.yml:8–11`).
- **Qué hacer:** una sección con los modos de fallo (B1, B2, M11, M12), un modelo de amenazas breve y los límites de disco, VRAM y RAM.

### 🟢 Menores

- **N1 (22–23, 135–138, 553–565, 695–696).** El Overview promete "que ocupe menos", pero ninguna fase reduce el tamaño: G3 solo mide y evita descargas que no se usan. Conviene decirlo tal cual.
- **N2 (537–551).** El rechazo de Rust solo habla del tiempo, pero su ventaja era el tamaño (241 MB, una cifra sin fuente). El argumento correcto es que el tamaño está en los modelos y en las librerías de GPU, que una app en Rust también necesitaría.
- **N3 (52–59, 75, 437, 443–444, 555).** Varias cifras no coinciden con el repo:
  - `tools/` tiene 18 archivos, no 19.
  - `export_obsidian.py` tiene 48 funciones de primer nivel, no 52.
  - 22 archivos lo citan, no 18.
  - La tabla de fases suma 93 s, no 96.
  - Sin PyTorch, el entorno quedaría en unos 4 GB (7,6 − 6,3 + 2,7), no en 2,7.
- **N4 (238, 414–418, 455–458).** La prueba en CPU puede acabar usando la GPU. `Dockerfile.server:18–19` fija `NVIDIA_VISIBLE_DEVICES=all`, y si el runtime nvidia es el que usa Docker por defecto, la GPU sigue visible. Además, el modo CPU necesita cambiar `asr` y `device` en la configuración, no solo el archivo de compose. Conviene comprobar en los logs que corre en CPU.
- **N5 (119–131).** G1 no incluye voiceid, aunque el CUJ 1 depende de él para poner nombres. `tools/eval_voiceid_loo.py` ya existe (97/97) y añadirlo no cuesta nada.
- **N6 (215–217, 340–344).** La pregunta abierta sobre licencias no tiene responsable ni dice qué pasa si una licencia lo prohíbe. También falta la atribución de AMI (CC BY 4.0).
- **N7 (70–71, 211, 319, 537, 573–574).** Hay contexto que un lector nuevo no tiene:
  - el texto habla al autor en segunda persona ("tus máquinas");
  - anarlog aparece sin presentarlo;
  - no se explican la congelación del 2026-12-23 ni el viaje;
  - no se enlaza Scriba;
  - `pyproject.toml:8` también dice "with Whisper";
  - `pyproject.toml` declara `requires-python >=3.10`, pero se usa la 3.13.

**Lo que no pudo comprobar el revisor:**
- Sin shell, no verificó las 483 pruebas, los 9 avisos de ruff, los 138 commits, la clave en el historial ni que el historial no tenga binarios.
- Tampoco leyó la parte de implementación (703 en adelante).

**Según el revisor, el riesgo más urgente** es seguir la vuelta atrás tal como está escrita (B2): un `docker compose up -d` desde el otro directorio deja dos servidores sobre la misma cola.

--------------------------------------------------------------------------------

## Informe 2 — Structural (`egm-structural`)

**Veredicto:** no hay bloqueantes, pero el documento no cumple el estándar del todo. Hay 8 hallazgos 🟡 Major y 12 🟢 Nit. El revisor leyó completos la persona, el estándar y el rango 1-702. Contrastó las cifras con `results.tsv`, `PLAN-mejoras-anarlog.md`, `CLIENTE-SERVIDOR.md`, `docker-compose.yml` y el árbol del repo.

### Mapa de estructura comparado con el estándar

| Pide el estándar | En el documento | Estado |
|---|---|---|
| Problem Statement | `## The Problem` (32) | Está |
| Goals & Non-Goals | `## Goals` (117), `## Non-Goals` (173) | Está |
| Proposed Architecture | `## Technical Plan (Architecture)` (256) | Parcial: es un plan por fases, sin el estado final |
| Alternatives Considered | `## Alternatives Considered` (535), 11 alternativas | Está, pero incumple la regla de atribución |
| Risks & Mitigations | No hay sección | Falta: los riesgos están repartidos |

La jerarquía H1, H2, H3 no se salta niveles. El bloque de código de 272-288 está cerrado. Las tablas están bien formadas.

### 🟡 Major

**M1. No hay sección de riesgos y mitigaciones (líneas 105-115, 421-423, 506-509, 521-524, 668-678).**
- El estándar ("Risks & Limits") pide modos de fallo, seguridad y límites de escala, cada uno con su mitigación.
- Aquí los riesgos están sueltos en El problema, 3d, D2, D4 y en dos puntos de los requisitos no funcionales (Privacidad y Vuelta atrás).
- Faltan del todo tres cosas:
  - Los límites de escala: una sola GPU y una sola cola.
  - La seguridad para quien instale desde GitHub (CUJ 2). El servidor abre el puerto 8766 y usa `JARVIS_TOKEN` según `docs/CLIENTE-SERVIDOR.md`, pero el diseño no dice cómo se le explica eso a un tercero.
  - Qué pasa si una licencia de la Pregunta abierta 2 (215-217) no permite el uso.
- En el diagrama, la rama "falla" (284-285) termina en "volver a la imagen de main". No dice cómo se reintenta.
- Por qué importa: quien llega sin contexto no encuentra en un solo sitio qué puede salir mal ni qué se hace en cada caso.

**M2. Los rechazos se atribuyen "al autor" sin enlace (550, 563, 575, 584, 593, 603, 615, 631, 645, 653, 662).**
- La regla de alternativas prohíbe atribuir un rechazo a un mantenedor sin enlazar un issue, una discusión o un PR. Las 11 alternativas dicen "Rechazado por el autor".
- La J (653) y la K (662) remiten a aprobaciones ("al aprobar las metas", "al aprobar el plan") que no constan en ningún sitio. Además, el estado del documento es `Proposed` (línea 4), lo que contradice esa aprobación.
- La alternativa C (573-574) se apoya en "el freeze del 2026-12-23" y "el viaje" sin explicarlos. El contexto está en `docs/adr/ADR-001-cliente-servidor.md` (línea 6), que no se enlaza.
- Las cifras de la alternativa A (241 MB en 540, 349.000 líneas en 548) no aparecen en `PLAN-mejoras-anarlog.md`, que es la fuente citada en 684.
- Arreglo: quitar la atribución o enlazar el registro de la decisión, y dejar solo el motivo técnico.

**M3. El plan técnico no describe la arquitectura final (256-492).**
- El estándar pide la disposición de los componentes. El documento da la secuencia de fases, pero no un árbol del repo y de los módulos al terminar.
- Los cambios de estructura están repartidos en varias líneas: `examples/omarchy/` (316), `examples/` (319), `tools/bench/` (365), `docs/ARCHITECTURE.md` (375), `docker-compose.cpu.yml` (416) y `jarvis/obsidian/*` (439-441).
- Ejemplo de ambigüedad: `jarvis/obsidian/` ya tiene un `index.py`, y la línea 441 manda "decisiones e índice" a un `ledger.py` nuevo. No se dice cómo conviven los dos.

**M4. "Decisiones del autor" repite las alternativas y ya no coincide con ellas (493-533 frente a 579-646).**
- D1 a D5 vuelven a escribir los rechazos de las alternativas D a I, y las copias ya se separaron:
  - La línea 497-498 dice que los scripts y docs personales "Están en `examples/`".
  - La Fase 1 dice otra cosa: `scripts/` se queda donde está (313), `CLIENTE-SERVIDOR.md` se queda en `docs/` (322) y `docs/adr/` también se queda (324).
- La línea 495 afirma que cada decisión aparece en la fase que afecta. D4 no aparece en ninguna fase.
- D1, D3, D5 y D2 se usan en 311, 377, 405 y 473, antes de definirse en 493.
- Arreglo: dejar el porqué solo en Alternativas y que D1-D5 remitan a ellas.

**M5. Los criterios de medida no coinciden entre sí (132-134, 246, 299-302, 389-390, 392-423, 662-664).**
- G2 toma como referencia la reunión propia de 39 min y unos 96 s (132-134). La Fase 0 (299-302) y la alternativa K (662-664) dicen que G2 se mide en las 4 reuniones de AMI, y que la reunión propia solo confirma.
- La Fase 3 (389-390) y el CUJ 3 (246) exigen que cada cambio cumpla G1 y G2. No encaja con tres de los puntos:
  - 3a es una medición, no una fila del bench.
  - 3c es "solo medir".
  - 3d (modo CPU) no puede ahorrar un 5 % por definición.
- La regla 1 (263-266) solo aplica G2 cuando el cambio busca velocidad, y es la que encaja.

**M6. Los criterios de cierre y el alcance no coinciden (143-145, 164-167, 283, 429-444, 455-458).**
- G6 pone tres condiciones para mezclar (164-167), y el diagrama (283) repite esas tres. La Fase 5 añade una cuarta: el paso 5 del modo CPU (455-458).
- G4 dice que ningún archivo mezcla responsabilidades, con una guía de unas 800 líneas (143-145). La Fase 4 solo parte 2 de los 10 archivos que pasan de 800 líneas. `label_speakers.py` (1.552) y `voiceid.py` (1.284) se quedan como están.
- El CUJ 4 usa justo el caso de asignar nombres a los hablantes, que probablemente vive en `label_speakers.py`. Esto no lo verificó en el código.

**M7. Las referencias a commits están rotas hoy y se romperán al reescribir el historial (119, 261, 294, 296-299, 451, 674, 686-687; 85).**
- La fila "de `1a912c1`" no existe en `docs/bench/results.tsv`. Los valores de G1 (18,25 / 19,23 / 13,50 / 10,10) y los 306 s están en la fila etiquetada `d1def1a-dirty` (línea 16 del TSV).
- La Fase 6, paso 4 (478-481), solo traduce identificadores en `results.tsv` y `docs/adr/`. Este documento está en `docs/designs/` y se publica (381-383), así que `1a912c1`, `6ce1f5e`, `f1a27f2` y la etiqueta `main-1a912c1` quedarán apuntando a commits que ya no existen.

**M8. Falta el audio de ejemplo publicable (159, 236).**
- G5 y el CUJ 2 dependen de ese audio. Ninguna fase lo elige, lo crea ni le busca licencia, y el contenido del README nuevo (371-372) tampoco lo menciona.
- El revisor buscó "ejemplo" en todo el archivo, y solo aparece en esas dos líneas.

### 🟢 Nit

**N1. Jerarquía (682, 691).** "Additional Resources" y "Future Improvements" son H3 colocados después del H2 "Non-Functional Requirements". En el índice quedan como si fueran requisitos no funcionales. Deberían ser H2.

**N2. Mezcla de idiomas en la estructura (4, 9-668).**
- Los H2 están en inglés y los H3 en español.
- Las etiquetas Pros, Cons, Reason for Rejection y Given/When/Then están en inglés, igual que `Estado: Proposed`.
- D3 (510-511) dice que los diseños se quedan en español.

**N3. Separadores irregulares (7, 666, 680, 701).** Hay `---` alrededor de los requisitos no funcionales, pero ninguno entre las demás secciones H2.

**N4. Pseudotítulos en El problema (34, 52, 64, 82, 97, 105).** Son negritas, no títulos, así que no se pueden enlazar. Unos terminan en "." y otros en ":". Además, los Non-Goals no están numerados mientras que las Goals sí.

**N5. Cifras que no cuadran.**
- La tabla de velocidad suma 93 s, no 96 (52-59).
- "Cuatro archivos más en la raíz" y "siete listas" (72-74): en la raíz hay cinco (`requirements.txt`, `-cuda`, `-whisperx`, `-dev`, `uv.lock`), y la Fase 2 borra los cinco (352-355).
- "`tools/` tiene 19 scripts" (75): hay 18.
- "Una sola fuente" nombra tres archivos (140-141).
- "Al menos 40" (131) no dice de cuántos ni de dónde sale. Está en `PLAN-mejoras-anarlog.md`, línea 127.
- La tabla de 199-205 no tiene fila de total; suma 2,69.

**N6. Rutas que cambian a mitad del plan.**
- `tools/names_check.py` (471) y `eval_bench.py` (411) pasan a `tools/bench/` en la Fase 2 (365), pero la Fase 6 y 3d los siguen citando en su ruta antigua.
- El guardián es "una prueba nueva" en la Fase 1 (326) y `tools/private_scan.py` en los requisitos no funcionales (672). Tampoco está en la clasificación de `tools/` (360-367).

**N7. No queda claro si Parakeet sigue.** Según 36-37 se quitó, pero `asr_parakeet.py` sigue en la lista de lo que usa Jarvis (361), y 209 y 401 también lo dan por usado.

**N8. CUJ 2 (233-239).**
- El Given exige una GPU, pero el Then cubre también el caso sin GPU.
- G5 (158-159) solo habla de GPU.
- Arreglo: hacer un CUJ aparte para el modo CPU o ampliar el Given.

**N9. Preguntas abiertas y alternativas.**
- "¿Se mide una vía con ONNX?" (194) ya tiene respuesta en 3c (400-404).
- La pregunta de licencias (215-217) no remite a la Fase 1 (343-344), que es donde se resuelve.
- La imagen solo para CPU se rechaza en 3d (416-418) y aparece en Future Improvements (695-696), pero no está en Alternatives Considered.

**N10. Formato.**
- Las líneas 412 y 495 se pasan del ancho de 80 caracteres. El corte de 300-302 queda irregular.
- Pros y Cons van en una línea en D, E, J y K (581-583, 589-592, 650-652, 659-661), y como lista en las demás alternativas.

**N11. Enlaces.**
- Additional Resources (684-689) y todas las rutas van como código, no como enlaces relativos, y los commits no están enlazados.
- Los H3 "Fase 0 — Punto de partida" y siguientes (290-462) se repiten en el plan detallado (709 en adelante). GitHub genera anclas duplicadas para esos títulos.

**N12. (Fuera del foco estructural.)** G5 (153-155) no dice qué es "el correo". `--replace-text` y `--replace-message` (474) no tocan el autor ni el correo de los commits, que es el correo personal del autor en los 138. Hay que decir si eso es aceptable.

**Lo que no verificó el revisor:**
- Los tamaños de los modelos y del entorno, las 483 pruebas y los 9 avisos de ruff.
- Las cifras de anarlog contra el clon, ni en qué módulo se asignan los nombres a los hablantes.
- Los informes de `docs/designs/review/`, porque no estaban en el contexto.

**Según el revisor, el riesgo** es que, si M7 no se arregla, el documento publicado citará una línea base y unos commits que nadie podrá encontrar.

--------------------------------------------------------------------------------

## Informe 3 — Style (`egm-style`)

El revisor leyó la persona y las líneas 1–702 del documento. No recibió ningún estándar de estilo, así que auditó solo con los vectores de la persona. Contrastó las cifras con `docs/bench/results.tsv`, `docs/adr/PLAN-mejoras-anarlog.md`, `docs/CLIENTE-SERVIDOR.md`, `jarvis/cli.py`, `jarvis/export_obsidian.py`, `tools/run_whisperx.py` y `docker-compose.yml`.

**Veredicto: hay que corregir antes de aprobar. Encontró 2 bloqueantes, 15 mayores y 21 menores.**

### 🔴 Bloqueantes

**B1. G2 no dice sobre qué se mide la velocidad (líneas 132–134 contra 299–302 y 662–664).**
- **Discrepancia:** G2 toma como referencia "la reunión de referencia (39 min, ~96 s)" y exige ahorrar "el 5 % del tiempo total". La Fase 0 dice lo contrario: "G2 se mide ahí", es decir, en las 4 reuniones de AMI, y la reunión de 39 min "solo para confirmar". La Alternativa K repite la versión de la Fase 0.
- **Por qué importa:** es un criterio de aceptación. Quien aplique G2 no sabe qué cifra decide.
- **Corrección:** reescribir G2 con el dato de AMI ("tiempo total del bench en las 4 reuniones de AMI; la reunión propia solo confirma"). La reunión de 39 min recibe un solo nombre en todo el documento. Hoy aparece como "reunión de referencia" (133) y como "reunión propia de 39 minutos" (301, 663).

**B2. La regla "se queda solo si cumple G1 y G2" no se puede aplicar a la Fase 3 (líneas 246, 389–390, frente a 263–266 y 392–423).**
- **Discrepancia:** la regla 1 (263–266) pide G2 solo "si busca velocidad". El CUJ 3 (246) y la cabecera de la Fase 3 (389–390) piden G1 y G2 a todo cambio. Ningún punto de la Fase 3 puede cumplir esa regla:
  - 3a mide descargas. No tiene tiempo ni fila del bench, aunque la línea 389 diga "cada punto… con su fila".
  - 3c es "solo medir".
  - 3d es más lento por definición. Además usa Whisper turbo, con WER 23,18 % (línea 412), frente a una línea base G1 de 18,25 %.
- **Por qué importa:** leída al pie de la letra, la regla obliga a descartar el modo CPU decidido en D5.
- **Corrección (CALIBRATE):** usar en 246 y 389–390 la misma fórmula que en la regla 1. Para 3d, nombrar su referencia de calidad, que es la fila de Whisper turbo en GPU.

### 🟡 Mayores

**M1. La fila de línea base "1a912c1" no existe (líneas 119, 296–297, 686–687). CALIBRATE.**
- `results.tsv` no tiene ninguna fila con el commit `1a912c1`.
- Los valores citados (WER 0,1825, cWER 0,1923, DER 0,1350, WDER 0,1010, 306 s) están en la fila `d1def1a-dirty`, la línea 16 del TSV.
- Hay que citar el identificador real, o explicar en una frase cómo se relaciona con `1a912c1`.

**M2. Dos listas distintas de criterios para mezclar (líneas 164–167 contra 448–460).**
- G6 tiene tres criterios. La Fase 5 añade un cuarto: el paso 5, una reunión de AMI en modo CPU (455–458).
- La línea 169 dice "mientras se valida, la imagen… se guarda", pero la Fase 0 (293–295) la etiqueta al empezar.
- Las dos listas tienen que coincidir. Lo más simple es que G6 remita a la Fase 5.

**M3. La vuelta atrás "con un `docker compose up -d`" no cuadra con el `docker-compose.yml` actual (líneas 169–171, 450–452, 674–676). CALIBRATE.**
- `docker-compose.yml` fija `image: jarvis-server:latest` junto a `build:`. Las etiquetas `jarvis-server:main-1a912c1` y `jarvis-server:tuning` (293–295) no aparecen en ningún sitio del compose.
- Por eso `docker compose up -d` solo no vuelve a la imagen de `main`.
- Hay que escribir el comando real, por ejemplo reetiquetar a `latest` o leer la imagen de una variable, y escribirlo una sola vez.

**M4. Las cuentas de dependencias no cuadran y "una sola fuente" se contradice (líneas 72–74, 140–141, 348–355).**
- **El recuento:** la línea 72 dice "siete listas": `pyproject.toml`, `base.in` y `base.lock`, más "cuatro archivos más en la raíz". La Fase 2 conserva 3 y borra 5 (`requirements.txt`, `requirements-cuda.txt`, `requirements-whisperx.txt`, `uv.lock`, `requirements-dev.txt`). Eso suma 8.
- **La justificación:** la línea 74 solo justifica que sobran dos de esos cinco.
- **El título:** "Una sola fuente" nombra tres archivos en dos sitios. Además, el extra `server` de `pyproject.toml` (349) y `base.in` (351) parecen describir las dependencias del servidor dos veces.
- **Corrección:** corregir el recuento y describirlo tal cual. Por ejemplo: "dos fuentes, `pyproject.toml` para el cliente y `dev`, y `requirements/` para el servidor".

**M5. "El guardián" tiene tres descripciones incompatibles (líneas 326–337, 482–484, 672).**
- **Tres formas:** la línea 326 lo presenta como "una prueba nueva" que busca en los archivos del repo. La línea 482 lo pasa "sobre todo el historial reescrito", algo que una prueba sobre el árbol de trabajo no hace. Su nombre, `tools/private_scan.py`, aparece por primera vez en la sección de requisitos no funcionales (672).
- **Alcance:** sus listas (329–332) cubren nombres, empresa, correo e IP, pero no las "rutas personales" que exige G5 (153–154).
- **Corrección:** presentarlo una vez en la Fase 1, con su nombre de archivo, cómo se ejecuta y qué recorre (árbol, historial o ambos).

**M6. Se afirma una cobertura que el plan no da (líneas 334–335, 476–477, 507–509, 604–606, 670–673). CALIBRATE.**
- **La "doble comprobación":** gitleaks busca secretos, no nombres. Para los nombres solo hay una comprobación, el guardián. Además, la línea 672 cuenta gitleaks y la "doble comprobación" por separado.
- **"Lo cubre todo" (476–477):** `--replace-text` y `--replace-message` no cambian el autor ni el correo de los metadatos de cada commit, ni los nombres de archivo. G5 (153–154) exige que el historial no tenga el correo.
- **Corrección:** cambiar "cubre" por "reduce" y listar lo que queda fuera: los metadatos de autor (necesitan `--mailmap` o similar) y las rutas de archivo.

**M7. Cada decisión aparece tres veces, y ya hay diferencias entre las copias (líneas 493–533, 579–646, frente a las fases).**
- D1–D5 están en su fase, en "Decisiones del autor" y en las Alternativas D–I.
- Ya divergen. D1 (498) dice "Están en `examples/`, con las rutas como variables". La Fase 1 (313–321) dice que `scripts/` se queda donde está, que solo el atajo de Hyprland y dos docs pasan a `examples/`, y que las rutas se escriben con `~` y marcadores.
- La sección de requisitos no funcionales "Vuelta atrás" (674–678) repite G6 y la Fase 5.
- **Corrección:** dejar cada decisión en un solo sitio y enlazarla desde los demás.

**M8. "Todo lo público va en inglés" choca con sus excepciones (líneas 377, 381–385, 510–511, 615–617). CALIBRATE.**
- Los ADR, los planes, los informes y este diseño se quedan en español dentro de un repo público. Aquí "público" significa a la vez "lo que hay en el repo" y "la documentación para usuarios".
- La regla de `CONTRIBUTING.md`, "docs and comments in English" (384–385), contradice esas mismas excepciones.
- **Corrección:** decir qué cubre exactamente, por ejemplo: "README, `docs/` de uso, código y comentarios en inglés; los documentos de diseño históricos, en español".

**M9. Una palabra para varios conceptos.**
- **"prueba"** significa tres cosas:
  - la suite de tests (106, 142, 164, 448);
  - el guardián (326);
  - el experimento 3c (522, 564, 693).
- **"traducir"** significa cambiar de idioma (379) y también reasignar identificadores de commit (478).
- **Corrección:** usar "pruebas" solo para los tests, "medición 3c" para el experimento y "Actualizar los identificadores de commit" en la línea 478.

**M10. 3c dice resolver una pregunta que no puede resolver (líneas 194, 207–212, 400–404, 522, 565, 693). CALIBRATE.**
- La línea 402–403 dice que el resultado de 3c "responde la pregunta abierta 'Sin PyTorch'". Pero esa pregunta exige tres conversiones que cumplan G1 (207–212), y 3c mide solo Qwen3, y solo WER y tiempo (402).
- La pregunta abierta, "¿se mide una vía con ONNX Runtime?" (194), ya está decidida por 3c: sí, y solo Qwen3. Hay que reformularla.
- El criterio de éxito cambia de forma: "si sale bien" (404, 522) y "si cumple G1" (565, 693). Hay que usar siempre "si cumple G1".

**M11. Una cifra asignada a lo que no es (línea 555 frente a 34 y 196–197).**
- La Alternativa B dice "el entorno baja de 6,3 a unos 2,7 GB". El entorno ocupa 7,6 GB (34). Los 6,3 GB son solo torch, CUDA y triton (196).
- Bajo el título "Cuánto ahorra" (195–197), el texto da lo que queda (2,7 GB), no lo que se ahorra (unos 3,6 GB).

**M12. Umbrales que no se pueden medir (líneas 408–409, 424–425, 455–456). CALIBRATE.**
- "si da un tiempo aceptable" (408–409). La línea 421–422 ya da un umbral medible que se puede reutilizar: una hora de reunión en menos de una hora.
- "en un tiempo parecido al que da el README" (456) necesita una tolerancia.
- "si 3b y 3c no dan nada y el cambio es pequeño" (425):
  - 3c no puede dar ninguna ganancia de velocidad en esta tarea, porque es solo medir.
  - "pequeño" no está definido.
  - Además, 5 s de 96 s son el 5,2 %: quitar toda la carga de librerías apenas llega al umbral de G2.

**M13. G4 promete más de lo que el plan hace (líneas 139–145, 66–69, 250–254, 429–444). CALIBRATE.**
- "Ningún archivo de Python mezcla varias responsabilidades" no se puede comprobar.
- El plan solo parte 2 de los 10 archivos de más de 800 líneas. `label_speakers.py` (1.552) y `voiceid.py` (1.284) quedan sin tocar.
- El CUJ 4 pone como ejemplo cómo se asignan nombres a los hablantes, que por el nombre del archivo parece vivir en `label_speakers.py`. Ninguna fase lo parte.
- **Corrección:** limitar G4 a los archivos que el plan sí parte.

**M14. Referencias que un lector nuevo no entiende (líneas 95, 183, 187, 363–364, 537, 573–574, 697).**
- "Todo vive dentro de la app" (183).
- "No se vacía la papelera sola" (187).
- "El freeze del 2026-12-23… después del viaje" (573–574). Además "obligaba" está en pasado para una fecha futura.
- "anarlog" no se presenta antes del título de la Alternativa A (537).
- "el skill `organize-vault`" (363–364), "workstream" (697) y "Omarchy" (95).
- **Corrección:** una oración de contexto para cada una, o un enlace.

**M15. El propio documento contiene lo que G5 prohíbe (líneas 91, 310, 468, 470, 486, frente a 153–155 y 381–383).**
- Se queda en el repo (381–383), y contiene:
  - `/home/<usuario>` (91, 310, 468);
  - una variante del nombre de un colega (470);
  - `<owner>/jarvis` (486).
- **Corrección:** usar marcadores, o decir explícitamente que la Fase 6 también reescribe este archivo.

**M16. Nadie produce el "audio de ejemplo publicable" (líneas 158–159, 236).**
- G5 y el CUJ 2 dependen de él.
- Ninguna fase dice de dónde sale, con qué licencia, ni qué significa aquí "publicable".

### 🟢 Menores

- **N1 (52–59, 175–176, 542–544).** La tabla de velocidad suma 93 s, no ~96 s. Por eso "el resto es GPU" exagera. Falta una fila "Otros, ~3 s". Además, el argumento de los "5 s de ~96 s" se repite tres veces (61–62, 175, 542).
- **N2 (129–131). CALIBRATE.**
  - 0,2 entre 0,03 da unas 7 veces, no "unas cuatro".
  - Las filas 12 y 16 del TSV no son "dos corridas iguales": una es un entorno aparte y la otra el entorno principal con torch 2.8.
  - "al menos 40" no dice de qué. Según `PLAN-mejoras-anarlog.md:127` son "40 nombres de personas presentes en las 3 sesiones", frente a 33 de turbo.
- **N3 (437). CALIBRATE.** `export_obsidian.py` tiene 48 `def`, contando las anidadas, no 52.
- **N4 (394). CALIBRATE.** "Whisper turbo solo se carga si Qwen3 falla" es incompleto. `run_whisperx.py:343` también manda a Whisper cualquier idioma que Qwen3 no soporta. Esto afecta a G3.
- **N5 (526–527). CALIBRATE.**
  - "Al menos 8 GB de VRAM libres" aparece bajo "lo medido", pero el documento no muestra la medición. La única cifra disponible es "unos 7 GB con contexto" (`PLAN-mejoras-anarlog.md:127`).
  - Ese requisito tampoco aparece en G5 ni en el CUJ 2.
- **N6 (531–532, 643–644). CALIBRATE.** "CTranslate2 no usa su GPU" solo vale para Whisper, que es la reserva. El ASR por defecto es Qwen3, que corre sobre transformers y torch.
- **N7 (539–540, 548–551). CALIBRATE.**
  - 241 MB, 349.000 y 35.000 líneas no salen en `PLAN-mejoras-anarlog.md`, que es la fuente citada en 684–685.
  - El rechazo solo habla de velocidad, aunque la ventaja que cita es el tamaño.
- **N8 (519–520, 627). CALIBRATE.** "Un set público es habla leída" generaliza. Hay que nombrar el conjunto de datos que se evaluó.
- **N9. Juicios subjetivos y relleno.**
  - "creció rápido y cuesta leerlo" (64).
  - "demasiado largos" (66, 70): las cifras bastan.
  - "lo más simple y seguro" (598).
  - "que es lo que diferencia a Jarvis" (546–547).
  - "números reales" (406).
  - "No compite con el modo GPU" (405).
  - "El costo oculto" (213).
  - "con el primer cambio hecho con prisa" (513–514) es especulativo: DROP.
- **N10 (319).** "tus máquinas" está en segunda persona. El resto del documento habla de "el autor" (464, 487, 550…).
- **N11. Coloquialismos y palabras ambiguas.**
  - "choca" por conflicto de merge (267–269).
  - "pintan" por generar (437).
  - "foto" por instantánea (598).
  - "queda privado como archivo" (486): ¿archivado o fichero?
  - "Cuándo se cae" (421): ¿falla o se degrada?
  - "Hoy funciona:" (12) y "Lo de hoy es el punto de partida" (28).
- **N12. Variantes del mismo término.**
  - "modo cliente" (18), "agente de cliente" (223) y "el script" (226).
  - "elenco inventado" (307, 325), "nombres inventados" (155) y "equivalente inventado" (468).
- **N13 (47–50).**
  - "Los tres modelos": la tabla tiene cuatro, así que hay que decir cuáles.
  - "hechas por la comunidad y no oficiales" dice lo mismo dos veces.
  - "A todo esto se suma…" no aporta información: DROP, porque G3 ya lo cubre.
- **N14 (77–78).** `JARVIS_ROADMAP.md` aparece en "Archivos que sobran", pero la Fase 2 lo mueve (357–358), no lo borra.
- **N15 (365, 411, 471).** Tras mover el bench a `tools/bench/`, el texto sigue citando `tools/names_check.py`, y `eval_bench.py` aparece sin ruta.
- **N16 (550–663).**
  - "Rechazado por el autor" se repite en las 11 alternativas. Basta decirlo una vez al principio de la sección.
  - La desventaja de la Alternativa F, "el repo privado tiene que quedarse privado para siempre" (602), también vale para D2 (485–487), así que no distingue entre opciones.
- **N17 (412, 495).** Estas dos líneas pasan del ancho de 80 columnas del resto del documento.
- **N18 (36–37).** "quitar Parakeet" choca con 209, 361 y 401, donde Parakeet sigue como opción con su propio entorno. Mejor: "quitar Parakeet de la imagen".
- **N19 (135–137). CALIBRATE.** El título de G3, "descarga solo lo que usa", promete más que el cuerpo, que habla solo de modelos. torch con CUDA se descarga entero.
- **N20 (178–179).** "solo se mira si cumple G1" es circular, porque hay que mirarlo para saber si cumple. Mejor: "Probar un modelo más pequeño es otra tarea".
- **N21 (142 frente a 368–369).** G4 dice que `ruff` "lo corren las pruebas", pero la Fase 2 dice que lo corre el CI. Hay que elegir uno.

**Lo que no revisó:** las líneas 703 en adelante y el clon de anarlog. Tampoco verificó `gpu_free_gb()` (419–420), porque no estaba en el contexto.

**Un riesgo que no es de estilo:** `docker-compose.yml` monta el socket de Tailscale, usa la red del host ligada a la IP de Tailscale y trae por defecto `TZ=America/Bogota` y `/mnt/media`. Ni el CUJ 2 (233–234) ni la Fase 1 lo tienen en cuenta.
