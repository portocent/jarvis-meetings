> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

Status: resolved

# Goldfish Annotated Review Report

**Resolución (2026-12-22):**

*   **Decisiones del autor:** 1 = B (un servidor de prueba al lado del de producción), 2 = A (se queda el correo de autor de los commits) y 3 = A (se mezcla todo una vez, al final).
*   **Qué se aplicó:** los 29 temas PROPOSE FIX, con esas opciones. R15a (CONTEST) y R33 (DECLINE) no cambian nada.
*   **Cómo:** la parte de diseño se reescribió de una vez. Pasa de 702 a 935 líneas, y el plan detallado empieza ahora en la línea 936.
*   **Un ajuste sobre la Decisión 1 B:** las notas del vault de prueba no se pueden comparar con `diff -r` contra las del vault real, porque el resumen del LLM cambia en cada corrida. La Fase 5 compara la transcripción y los hablantes, y el resumen se revisa a mano.
*   **Lo que queda para la etapa 9:** el plan detallado (936 en adelante) no se tocó. Todavía tiene la variante del nombre de un colega y `/home/<usuario>` (líneas 970-971), y no recoge el servidor de prueba, 3e ni la tabla de dependencias.

**Target:** `docs/designs/PLAN-optimizar-y-publicar.md` (líneas 1–702, FeatureRange)
**Fuente:** `critic_report.md`, etapa 7, ronda 1. Los 84 hallazgos de `egm-design`, `egm-structural` y `egm-style` se agrupan en 33 temas (R1–R33). La tabla del final dice en qué tema está cada hallazgo.

| Categoría | Temas |
|---|---|
| PROPOSE FIX | 29 (3 necesitan una decisión tuya antes de aplicarse) |
| CONTEST | 1 |
| DECLINE | 3 |
| ESCALATE | 0 |

Este informe solo cambia las líneas 1–702. El plan detallado (703 en adelante) se alinea con estos cambios en la etapa 9.

--------------------------------------------------------------------------------

## Decisiones que te tocan

Hay tres temas que no aplico hasta que elijas. Cada uno tiene opciones con el mismo nivel de detalle. No hay ninguna marcada por defecto.

### Decisión 1 — Cómo se valida con reuniones reales (R1 y R2)

Los dos bloqueantes de arquitectura vienen de lo mismo: en la Fase 5, el servidor de producción pasa a correr desde el worktree.

*   **A. Se cambia el servidor de producción, con copia y un solo proyecto de compose.**
    *   **Cómo funciona:**
        *   En la Fase 0, `main` recibe dos líneas en `docker-compose.yml`: un nombre de proyecto fijo, `name: jarvis`, e `image: jarvis-server:${JARVIS_IMAGE_TAG:-latest}`.
        *   El worktree tiene una copia del `.env` con `JARVIS_IMAGE_TAG=tuning`.
        *   Las dos carpetas pasan a ser el mismo proyecto de compose. Un `docker compose up -d` en cualquiera de ellas reemplaza el único contenedor, así que nunca corren dos servidores a la vez.
        *   Volver atrás es `docker compose up -d` en `~/python/assistant`.
        *   Antes de cambiar, se copian el vault, las sesiones, `~/.config/jarvis` y la cola a `~/jarvis-backup-<fecha>/`.
    *   **Qué cuesta:** cambiar dos líneas de configuración en `main` y hacer una copia por cada validación.
    *   **Cuándo falla:** si un fallo daña una sesión o un `speakers.toml`, volver a la copia pierde lo que hayas editado a mano después de hacerla. Syncthing copia las notas malas a todas las máquinas hasta que restauras.
*   **B. Un servidor de prueba al lado del de producción, con copias de los datos.**
    *   **Cómo funciona:**
        *   El worktree levanta su propio proyecto de compose con otro puerto (8767) y otro `JARVIS_HOME` (`~/jarvis-test/`). Ese HOME guarda copias de `~/.config/jarvis`, con `vault_path` apuntando a una copia del vault.
        *   Las cachés de modelos se copian con enlaces duros (`cp -al`), así que no ocupan más disco.
        *   Se le mandan reuniones reales que ya están grabadas. Además, el PC graba una reunión nueva con `jarvis-record` desde el worktree, apuntando al puerto 8767.
        *   Se comparan con `diff -r` las notas del vault de prueba con las del vault real.
        *   Producción no se toca, así que no hace falta volver atrás.
    *   **Qué cuesta:** preparar el HOME de prueba. `docker-compose.yml` necesita que `JARVIS_QUEUE_DIR` se pueda cambiar por variable; hoy está fija a `${JARVIS_HOME}/Jarvis_Queue`.
    *   **Cuándo falla:**
        *   Los dos servidores comparten la GPU. Si los dos miran la VRAM libre en el mismo momento, los dos empiezan y uno puede quedarse sin memoria. La espera de la cola (`gpu_min_free_gb`) lo evita casi siempre, pero no siempre.
        *   Esta prueba no comprueba que el servidor del worktree funcione con la configuración real de producción, solo con una copia.

Con las dos opciones, la Fase 4 suma la prueba de salida idéntica: se exportan N sesiones a un vault temporal, una vez con `main` y otra con el worktree, y `diff -r` tiene que salir vacío.

### Decisión 2 — El correo de autor de los commits públicos (R12)

`--replace-text` y `--replace-message` no cambian el autor ni el correo de cada commit. Hoy los 138 commits llevan tu correo personal, y G5 dice que el historial no puede tenerlo.

*   **A. Se queda el correo actual.** G5 lo dice como excepción: "salvo el correo de autor de los commits". Cuesta un renglón. A cambio, el correo queda público y lo recogen los bots que buscan correos.
*   **B. Se cambia con `--mailmap` a la dirección noreply de GitHub** (`<id>+<usuario>@users.noreply.github.com`). Cuesta un archivo de una línea en la Fase 6. Tendrías que usar esa misma dirección en los commits nuevos, porque si no el correo vuelve a aparecer.

### Decisión 3 — Mezclar todo al final o por fases (R19)

*   **A. Se mezcla todo una sola vez, al final (como está).** `main` no cambia hasta la validación. A cambio, las ramas se separan durante todo el trabajo.
*   **B. Las Fases 1 y 2 se mezclan antes, y las Fases 3 y 4 siguen en el worktree.** Las Fases 1 y 2 no cambian la salida. Se mezclan cuando pasan las pruebas, ruff y la prueba de salida idéntica, y conviene hacerlo después del viaje.
    *   **Qué gana:** menos separación entre ramas, y un repo listo para publicar antes.
    *   **Cuándo falla:** si un archivo movido rompe algo que las pruebas no ven. Por ejemplo, una ruta de `tools/` que usa un skill de fuera del repo.

--------------------------------------------------------------------------------

## Prioritized Findings & AI Suggestions

### [R1] [`egm-design`] - Severity: Blocker
*   **Affected Scope:** [Lines 105-108](../PLAN-optimizar-y-publicar.md#L105-L108), [160-171](../PLAN-optimizar-y-publicar.md#L160-L171), [263-266](../PLAN-optimizar-y-publicar.md#L263-L266), [446-454](../PLAN-optimizar-y-publicar.md#L446-L454), [670-678](../PLAN-optimizar-y-publicar.md#L670-L678) (G6, Fase 5, Non-Functional Requirements)
*   **Discrepancy Description:** el servidor del worktree escribe sobre los datos reales (vault, sesiones, `~/.config/jarvis`) y Syncthing copia los fallos a todas las máquinas. La vuelta atrás solo recupera la imagen y git, no los datos. La regla 1 da por bueno el movimiento de código solo con las pruebas, aunque las líneas 105-108 reconocen que las pruebas no cubren una reunión real.
*   **Rationale:** un error en la Fase 4 puede dañar notas reales sin que falle ninguna prueba.
*   ***AI Suggestion:*** PROPOSE FIX (depende de la Decisión 1)
*   ***Justification:*** el hallazgo es cierto. `export_obsidian.py` reescribe las notas en su sitio. Hay una parte que no se sostiene: una reunión real sí toca casi todos los tipos de nota (reunión, personas, día, temas, proyecto, decisiones). Pero eso no cambia el problema, que es que no hay copia. La prueba de salida idéntica es barata, porque `export_sessions_to_obsidian` ya acepta otro vault. Además resuelve el hallazgo 2 del Inventive Catalyst en la etapa 5.
*   ***Proposed Edit:***
    *   Location: Regla 1 (263-266).
    *   Change: sustituir "para eso basta con las pruebas y con `ruff`" por "para eso bastan las pruebas, `ruff` y, si toca la exportación, la prueba de salida idéntica: N sesiones exportadas con `main` y con el worktree a dos vaults temporales, con `diff -r` vacío".
    *   Location: Fase 4, al final.
    *   Change: añadir "*   **Salida idéntica.** Antes y después de partir `export_obsidian.py`, se exportan las mismas 20 sesiones a un vault temporal con `main` y con el worktree. `diff -r` tiene que salir vacío. Si una nota lleva la fecha de exportación, ese campo se quita antes de comparar."
    *   Location: Fase 5, paso 3, y G6 (169-171).
    *   Change: el texto de la opción elegida en la Decisión 1. Con A: "Antes de cambiar el servidor se copian el vault, las sesiones, `~/.config/jarvis` y la cola a `~/jarvis-backup-<fecha>/`. Para restaurar: se para el servidor y se copian de vuelta." Con B: el servidor de prueba de la Decisión 1.

### [R2] [`egm-design`, `egm-style`] - Severity: Blocker
*   **Affected Scope:** [Lines 113-115](../PLAN-optimizar-y-publicar.md#L113-L115), [169-170](../PLAN-optimizar-y-publicar.md#L169-L170), [292-295](../PLAN-optimizar-y-publicar.md#L292-L295), [450-452](../PLAN-optimizar-y-publicar.md#L450-L452), [674-675](../PLAN-optimizar-y-publicar.md#L674-L675)
*   **Discrepancy Description:** `docker-compose.yml:16` fija `image: jarvis-server:latest`, así que construir en el worktree sobrescribe la imagen de `main`. Además, cada carpeta es un proyecto de compose distinto: un `up -d` en una no para la otra. `server.py` arranca el worker (`recover_running()`) antes de abrir el puerto, así que un segundo contenedor devuelve a la cola el trabajo del primero y, con `restart: unless-stopped`, lo repite en bucle.
*   **Rationale:** si se sigue la vuelta atrás tal como está escrita, quedan dos servidores sobre la misma cola.
*   ***AI Suggestion:*** PROPOSE FIX (depende de la Decisión 1)
*   ***Justification:*** lo comprobé en `jarvis/remote/server.py:782-783` y `store.py:334-344`. No hace falta un `flock`: con la opción A, un nombre de proyecto fijo hace que las dos carpetas sean el mismo proyecto; con la opción B, los dos servidores usan puertos y colas distintos.
*   ***Proposed Edit:***
    *   Location: "Solo hay una GPU y una cola" (113-115).
    *   Change: "No pueden correr los dos sobre la misma cola: el segundo devolvería a la cola el trabajo del primero al arrancar (`recover_running()`)." Después, la solución de la opción elegida.
    *   Location: Fase 0, "La imagen de vuelta atrás" (293-295).
    *   Change, con A: "*   **Un solo proyecto de compose.** `docker-compose.yml` gana `name: jarvis` e `image: jarvis-server:${JARVIS_IMAGE_TAG:-latest}`. Es el único cambio que entra en `main` en la Fase 0. El worktree lleva una copia del `.env` con `JARVIS_IMAGE_TAG=tuning`. `main` sigue con `latest`." Con B: "*   **El servidor de prueba.** `docker-compose.yml` lee `JARVIS_QUEUE_DIR` de una variable. El worktree tiene su `.env` con `JARVIS_PORT=8767` y `JARVIS_HOME=~/jarvis-test` (ruta absoluta), donde van las copias de la Decisión 1."
    *   Location: Fase 5, paso 3, y la vuelta atrás de los requisitos no funcionales (674-675).
    *   Change, con A: "Se vuelve con `docker compose up -d` en `~/python/assistant`." Con B: se quita el paso de volver atrás.
    *   Location: la etiqueta `main-1a912c1` (294, 451, 674).
    *   Change: se quita; `main` se queda con `latest`.

### [R3] [`egm-style`, `egm-design`] - Severity: Blocker
*   **Affected Scope:** [Lines 52-62](../PLAN-optimizar-y-publicar.md#L52-L62), [132-134](../PLAN-optimizar-y-publicar.md#L132-L134), [296-302](../PLAN-optimizar-y-publicar.md#L296-L302), [662-664](../PLAN-optimizar-y-publicar.md#L662-L664) (G2, Fase 0, Alternativa K)
*   **Discrepancy Description:** G2 mide sobre la reunión de 39 minutos, y la Fase 0 y la Alternativa K miden sobre AMI. No se dice qué "total" se cuenta. El umbral del 5 % es menor que la variación entre corridas: turbo dio 223 s y 197 s con la misma configuración (filas 4 y 11), un 12 %.
*   **Rationale:** es un criterio de aceptación, y hoy no permite decidir.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobé las cifras en `results.tsv`. Coincide con M1 y N5 de la etapa 6 y con el hallazgo 9 del Inventive Catalyst (pausar la cola).
*   ***Proposed Edit:***
    *   Location: G2 (132-134).
    *   Change: "*   **G2 — Velocidad medida, no supuesta.** La velocidad es el tiempo del runner (`runner_s`) del bench en las 4 reuniones de AMI. Se corre tres veces, con la cola del servidor en pausa, y se toma la mediana. Un cambio de velocidad se queda si la mediana baja al menos un 5 %, si esa bajada es mayor que la diferencia entre su corrida más rápida y la más lenta, y si cumple G1. La reunión propia de 39 minutos se mide aparte para confirmar. No decide nada y no se publica."
    *   Location: Fase 0, "Las mediciones base" (296-302).
    *   Change: "*   **Las mediciones base.** Se corre el bench tres veces en `1a912c1`, con la cola en pausa (panel, **Cola**) y nada más en la GPU. Cada corrida guarda su fila con la etiqueta `1a912c1`. De ahí salen la calidad base de G1 y la mediana de tiempo de G2. Cada fila apunta también el tiempo de cada fase (`t_whisper`, `t_align`, diarización), separando cuánto tarda en cargar el modelo y cuánto en procesar, y el pico de VRAM y de RAM de cada fase. La reunión propia de 39 minutos se mide aparte y no se publica."
    *   Location: La velocidad (52).
    *   Change: "Una reunión propia de 39 minutos tarda unos 96 s:". Usar el nombre "la reunión propia de 39 minutos" en todo el documento.

### [R4] [`egm-style`, `egm-structural`] - Severity: Blocker
*   **Affected Scope:** [Line 246](../PLAN-optimizar-y-publicar.md#L246), [389-390](../PLAN-optimizar-y-publicar.md#L389-L390), [392-423](../PLAN-optimizar-y-publicar.md#L392-L423) (CUJ 3, Fase 3)
*   **Discrepancy Description:** el CUJ 3 y la cabecera de la Fase 3 piden G1 y G2 a todo cambio. Ni 3a ni 3c ni 3d pueden cumplirlo: 3a y 3c solo miden, y 3d es más lento por definición y usa Whisper turbo (WER 23,18 %) frente a la línea base de Qwen3 (18,25 %).
*   **Rationale:** leída al pie de la letra, la regla descarta el modo CPU que se decidió en D5.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** la regla 1 (263-266) ya tiene la fórmula buena. Solo falta copiarla.
*   ***Proposed Edit:***
    *   Location: CUJ 3, Then (246).
    *   Change: "El cambio se queda solo si cumple G1 y, si busca velocidad, también G2."
    *   Location: cabecera de la Fase 3 (389-390).
    *   Change: "Cada punto es un cambio aparte. Los que cambian la salida tienen su fila en `docs/bench/results.tsv` y siguen la regla 1: cumplen G1 y, si buscan velocidad, G2. 3a y 3c solo miden. 3d tiene su propia referencia de calidad."
    *   Location: 3d, "Qué se mide" (410-413).
    *   Change: añadir "Su referencia de calidad es la fila de Whisper turbo en GPU (`fad176d-dirty`, WER 23,18 %), no la línea base de G1: el modo CPU no puede empeorar más de 0,2 puntos frente a esa fila."

### [R5] [`egm-design`, `egm-style`, `egm-structural`] - Severity: Major
*   **Affected Scope:** [Lines 119-131](../PLAN-optimizar-y-publicar.md#L119-L131), [296-297](../PLAN-optimizar-y-publicar.md#L296-L297), [686-687](../PLAN-optimizar-y-publicar.md#L686-L687) (G1, Fase 0, Additional Resources)
*   **Discrepancy Description:**
    *   **La fila no existe.** `results.tsv` no tiene ninguna fila de `1a912c1`. Las cifras citadas son las de la fila `d1def1a-dirty`, que se midió con cambios sin commit.
    *   **El margen se justifica mal.** Las repeticiones con el mismo entorno dan exactamente 0,00 de diferencia. La diferencia de 0,03–0,05 sale de dos entornos distintos.
    *   **"Al menos 40" no tiene referencia.**
*   **Rationale:** el documento cita una línea base y un margen que nadie puede comprobar.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:* comprobé que las filas 3 y 9, 4 y 11, y 8 y 10 tienen la misma calidad, y que las 12 y 16 se diferencian en 0,0003 de WER y 0,0005 de WDER. Coincide con M13 de la etapa 6 y con el hallazgo 15 de Zoom Out.
*   ***Proposed Edit:***
    *   Location: G1 (119-120).
    *   Change: "Se compara con la línea base que la Fase 0 mide en `1a912c1`. Hasta entonces, la fila más cercana es `d1def1a-dirty`, con la misma configuración (Qwen3 en el entorno principal):"
    *   Location: G1 (129-131).
    *   Change:
        > Ninguna métrica puede empeorar más de 0,2 puntos.
        >
        > El bench repetido con el mismo entorno da las mismas cifras: lo muestran las filas 3 y 9, 4 y 11, y 8 y 10 de `results.tsv`. Cambiar de entorno movió 0,03–0,05 puntos: es la diferencia entre las filas 12 y 16, que usan otro venv y torch 2.8. El margen de 0,2 deja sitio a cambios de librerías como ese.
        >
        > En el chequeo de nombres (`tools/names_check.py`, 3 sesiones propias), Qwen3 con contexto encuentra hoy 40 nombres de las personas presentes, y turbo encuentra 33. Tiene que seguir encontrando al menos 40.
        >
        > Si un arreglo que se trae de `main` cambia la transcripción, la línea base se vuelve a medir.
    *   Location: Additional Resources (686-687).
    *   Change: "con la línea base (las filas `1a912c1` que añade la Fase 0)".

### [R6] [`egm-design`, `egm-style`, `egm-structural`] - Severity: Major
*   **Affected Scope:** [Lines 72-74](../PLAN-optimizar-y-publicar.md#L72-L74), [139-141](../PLAN-optimizar-y-publicar.md#L139-L141), [348-355](../PLAN-optimizar-y-publicar.md#L348-L355)
*   **Discrepancy Description:**
    *   **El recuento.** En la raíz hay cinco archivos de dependencias, no cuatro.
    *   **Lo que falta.** `requirements/` tiene cinco archivos que el plan no nombra. Uno de ellos, `overrides.txt`, lo usa `Dockerfile.server`.
    *   **Los extras de `pyproject.toml`.** El extra `dev` ya existe. El extra `server` repite `base.in` y no lleva `qwen-asr`.
    *   **El nombre.** "Una sola fuente" son tres archivos.
*   **Rationale:** si se borran "las listas sueltas" sin una tabla, se rompe la imagen o la instalación del cliente.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobé tres cosas:
    *   **El extra `server` no lo usa nadie.** Las menciones a `[server]` en el repo son secciones de `config.toml`.
    *   **`cuda.in`, `cuda.lock` y `whisperx.in` están obsoletos.** `requirements/README.md` los marca así, y `scripts/setup.sh` y `Dockerfile.test-cpu` solo los nombran en comentarios.
    *   **`requirements-dev.txt` no aporta nada.** Tiene pytest y ruff, igual que el extra `dev`.

    Coincide con el hallazgo 6 de Zoom Out y con M12 de la etapa 6.
*   ***Proposed Edit:***
    *   Location: El problema (72-74).
    *   Change: "*   **Trece archivos de dependencias.** Cinco en la raíz, siete en `requirements/` y `pyproject.toml`. Ocho están obsoletos o no los usa nadie."
    *   Location: G4, primera viñeta (140-141).
    *   Change: "*   Dos fuentes de dependencias, cada una con su uso: `pyproject.toml` para el cliente y el desarrollo, y `requirements/` para el servidor. Lo que no se usa se borra, según la tabla de la Fase 2."
    *   Location: Fase 2, "Una sola fuente de dependencias" (348-355).
    *   Change: título "Dos fuentes de dependencias", y la tabla:

        | Archivo | Destino |
        |---|---|
        | `pyproject.toml` | Se queda, con las dependencias del cliente y los extras `dev` y `mac`. Se borra el extra `server`: nadie lo usa, repite `base.in` y no lleva `qwen-asr`. |
        | `requirements/base.in`, `base.lock` | Se quedan: son el servidor, en la imagen de Docker. |
        | `requirements/overrides.txt` | Se queda: lo usa `docker/Dockerfile.server`. |
        | `requirements/client.in` | Se queda: instala el cliente (`docs/CLIENTE-SERVIDOR.md`, `scripts/setup-macos.sh`). |
        | `requirements/cuda.in`, `cuda.lock`, `whisperx.in` | Se borran, porque su README ya los marca como obsoletos. Se quitan sus menciones en `requirements/README.md`, `scripts/setup.sh` y `docker/Dockerfile.test-cpu`. |
        | `requirements.txt`, `requirements-cuda.txt`, `requirements-whisperx.txt`, `uv.lock` | Se borran. |
        | `requirements-dev.txt` | Se borra: pytest y ruff ya están en el extra `dev`. Se cambian el CI, `CONTRIBUTING.md` y el README. |

### [R7] [`egm-design`] - Severity: Major
*   **Affected Scope:** [Lines 94-95](../PLAN-optimizar-y-publicar.md#L94-L95), [158-159](../PLAN-optimizar-y-publicar.md#L158-L159), [231-239](../PLAN-optimizar-y-publicar.md#L231-L239), [310](../PLAN-optimizar-y-publicar.md#L310)
*   **Discrepancy Description:** el `docker-compose.yml` actual depende de la máquina del autor en cuatro cosas:
    *   `env_file` es obligatorio;
    *   monta el socket de Tailscale;
    *   trae por defecto `TZ=America/Bogota`;
    *   trae por defecto `/mnt/media/Jarvis_Audio`.

    Además, `JARVIS_HOME=~` no funciona, porque compose no expande `~`. Y el README no pide el NVIDIA Container Toolkit ni Compose 2.24 o más nuevo.
*   **Rationale:** con el compose actual, el CUJ 2 no puede pasar.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobé el `docker-compose.yml` línea por línea. Coincide con el hallazgo 4 de Zoom Out.
*   ***Proposed Edit:***
    *   Location: Fase 1, reemplazar la última frase de 306-310 ("`.env.example` deja de llevar…") y añadir una viñeta.
    *   Change:
        > *   **Un `docker-compose.yml` que sirva en otra máquina.** En el PC no cambia lo que hace. Se cambian cinco cosas:
        >     *   El archivo de secretos (`env_file`) pasa a ser opcional (`required: false`).
        >     *   El socket de Tailscale se monta desde un archivo aparte, `docker-compose.tailscale.yml`. El `.env` del autor lo añade con `COMPOSE_FILE`.
        >     *   La zona horaria por defecto pasa a `UTC`. La carpeta de audio por defecto pasa a `${JARVIS_HOME}/Jarvis_Audio`. El `.env` del autor fija sus propios valores.
        >     *   `.env.example` escribe `JARVIS_HOME=/home/<usuario>`, con una nota: tiene que ser una ruta absoluta, porque compose no expande `~`.
        >     *   El README pide el NVIDIA Container Toolkit y Docker Compose 2.24 o más nuevo. También explica que, sin Tailscale, el servidor solo escucha en 127.0.0.1. Eso basta para usarlo en la misma máquina; un cliente remoto necesita Tailscale.
        >
        >     Se comprueba que el servidor arranca sin Tailscale.

### [R8] [`egm-design`, `egm-structural`, `egm-style`] - Severity: Major
*   **Affected Scope:** [Lines 158-159](../PLAN-optimizar-y-publicar.md#L158-L159), [231-239](../PLAN-optimizar-y-publicar.md#L231-L239), [446-460](../PLAN-optimizar-y-publicar.md#L446-L460)
*   **Discrepancy Description:** ninguna fase produce el "audio de ejemplo publicable", ni dice de dónde sale ni con qué licencia. Ninguna fase comprueba una instalación nueva, porque la Fase 5 corre con las cachés del autor llenas. Falta la atribución de AMI (CC BY 4.0).
*   **Rationale:** G5 y el CUJ 2 no se pueden comprobar.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** un trozo de AMI ya está descargado (lo usa el bench) y su licencia permite publicarlo con atribución. La otra opción, descargarlo al usarlo, evita meter un binario en el repo, pero depende de la red y de que AMI no cambie de sitio. Coincide con M7 de la etapa 6 y con el hallazgo 5 de Zoom Out.
*   ***Proposed Edit:***
    *   Location: Fase 1, después de "La licencia".
    *   Change: "*   **El audio de ejemplo.** Un trozo de unos 2 minutos de una reunión de AMI con tres o cuatro hablantes, en FLAC (unos 1,5 MB), en `examples/sample/`. AMI tiene licencia CC BY 4.0: el README y `examples/sample/ATTRIBUTION.md` dan la atribución. Es el único audio del repo."
    *   Location: Fase 5, un paso nuevo antes de mezclar.
    *   Change: "**Instalación limpia.** Un usuario de Linux nuevo en el PC, con el HOME vacío, sigue solo el README. Construye la imagen con `--no-cache`, arranca el servidor y transcribe el audio de ejemplo. Lo que se descarga y el tiempo van al README (G3). `scripts/setup.sh`, la instalación nativa completa, sigue como hoy y queda fuera de esta prueba: el README solo documenta Docker para el servidor."

### [R9] [`egm-design`] - Severity: Major
*   **Affected Scope:** [Lines 61-62](../PLAN-optimizar-y-publicar.md#L61-L62), [397-399](../PLAN-optimizar-y-publicar.md#L397-L399), [424-425](../PLAN-optimizar-y-publicar.md#L424-L425)
*   **Discrepancy Description:** el único cambio de velocidad es la media precisión. Faltan tres cosas:
    *   **Diarizar a la vez que se transcribe.** El runner hace las fases en serie, y la diarización solo necesita el audio. Puede ahorrar hasta ~37 s de 96, sin cambiar la calidad.
    *   **Separar la carga del modelo de la inferencia** en el desglose de tiempos.
    *   **Probar el tamaño de lote** de los embeddings.
*   **Rationale:** el plan deja fuera la mayor ganancia de velocidad posible.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** el DER es 0,1350 en todas las filas, sea cual sea el ASR, así que la diarización no depende de la transcripción. Coincide con el hallazgo 3 del Inventive Catalyst. El límite es la VRAM: la Fase 0 la mide (R3 y R17).
*   ***Proposed Edit:***
    *   Location: Fase 3, después de 3b.
    *   Change: "*   **3e — Diarizar mientras se transcribe.** Hoy el runner transcribe, alinea y diariza en serie. La diarización solo necesita el audio, así que puede correr a la vez que Qwen3 y la alineación. No cambia ninguna cifra de calidad, porque cada parte recibe la misma entrada, y puede ahorrar hasta unos 37 s de 96. Solo se juntan si caben en la GPU. La Fase 0 mide el pico de VRAM de cada fase. El runner las junta si la VRAM libre al empezar alcanza la suma de los dos picos; si no, sigue en serie."
    *   Location: 3b (397-399).
    *   Change: añadir "Antes se prueba un lote mayor en los embeddings, que no cambia la calidad."

### [R10] [`egm-design`, `egm-style`] - Severity: Major
*   **Affected Scope:** [Lines 84-91](../PLAN-optimizar-y-publicar.md#L84-L91), [306-325](../PLAN-optimizar-y-publicar.md#L306-L325), [468-470](../PLAN-optimizar-y-publicar.md#L468-L470), [486](../PLAN-optimizar-y-publicar.md#L486)
*   **Discrepancy Description:**
    *   **Categorías que faltan.** El inventario no cuenta los nombres de workstreams, hubs y proyectos, los títulos de reuniones, los nombres de máquina, el usuario de GitHub ni el identificador de la app de macOS.
    *   **Carpetas que faltan.** La limpieza no incluye `docs/designs/` ni `docs/designs/review/`, ni `docs/adr/arquitectura-cliente-servidor.html` y `.json`.
    *   **Este documento.** Contiene `/home/<usuario>`, la variante del nombre de un colega y el nombre del repo privado.
*   **Rationale:** este diseño se queda en el repo público y filtra lo que G5 prohíbe.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobé que los dos archivos `arquitectura-cliente-servidor.*` están en git. Los informes de esta revisión también llevan rutas personales, así que les aplica la misma limpieza. Coincide con M6 de la etapa 6.
*   ***Proposed Edit:***
    *   Location: Fase 1, después de "Datos personales en el código y las pruebas".
    *   Change: "*   **Lo que también se limpia.** Los nombres de workstreams, hubs y proyectos, los títulos de reuniones y los trozos de transcripción que haya en pruebas y docs. También los nombres de máquina, y el usuario de GitHub y el identificador de la app de macOS de `docs/CLIENTE-SERVIDOR.md`. Las carpetas son `docs/adr/` (con `arquitectura-cliente-servidor.html` y `.json`), `docs/designs/` y `docs/designs/review/`, que incluyen este diseño y sus informes."
    *   Location: 91.
    *   Change: "rutas personales `/home/<usuario>` (7)".
    *   Location: 468.
    *   Change: "las rutas `/home/<usuario>`".
    *   Location: 470.
    *   Change: "(como «Marcos» por «Marco»)".
    *   Location: 486.
    *   Change: "El repo privado actual queda privado, como archivo del historial original."

### [R11] [`egm-design`, `egm-style`, `egm-structural`] - Severity: Major
*   **Affected Scope:** [Lines 326-337](../PLAN-optimizar-y-publicar.md#L326-L337), [482-484](../PLAN-optimizar-y-publicar.md#L482-L484), [672](../PLAN-optimizar-y-publicar.md#L672)
*   **Discrepancy Description:**
    *   **Tres descripciones distintas.** El guardián es "una prueba nueva" en 326, en 482 revisa "todo el historial" y en 672 aparece con otro nombre, `tools/private_scan.py`.
    *   **Lo que no busca.** No busca rutas personales, erratas ni apodos.
    *   **Cuándo se salta.** Se salta en silencio. Los nombres cortos dan falsos positivos.
*   **Rationale:** el riesgo principal de la tarea depende de una protección que no está bien definida.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** coincide con M5 y N11 de la etapa 6, el hallazgo 9 de Zoom Out y el hallazgo 6 del Inventive Catalyst. No propongo guardar las listas como secreto del CI: meter los nombres reales en GitHub, aunque sea cifrados, va contra el objetivo. Un hook `pre-push` cubre las máquinas del autor.
*   ***Proposed Edit:***
    *   Location: 326-337.
    *   Change:
        > *   **Un guardián para que no vuelvan: `tools/private_scan.py`.** Es un script con dos modos. `--tree` revisa los archivos del repo y `--history` revisa todos los commits. Busca palabras completas, sin distinguir mayúsculas, de tres fuentes que están fuera del repo:
        >     *   los nombres del catálogo de personas (`~/.config/jarvis/people.toml`, leído con `load_people()`), y los nombres de workstreams y hubs del vault;
        >     *   una lista privada con la empresa, el correo, las IP y las rutas personales, en `~/.config/jarvis/private-denylist.txt`;
        >     *   la parte izquierda del archivo de reemplazos de la Fase 6, si existe, para que una variante que se encontró una vez se siga vigilando.
        >
        >     Una prueba de pytest llama a `--tree`. En el CI público esa prueba se salta, porque las listas no están. En las máquinas del autor el guardián corre también como hook `pre-push`, y ahí falla si faltan las listas, en vez de saltarse. No busca erratas ni apodos: eso lo hace una vez la Fase 6, y lo que encuentra pasa a los reemplazos.
    *   Location: 482 y 672.
    *   Change: "`tools/private_scan.py --history`" en 482, y "el guardián" en 672, que ya está presentado en la Fase 1.

### [R12] [`egm-design`, `egm-style`, `egm-structural`] - Severity: Major
*   **Affected Scope:** [Lines 465-484](../PLAN-optimizar-y-publicar.md#L465-L484), [504-509](../PLAN-optimizar-y-publicar.md#L504-L509), [604-606](../PLAN-optimizar-y-publicar.md#L604-L606), [670-673](../PLAN-optimizar-y-publicar.md#L670-L673), [153-155](../PLAN-optimizar-y-publicar.md#L153-L155)
*   **Discrepancy Description:**
    *   **"Lo cubre todo" es falso.** `--replace-text` no cambia el autor ni el correo de cada commit, ni los nombres de archivo.
    *   **Reemplaza de más.** Reemplaza subcadenas literales, así que un nombre corto también cambia dentro de otras palabras. Nadie comprueba lo que sobra.
    *   **La "doble comprobación" no lo es.** gitleaks busca secretos, no nombres.
    *   **Faltan detalles.** No se dice qué ramas se publican. Los identificadores `-dirty` y los de `docs/designs/` no se traducen.
*   **Rationale:** el documento afirma una cobertura que el plan no da.
*   ***AI Suggestion:*** PROPOSE FIX (el correo depende de la Decisión 2)
*   ***Justification:*** comprobar que el árbol del último commit no cambia es barato y detecta los reemplazos de más. Funciona porque la Fase 1 ya dejó ese árbol limpio. Coincide con M4 de la etapa 6 y con el hallazgo 5 del Inventive Catalyst.
*   ***Proposed Edit:***
    *   Location: Fase 6, paso 2 (465-472).
    *   Change: añadir "Cada reemplazo es de palabra completa (`regex:\bNombre\b==>Inventado`), para no cambiar trozos de otras palabras."
    *   Location: Fase 6, paso 3 (476-477).
    *   Change:
        > El historial no tiene audio, sesiones ni binarios, así que el reemplazo de texto cubre el contenido y los mensajes. Hay dos cosas que no cubre:
        > *   El autor y el correo de cada commit (Decisión 2).
        > *   Los nombres de archivo. Se revisan con `git log --all --name-only` y, si alguno lleva un dato personal, se cambian con `--path-rename`.
        >
        > Solo se reescribe y se publica `main`.
    *   Location: Fase 6, paso 4 (478-481).
    *   Change: título "**Actualizar los identificadores de commit.**". Abarca `docs/bench/results.tsv`, `docs/adr/` y `docs/designs/`. A los identificadores con `-dirty` se les quita el sufijo para buscarlos en el mapa, y después se les vuelve a poner.
    *   Location: Fase 6, paso 5 (482-484).
    *   Change:
        > **Comprobar.** Hay tres comprobaciones, cada una de una cosa distinta:
        > *   gitleaks busca secretos.
        > *   `tools/private_scan.py --history` busca nombres y datos personales.
        > *   El árbol del último commit reescrito tiene que ser idéntico al del original (`git diff` vacío), porque la Fase 1 ya lo dejó limpio. Si no sale vacío, un reemplazo cambió algo que no debía.
        >
        > Además, las pruebas pasan sobre el resultado. Si algo falla, se corrigen los reemplazos y se vuelve al paso 3.
    *   Location: D2 (508-509), Alternativa F (604-606) y Privacidad (671-673).
    *   Change: "lo cubren" pasa a "lo reducen", y "la doble comprobación" pasa a "las comprobaciones del paso 5 de la Fase 6".
    *   Location: G5 (153-155).
    *   Change: el texto de la opción elegida en la Decisión 2.

### [R13] [`egm-design`] - Severity: Major
*   **Affected Scope:** [Line 18](../PLAN-optimizar-y-publicar.md#L18), [223](../PLAN-optimizar-y-publicar.md#L223), [453-454](../PLAN-optimizar-y-publicar.md#L453-L454), [485-491](../PLAN-optimizar-y-publicar.md#L485-L491)
*   **Discrepancy Description:** el paso 7 de la Fase 6 borra `assistant-cs`, pero el Mac y el portátil graban desde clones con ese nombre. El servidor necesita un `.env` que no está en git. El skill `organize-vault` llama a los scripts por su ruta. No hay plan de migración.
*   **Rationale:** el paso 7 deja de grabar en dos máquinas.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** la etapa 6 detectó que el Overview dice "el portátil graba" cuando graban el PC, el portátil y el Mac. La etapa 5 (hallazgos 1 y 4 del Inventive Catalyst) detectó que la validación no prueba el código de grabación que cambia en la Fase 4. Las dos cosas se corrigen aquí.
*   ***Proposed Edit:***
    *   Location: 18.
    *   Change: "*   El PC, el portátil y el Mac graban en modo cliente y entregan el audio al servidor, que corre en el PC."
    *   Location: CUJ 1, Given (223).
    *   Change: "el agente de cliente está activo en una de las máquinas que graban (PC, portátil o Mac)".
    *   Location: Fase 5, paso 4 (453-454).
    *   Change: añadir "Al menos una la graba el PC con `jarvis-record` desde el worktree, porque la Fase 4 cambia el código de grabación de `cli.py`."
    *   Location: Fase 6, paso 7 (488-491).
    *   Change:
        > **Pasar cada máquina al repo público.** En cada máquina, en este orden:
        > 1. Clonar el repo público.
        > 2. Copiar lo que no está en git (el `.env` en el PC).
        > 3. Apuntar al clon nuevo el enlace `~/.local/bin/jarvis-record` y el agente de cliente (`scripts/install-client-agent.sh`).
        > 4. Grabar una reunión de prueba.
        >
        > Las máquinas son el PC (servidor en `~/python/assistant`, y cliente), el portátil y el Mac (hoy graban desde clones `assistant-cs` en `feat/client-server`). Se comprueba que los scripts de `tools/` que llama `organize-vault` siguen en su ruta. El clon viejo de cada máquina se borra solo después de su grabación de prueba, y antes se comprueba que no tiene cambios sin mezclar.

### [R14] [`egm-design`] - Severity: Major
*   **Affected Scope:** [Lines 84-87](../PLAN-optimizar-y-publicar.md#L84-L87), [287](../PLAN-optimizar-y-publicar.md#L287), [464](../PLAN-optimizar-y-publicar.md#L464)
*   **Discrepancy Description:** la clave de mayo no se usa, pero se revoca al final. Cada retraso alarga el tiempo que está expuesta.
*   **Rationale:** revocarla no cuesta nada.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** revocarla no depende de nada del plan.
*   ***Proposed Edit:***
    *   Location: Fase 0, una viñeta nueva.
    *   Change: "*   **La clave de mayo.** El autor la revoca ya en Hugging Face: no se usa, así que no hay motivo para esperar. Se comprueba que `https://huggingface.co/api/whoami-v2` la rechaza (401)."
    *   Location: Fase 6, paso 1 (464).
    *   Change: "Comprobar que la clave de mayo sigue rechazada."
    *   Location: diagrama (275 y 287).
    *   Change: en 275, añadir "revocar la clave". En 287, cambiar a "publicar: limpiar el historial, subir a GitHub".

### [R15a] [`egm-design`, `egm-structural`] - Severity: Major
*   **Affected Scope:** "Reason for Rejection" de las 11 alternativas ([550-662](../PLAN-optimizar-y-publicar.md#L550-L662))
*   **Discrepancy Description:** las 11 alternativas atribuyen el rechazo "al autor" sin enlazar ningún issue, discusión o PR.
*   **Rationale:** el estándar lo prohíbe.
*   ***AI Suggestion:*** CONTEST (solo la parte de la atribución)
*   ***Justification:*** el estándar (`feature-spec-standard.md:20-21`) prohíbe atribuir un rechazo *a un mantenedor* sin enlace. El autor de este diseño no es un mantenedor de otro proyecto. Está en la cabecera (línea 3), y sus decisiones están en el propio documento, en "Decisiones del autor" (493-533), para D a I. La regla de la plantilla es escribir "Rechazado por el autor: <motivo técnico>". Lo que sí es cierto, y se corrige en R15b, es que a varias alternativas les falta el motivo técnico.
*   ***Proposed Edit:*** ninguno.

### [R15b] [`egm-design`, `egm-structural`, `egm-style`] - Severity: Major
*   **Affected Scope:** Alternativas A, C, F, G, J y K ([537-664](../PLAN-optimizar-y-publicar.md#L537-L664))
*   **Discrepancy Description:**
    *   **F y G.** Se rechazan por preferencia o repiten la decisión, sin dar el compromiso técnico.
    *   **J y K.** Citan aprobaciones que no están en ningún sitio, aunque el estado del documento es Proposed.
    *   **A.** Sus cifras (241 MB, 349.000 líneas) no tienen fuente, y su rechazo habla del tiempo cuando la ventaja que cita es el tamaño.
    *   **F frente a D2.** La desventaja de F, "el repo privado se queda privado para siempre", también vale para D2.
*   **Rationale:** un rechazo tiene que decir qué se pierde y qué se gana.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** coincide con el hallazgo 8 de Zoom Out, que señala la comparación sesgada entre D2 y F.
*   ***Proposed Edit:***
    *   Location: A (539-551).
    *   Change:
        > *   Pros, cambiar por: "un binario pequeño, sin intérprete ni entorno de Python. Los instaladores de anarlog para Linux pesan 241 MB (sus releases de GitHub, 2026-12-21)."
        > *   Cons, viñeta de las líneas: "Anarlog tiene unas 349.000 líneas de Rust (contadas en una copia de su repo, 2026-12-21); Jarvis, unas 35.000 de Python."
        > *   Reason: "Rechazado por el autor: el tamaño de Jarvis está en los modelos (6,8 GB) y en las librerías de GPU, y una app en Rust también los necesitaría. En tiempo, lo más que se ahorra son los 5 s de cargar Python, a cambio de reescribirlo todo."
    *   Location: F (598-606).
    *   Change:
        > *   Pros, cambiar por: "elimina del todo el riesgo principal de la tarea, porque solo hay un árbol que revisar."
        > *   Cons: quitar "El repo privado tiene que quedarse privado para siempre".
        > *   Reason: "Rechazado por el autor: conservar los 138 commits, `git blame` y el porqué de cada cambio vale más que eliminar del todo el riesgo de filtrar un nombre. El precio de reescribir son los pasos 2 a 5 de la Fase 6. El riesgo que queda lo reducen las comprobaciones del paso 5."
    *   Location: G (615-617).
    *   Change: "Rechazado por el autor: traducir unas 560 líneas (`CLIENTE-SERVIDOR.md` y las dos guías) cuesta menos que dejar fuera a quien no lee español. Un README bilingüe duplica el trabajo de cada cambio."
    *   Location: J (653-655).
    *   Change: "Rechazado por el autor: un límite fijo obliga a partir archivos que se leen bien, y no arregla las dos funciones largas de `cli.py`. Las 800 líneas de G4 quedan como guía, y la Fase 4 parte por responsabilidad."
    *   Location: K (662-664).
    *   Change: "Rechazado por el autor: una medida privada no se puede repetir ni publicar. G2 se mide en AMI, y la reunión propia de 39 minutos solo confirma."
    *   Location: Additional Resources.
    *   Change: añadir "*   Las releases de anarlog en GitHub (`github.com/fastrepl/anarlog/releases`): el tamaño de sus instaladores."

### [R16] [`egm-design`, `egm-structural`] - Severity: Major
*   **Affected Scope:** [Lines 668-678](../PLAN-optimizar-y-publicar.md#L668-L678) (Non-Functional Requirements)
*   **Discrepancy Description:** no hay una sección de riesgos y límites, que el estándar exige. No se dice nada de la seguridad de un servidor que van a instalar otras personas. Faltan los límites de escala. No se dice qué pasa si la licencia de un modelo no permite el uso.
*   **Rationale:** quien llega sin contexto no encuentra en un solo sitio qué puede fallar ni qué se hace en cada caso.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobé que el CI no usa secretos (`.github/workflows/` no tiene ningún `secrets.`). También que `JARVIS_BIND` existe (`settings.py:91`) y que por defecto el servidor escucha en Tailscale y en 127.0.0.1 (`settings.py:25`).
*   ***Proposed Edit:***
    *   Location: después de Non-Functional Requirements. La viñeta "Vuelta atrás" (674-678) se quita, y su contenido pasa a la tabla.
    *   Change:
        > ## Risks & Limits
        >
        > **Modos de fallo**
        >
        > | Qué puede fallar | Qué se hace |
        > |---|---|
        > | El servidor del worktree escribe mal notas o sesiones, y Syncthing lo copia a todas las máquinas. | La salida idéntica de la Fase 4 lo detecta antes. Durante la validación: la copia o el servidor de prueba (Decisión 1). |
        > | Dos servidores sobre la misma cola. | Un solo proyecto de compose, o puertos y colas distintos (Decisión 1). |
        > | La reescritura del historial deja un dato personal, o cambia algo que no debía. | Las comprobaciones del paso 5 de la Fase 6. Se reescribe en un clon aparte, y el repo privado original no se borra. |
        > | Una máquina deja de grabar al pasar al repo público. | El paso 7 de la Fase 6: el clon viejo se borra solo después de una grabación de prueba. |
        > | La mezcla en `main` rompe la grabación diaria. | La mezcla es un merge commit, y `git revert -m 1` la deshace. |
        > | La licencia de un modelo no deja que otra persona lo descargue para este uso. | El autor comprueba las licencias en la Fase 1, antes de escribir el README. Un modelo que no lo permita sale de la configuración por defecto, y el README explica cómo lo descarga cada persona con su cuenta. |
        >
        > **Seguridad**
        >
        > *   El servidor está pensado para una sola persona dentro de su red de Tailscale. Escucha en la IP de Tailscale y en 127.0.0.1, usa HTTP sin cifrar dentro de esa red y pide un token (`JARVIS_TOKEN`). En la web solo entra el dueño del nodo.
        > *   Con `JARVIS_BIND=0.0.0.0` escucharía en toda la red local, sin cifrar. El README dice que eso no se soporta.
        > *   El contenedor recibe el socket de Tailscale solo si se usa `docker-compose.tailscale.yml`.
        > *   Un `SECURITY.md` explica cómo avisar de un fallo de seguridad: con un aviso privado de GitHub.
        > *   El CI no usa secretos, así que un PR desde un fork no puede leer nada. Se mantiene así.
        >
        > **Límites**
        >
        > *   Hay una GPU y una cola, así que se procesa una reunión a la vez.
        > *   La VRAM y la RAM que hacen falta son las que mida la Fase 0.
        > *   Disco: 13,5 GB la imagen del servidor y unos 6,8 GB los modelos, más el audio que se guarde.

### [R17] [`egm-design`, `egm-style`] - Severity: Major
*   **Affected Scope:** [Lines 525-527](../PLAN-optimizar-y-publicar.md#L525-L527) (D5)
*   **Discrepancy Description:** D5 pide "al menos 8 GB de VRAM libres", pero nadie lo midió. Además choca con `settings.py`, donde el pico de Qwen3 es de ~7,6 GB y la cola espera solo si quedan menos de 6 GB. Y una tarjeta de 8 GB nunca tiene 8 GB libres.
*   **Rationale:** el README daría un requisito sin medir.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** la medida ya entra en la Fase 0 (R3).
*   ***Proposed Edit:***
    *   Location: D5, primera viñeta (526-527).
    *   Change: "El servidor se soporta en Linux con una GPU NVIDIA y Docker, y además en CPU como opción lenta. La VRAM mínima es el pico que mida la Fase 0. Hoy solo se conoce el de Qwen3, unos 7,6 GB (`jarvis/remote/settings.py`). El README y `gpu_min_free_gb` usan la misma cifra."

### [R18] [`egm-design`, `egm-style`] - Severity: Major
*   **Affected Scope:** [Lines 135-138](../PLAN-optimizar-y-publicar.md#L135-L138), [392-396](../PLAN-optimizar-y-publicar.md#L392-L396) (G3, 3a)
*   **Discrepancy Description:**
    *   **La ruta de la caché está fija.** `run_whisperx.py` la construye como `Path.home()/.cache/huggingface` y no mira `HF_HOME`. Con un `HF_HOME` temporal, la medición sale mal.
    *   **Una descarga va a otro sitio.** El wav2vec2 en inglés se descarga en `TORCH_HOME`.
    *   **"Turbo solo si Qwen3 falla" es incompleto.** Turbo también transcribe los idiomas que Qwen3 no tiene.
*   **Rationale:** 3a no mide lo que dice medir. Además, la ruta fija es un bug para cualquiera que configure `HF_HOME`.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** la ruta fija está en tres sitios: `tools/run_whisperx.py:157` y `:179`, y `jarvis/voiceid.py:430`. En el servidor de hoy no falla, porque allí `HF_HOME` apunta justo a esa ruta. El reparto por idioma está en `EXTERNAL_ASR` (`run_whisperx.py:342`). Coincide con el hallazgo 7 del Inventive Catalyst.
*   ***Proposed Edit:***
    *   Location: 3a (392-396).
    *   Change: "*   **3a — Lo que descarga una instalación nueva (G3).** Primero se arregla la ruta fija de la caché. `tools/run_whisperx.py` (dos sitios) y `jarvis/voiceid.py` construyen `~/.cache/huggingface` a mano y no miran `HF_HOME`; pasan a usar `huggingface_hub.constants.HF_HUB_CACHE`. Con la configuración del servidor no cambia nada, porque allí `HF_HOME` ya es esa ruta. Después se mide en la instalación limpia de la Fase 5, con un HOME vacío. Así se cuentan las dos cachés, la de Hugging Face y la de torch, donde se descarga el wav2vec2 en inglés. Whisper turbo se carga si Qwen3 falla o si la reunión está en un idioma que Qwen3 no tiene (`EXTERNAL_ASR`). Una instalación nueva lo descarga la primera vez que pasa eso, y el README lo dice. El total medido va al README."
    *   Location: G3 (135).
    *   Change: título "**G3 — Una instalación nueva no descarga modelos que no usa.**".

### [R19] [`egm-design`] - Severity: Major
*   **Affected Scope:** [Lines 160-171](../PLAN-optimizar-y-publicar.md#L160-L171), [258-288](../PLAN-optimizar-y-publicar.md#L258-L288), [567-577](../PLAN-optimizar-y-publicar.md#L567-L577)
*   **Discrepancy Description:** no se evalúa mezclar fase por fase, aunque las Fases 1 y 2 no cambian la salida. Tampoco hay una estimación de cuánto dura el worktree.
*   **Rationale:** la separación entre ramas es el riesgo que la regla 2 intenta controlar.
*   ***AI Suggestion:*** PROPOSE FIX (depende de la Decisión 3)
*   ***Justification:*** no propongo una fecha estimada: no hay datos para darla, y el trabajo no tiene fecha límite. Coincide con el hallazgo 2 de Zoom Out.
*   ***Proposed Edit:***
    *   Location: Alternativas, una nueva "L: Mezclar las Fases 1 y 2 antes que el resto".
    *   Change: Pros y Cons como en la Decisión 3. Con la opción A, el rechazo es: "Rechazado por el autor: `main` no cambia hasta que todo esté validado, y las Fases 1 y 2 tocan pocos archivos que `main` vaya a cambiar." Con la opción B, la alternativa pasa a ser el plan: G6, la regla 2 y el diagrama dicen que las Fases 1 y 2 se mezclan cuando pasan las pruebas, ruff y la salida idéntica.

### [R20] [`egm-structural`, `egm-style`] - Severity: Major
*   **Affected Scope:** [Lines 493-533](../PLAN-optimizar-y-publicar.md#L493-L533), [579-646](../PLAN-optimizar-y-publicar.md#L579-L646), y las fases.
*   **Discrepancy Description:** cada decisión aparece tres veces (en su fase, en D1–D5 y en las Alternativas D–I), y las copias ya no coinciden. D1 dice "están en `examples/`", y la Fase 1 dice que `scripts/` se queda. D4 no está en ninguna fase. Las etiquetas D1–D5 se usan antes de presentarlas.
*   **Rationale:** el lector no sabe qué copia vale.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** el porqué ya está en las alternativas. "Decisiones del autor" basta con lo decidido y dos enlaces: a la fase y a la alternativa.
*   ***Proposed Edit:***
    *   Location: mover "Decisiones del autor" justo después de "Cómo se trabaja" (después de la línea 270) y reemplazar 493-533 por:
        > ### Decisiones del autor
        >
        > Se tomaron durante el diseño. Aquí va lo que se decidió. El porqué está en la alternativa descartada, y el detalle en la fase.
        >
        > *   **D1 — Scripts y docs personales: se generalizan dentro del repo.** `scripts/` se queda donde está. El atajo de Hyprland y dos guías pasan a `examples/`. Fase 1. Descartadas: Alternativas D y E.
        > *   **D2 — El historial: se reescribe con `git filter-repo`** y se conservan los 138 commits. Fase 6. Descartada: Alternativa F.
        > *   **D3 — El idioma.** El README, los docs de uso, el código y los comentarios van en inglés. Los documentos de diseño se quedan en español. Fase 2. Descartada: Alternativa G.
        > *   **D4 — La medida en español: no se mide.** El README dice que la calidad se midió en reuniones en inglés. Fase 2. Descartada: Alternativa H.
        > *   **D5 — El hardware.** El servidor corre en Linux con GPU NVIDIA y Docker, y en CPU como opción lenta. El cliente corre en Linux y macOS. Fase 3 (3d). Descartada: Alternativa I.
    *   Location: Fase 2, README (371-372).
    *   Change: añadir "y la nota de que la calidad se midió en reuniones en inglés (D4)".
    *   Location: Alternativa F.
    *   Change: el riesgo de D2 ("un nombre escrito de una forma que no está en los reemplazos") pasa a sus Cons.
    *   Location: Alternativa H.
    *   Change: el riesgo de D4 (el diseño sin PyTorch tiene que medir el español, porque la cuantización puede afectar más a un idioma que a otro) pasa a su Reason.

### [R21] [`egm-structural`] - Severity: Major
*   **Affected Scope:** [Lines 256-492](../PLAN-optimizar-y-publicar.md#L256-L492), [437-441](../PLAN-optimizar-y-publicar.md#L437-L441)
*   **Discrepancy Description:** el plan da las fases, pero no cómo queda el repo al terminar. Además, `ledger.py` ("decisiones e índice") se pisa con `jarvis/obsidian/index.py`, que ya existe y lleva el índice.
*   **Rationale:** sin el estado final, el lector reconstruye la estructura a partir de seis sitios.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobé dos cosas. La primera: `jarvis/obsidian/index.py` es el índice entre reuniones, los backlinks y las estadísticas diarias. La segunda: `export_obsidian.py` también genera las notas de arquitectura (`_render_architecture_note`, `export_architecture_to_obsidian`), y eso explica el "architecture" que M11 de la etapa 6 no entendía.
*   ***Proposed Edit:***
    *   Location: Technical Plan, después de las decisiones, una sección "### Cómo queda el repo".
    *   Change:
        ```text
        jarvis/                  la app: cliente, servidor y pipelines
          cli.py                 despachador por modo (Fase 4)
          export_obsidian.py     fachada; el trabajo pasa a jarvis/obsidian/
          obsidian/              un módulo por tipo de nota (Fase 4), más los que ya existen
        tools/                   scripts que usa Jarvis, y el guardián (Fase 1)
          bench/                 bench y evaluaciones (Fase 2)
        scripts/                 lanzadores de grabación e instalación
        examples/                atajo de Omarchy, guías por máquina, audio de ejemplo
        docs/                    ARCHITECTURE.md, instalación, configuración, servidor,
                                 solución de problemas; adr/ y designs/ como historia
        docker/, docker-compose*.yml   servidor: GPU, CPU y Tailscale
        requirements/            dependencias del servidor
        pyproject.toml           dependencias del cliente y de desarrollo
        ```
    *   Location: Fase 4, `export_obsidian.py` (437-441).
    *   Change: "Tiene 48 funciones que generan y actualizan las notas: reunión, persona, día, tema, proyecto (con los workstreams), arquitectura y el registro de decisiones, además del índice." Los módulos nuevos son `meeting.py`, `person.py`, `daily.py`, `topic.py`, `project.py`, `architecture.py` y `ledger.py` (registro de decisiones). La actualización del índice pasa a `index.py`, que ya existe.

### [R22] [`egm-style`, `egm-structural`] - Severity: Major
*   **Affected Scope:** [Lines 160-171](../PLAN-optimizar-y-publicar.md#L160-L171), [283](../PLAN-optimizar-y-publicar.md#L283), [446-460](../PLAN-optimizar-y-publicar.md#L446-L460)
*   **Discrepancy Description:** G6 pone tres condiciones para mezclar, y la Fase 5 añade una cuarta, el modo CPU. Con R8 suma una quinta, la instalación limpia.
*   **Rationale:** hay dos listas distintas para la misma decisión.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** la lista completa está en la Fase 5, así que G6 basta con que la cite.
*   ***Proposed Edit:***
    *   Location: G6 (162-171).
    *   Change: "Se mezcla en `main` solo cuando se cumplen todos los pasos de validación de la Fase 5: pruebas y ruff, bench, reuniones reales, modo CPU e instalación limpia. Los arreglos que entren en `main` se traen al worktree antes de cada validación." El párrafo de la imagen (169-170) pasa a la Fase 0 (R2).
    *   Location: diagrama (283).
    *   Change: "Fase 5  validar: los pasos de la Fase 5 (G6)".

### [R23] [`egm-style`, `egm-structural`] - Severity: Major
*   **Affected Scope:** [Lines 143-145](../PLAN-optimizar-y-publicar.md#L143-L145), [250-254](../PLAN-optimizar-y-publicar.md#L250-L254) (G4, CUJ 4)
*   **Discrepancy Description:** "Ningún archivo mezcla responsabilidades" no se puede comprobar, y el plan solo parte 2 de los 10 archivos de más de 800 líneas. El ejemplo del CUJ 4, asignar nombres a los hablantes, vive en `voiceid.py` (`auto_match_session`) y en `label_speakers.py`, y ninguna fase los parte.
*   **Rationale:** la meta promete más de lo que hace el plan.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:* la propuesta acota la meta, no amplía el plan. Partir también `voiceid.py` (1.284 líneas) sería otra opción, pero haría la Fase 4 más grande sin que nada lo pida. Coincide con M10 de la etapa 6 y con el hallazgo 13 de Zoom Out.
*   ***Proposed Edit:***
    *   Location: G4, tercera viñeta (143-145).
    *   Change: "*   `cli.py` y `export_obsidian.py` se parten por responsabilidad (Fase 4). La guía es de unas 800 líneas por archivo. Los otros ocho archivos que pasan de 800 líneas, como `label_speakers.py` y `voiceid.py`, se quedan como están, y `docs/ARCHITECTURE.md` dice qué hace cada uno."
    *   Location: CUJ 4 (250-254).
    *   Change: Given "quiere cambiar cómo se escribe la nota de una reunión en Obsidian". Then "llega al módulo que la genera (`jarvis/obsidian/meeting.py`) sin leer archivos de 2.000 líneas, y las pruebas de ese módulo le dicen si lo rompió".

### [R24] [`egm-style`] - Severity: Major
*   **Affected Scope:** [Lines 377-385](../PLAN-optimizar-y-publicar.md#L377-L385), [510-511](../PLAN-optimizar-y-publicar.md#L510-L511), [615-617](../PLAN-optimizar-y-publicar.md#L615-L617)
*   **Discrepancy Description:** "Todo lo público va en inglés" choca con que los documentos de diseño se quedan en español dentro de un repo público. Y la regla de `CONTRIBUTING.md` contradice esa misma excepción.
*   **Rationale:** el texto no dice qué cubre la regla.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** el cambio es solo de redacción: lo que se decide en D3 sigue igual.
*   ***Proposed Edit:***
    *   Location: 377.
    *   Change: "*   **Idioma (D3): el README, los docs de uso, el código y los comentarios van en inglés.**"
    *   Location: 384-385.
    *   Change: "`CONTRIBUTING.md` gana la regla: el README, los docs de uso, el código y los comentarios van en inglés; los documentos de diseño pueden ir en español."
    *   Location: G (615-617).
    *   Change: lo cubre R15b.

### [R25] [`egm-style`, `egm-structural`] - Severity: Major
*   **Affected Scope:** [Line 194](../PLAN-optimizar-y-publicar.md#L194), [400-404](../PLAN-optimizar-y-publicar.md#L400-L404), [522](../PLAN-optimizar-y-publicar.md#L522), [565](../PLAN-optimizar-y-publicar.md#L565), [693](../PLAN-optimizar-y-publicar.md#L693)
*   **Discrepancy Description:** 3c dice que responde la pregunta "Sin PyTorch", pero solo mide Qwen3, y la pregunta necesita tres conversiones. La pregunta abierta ya la contesta 3c. El criterio de éxito aparece de dos formas: "si sale bien" y "si cumple G1".
*   **Rationale:** el texto promete más de lo que mide.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** coincide con el hallazgo 7 de Zoom Out y con N9 de la etapa 6. No quito 3c. La etapa 5 dijo que es especulativo, pero esa decisión es de alcance y no se tomó.
*   ***Proposed Edit:***
    *   Location: 194.
    *   Change: "*   **Sin PyTorch:** ¿vale la pena un diseño aparte para quitar PyTorch del servidor? La medición 3c mide la pieza más grande, Qwen3 en ONNX. Las otras dos conversiones, pyannote y wav2vec2, quedan sin medir en esta tarea."
    *   Location: 402-404.
    *   Change: "Se mide WER y tiempo en AMI. El resultado dice si Qwen3 en ONNX cumple G1. No cierra la pregunta abierta, porque faltan pyannote y wav2vec2. Quitar PyTorch no entra en esta tarea: si Qwen3 en ONNX cumple G1, se escribe otro diseño."
    *   Location: 522, 564-565 y 693.
    *   Change: "la prueba 3c sale bien" pasa a "la medición 3c cumple G1", y "La prueba 3c" pasa a "La medición 3c".

### [R26] [`egm-style`] - Severity: Major
*   **Affected Scope:** [Lines 408-409](../PLAN-optimizar-y-publicar.md#L408-L409), [424-425](../PLAN-optimizar-y-publicar.md#L424-L425), [455-456](../PLAN-optimizar-y-publicar.md#L455-L456)
*   **Discrepancy Description:** tres umbrales no se pueden medir: "un tiempo aceptable", "un tiempo parecido al del README" y "si el cambio es pequeño".
*   **Rationale:** no se puede decidir si se cumplen.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** el propio documento ya tiene un umbral medible: una hora de reunión en menos de una hora (421-422). Coincide con N12 de la etapa 6.
*   ***Proposed Edit:***
    *   Location: 408-409.
    *   Change: "Qwen3 también se mide en CPU. Si una hora de reunión tarda menos de una hora, el README lo menciona."
    *   Location: 424-425.
    *   Change: "*   **Fuera de la tarea.** Cargar las librerías tarda unos 5 s, el 5 % del total, así que ni quitándolo entero se pasaría con claridad el umbral de G2. No se toca."
    *   Location: 455-456.
    *   Change: "en un tiempo que no se aleja más de un 20 % del que da el README".

### [R27] [`egm-style`] - Severity: Major
*   **Affected Scope:** 106, 142, 164, 326, 379, 448, 478, 522, 564, 693
*   **Discrepancy Description:** "prueba" significa tres cosas: los tests, el guardián y el experimento 3c. "Traducir" significa dos: cambiar de idioma y cambiar identificadores de commit.
*   **Rationale:** una palabra con varios significados confunde al lector.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** R11, R12 y R25 ya cambian los tres sitios donde la palabra se usa con otro sentido. "Pruebas" queda solo para los tests.
*   ***Proposed Edit:***
    *   Location: los sitios ya citados.
    *   Change: lo cubren R11 (el guardián es un script), R12 ("Actualizar los identificadores de commit") y R25 ("medición 3c").

### [R28] [`egm-style`, `egm-design`] - Severity: Major
*   **Affected Scope:** 95, 183, 187, 210, 319, 363-364, 441, 537, 573-574, 697
*   **Discrepancy Description:** hay referencias que un lector nuevo no entiende:
    *   "Todo vive dentro de la app", la papelera, el freeze y el viaje.
    *   anarlog, `organize-vault`, workstream, Omarchy y Scriba.
    *   "tus máquinas", escrito en segunda persona.
*   **Rationale:** quien no conoce el proyecto no las entiende.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobé dos datos. "Todo dentro de la app" viene de `ADR-001-cliente-servidor.md:15`. El freeze y el viaje vienen de la línea 6 del mismo ADR. Coincide con N1 a N4 de la etapa 6.
*   ***Proposed Edit:***
    *   Location: 95.
    *   Change: "Omarchy (la configuración de Arch Linux con Hyprland que usa el autor)".
    *   Location: 183.
    *   Change: "*   Todo vive dentro de la app: Jarvis no usa sincronizadores, rsync ni claves SSH aparte, y Tailscale es solo la red (ADR-001)."
    *   Location: 187.
    *   Change: "*   Las sesiones borradas van a una papelera, y Jarvis no la vacía solo."
    *   Location: 210.
    *   Change: "la de Scriba (`huggingface.co/daniel-g-c/scriba-models`), que dice dar el mismo DER en AMI". En 208 se añade el enlace de OpenVoiceOS (`huggingface.co/OpenVoiceOS/qwen3-asr-1.7b-onnx`).
    *   Location: 319.
    *   Change: "atados a las máquinas del autor".
    *   Location: 363-364.
    *   Change: "el skill `organize-vault` (un skill de Claude Code del autor que ordena las reuniones del vault)".
    *   Location: 441.
    *   Change: "(con los workstreams, las series de reuniones con las mismas personas y el mismo fin)".
    *   Location: 537, primera línea de la Alternativa A.
    *   Change: "[anarlog](https://github.com/fastrepl/anarlog) es un grabador de reuniones de código abierto, escrito en Rust. Jarvis se comparó con él en `docs/adr/PLAN-mejoras-anarlog.md`."
    *   Location: 573-574.
    *   Change: "El viaje del autor empieza el 2026-12-26, y `main` se congela el 2026-12-23 (ADR-001). En `main`, partir archivos habría tenido que esperar a la vuelta."

### [R29] [`egm-style`, `egm-design`] - Severity: Major
*   **Affected Scope:** [Lines 195-197](../PLAN-optimizar-y-publicar.md#L195-L197), [555](../PLAN-optimizar-y-publicar.md#L555)
*   **Discrepancy Description:** la Alternativa B dice que "el entorno baja de 6,3 a 2,7 GB", pero el entorno ocupa 7,6 GB y los 6,3 GB son solo torch, CUDA y triton. Bajo el título "Cuánto ahorra" se da lo que queda, no lo que se ahorra.
*   **Rationale:** la cifra se asigna a algo que no es.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** 7,6 − 6,3 + 2,7 = 4,0 GB, y 6,3 − 2,7 = 3,6 GB.
*   ***Proposed Edit:***
    *   Location: 195-197.
    *   Change: "Es una estimación hecha con los tamaños del entorno actual. Torch, CUDA y triton ocupan hoy 6,3 GB. Con ONNX Runtime, esa parte pasaría a unos 2,7 GB, así que el entorno bajaría de 7,6 a unos 4 GB: un ahorro de unos 3,6 GB." La tabla gana una fila "Total | 2,69 GB".
    *   Location: 555.
    *   Change: "la estimación es que el entorno baja de 7,6 a unos 4 GB."

### [R30] [`egm-style`, `egm-design`, `egm-structural`] - Severity: Nit
*   **Affected Scope:** 47, 52-59, 75, 437, 443
*   **Discrepancy Description:** hay cifras que no cuadran:
    *   la tabla de velocidad suma 93 s y no ~96;
    *   `tools/` tiene 18 scripts y no 19;
    *   `export_obsidian.py` tiene 48 funciones y no 52;
    *   son unos 20 los archivos que citan `export_obsidian`, y no 18;
    *   "Los tres modelos" no dice cuáles.
*   **Rationale:** son errores de datos.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:* comprobé tres de las cifras:
    *   `ls tools` da 18 archivos y `__pycache__`.
    *   `export_obsidian.py` tiene 48 `def` de primer nivel, y 52 si se cuentan las clases.
    *   `grep` encuentra 23 archivos de Python que citan `export_obsidian`.
*   ***Proposed Edit:***
    *   Location: tabla de 54-59.
    *   Change: añadir la fila "Resto | ~3 s".
    *   Location: 75.
    *   Change: "18 scripts".
    *   Location: 437.
    *   Change: lo cubre R21.
    *   Location: 443.
    *   Change: "los nombres que importan unos 20 archivos, contando las pruebas".
    *   Location: 47.
    *   Change: "Qwen3-ASR, pyannote y wav2vec2 tienen versiones ONNX, hechas por la comunidad".

### [R31] [`egm-design`, `egm-style`, `egm-structural`] - Severity: Nit
*   **Affected Scope:** varias líneas, una por viñeta.
*   **Discrepancy Description:** errores pequeños de contenido.
*   **Rationale:** son baratos de corregir y algunos pueden confundir al lector.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobé `pyproject.toml:8` ("with Whisper") y `:10` (`requires-python = ">=3.10"`).
*   ***Proposed Edit:*** cada viñeta da la línea y el cambio.
    *   **22-23** (design N1). "que ocupe menos" pasa a "medir cuánto ocupa y no descargar lo que no se usa".
    *   **36-37** (style N18, structural N7). "quitar Parakeet de la imagen; sigue como opción, con su propio entorno".
    *   **77-78** (style N14). `JARVIS_ROADMAP.md` sale de "Archivos que sobran" y pasa a "Archivos fuera de sitio".
    *   **119-131** (design N5). G1 suma una viñeta: "voiceid: `tools/eval_voiceid_loo.py` sigue en 97/97".
    *   **142** (style N21). "`ruff check` da 0 avisos en todo el repo, y lo corre el CI".
    *   **178-179** (style N20). "Probar un modelo más pequeño es otra tarea".
    *   **215-217** (structural N9, design N6). La pregunta de licencias suma: "Se resuelve en la Fase 1, y Risks & Limits dice qué se hace si una no lo permite."
    *   **233-239** (structural N8). Given: "una máquina con Linux y Docker, con GPU NVIDIA o sin ella".
    *   **Fase 2** (design N7). `pyproject.toml` deja de decir "with Whisper", y `requires-python` pasa a `>=3.13`, que es lo que se prueba.
    *   **411 y 471** (style N15, structural N6). Se usan las rutas nuevas, `tools/bench/eval_bench.py` y `tools/bench/names_check.py`.
    *   **414-418 y 455** (design N4). El modo CPU fija `asr` y `device` en la configuración, y el archivo `docker-compose.cpu.yml` vacía `NVIDIA_VISIBLE_DEVICES`. La Fase 5 comprueba en el log que corre en CPU.
    *   **519-520 y 627** (style N8). "Los sets públicos en español más usados son habla leída o de una sola persona por grabación, así que no prueban la diarización."
    *   **531-532 y 643-644** (style N6). "En el Mac, Qwen3 correría sobre torch con MPS, sin medir, y Whisper (CTranslate2) no usa su GPU".
    *   **682 y 691** (structural N1). "Additional Resources" y "Future Improvements" pasan a H2.
    *   **684-689** (structural N11). Las rutas pasan a ser enlaces relativos.

### [R32] [`egm-style`] - Severity: Nit
*   **Affected Scope:** varias líneas, una por viñeta.
*   **Discrepancy Description:** juicios subjetivos, coloquialismos, variantes de un mismo término, segunda persona y líneas de más de 80 columnas.
*   **Rationale:** son cosas de redacción.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** son baratos, y el documento va a ser público. Dejo fuera "No compite con el modo GPU" (405), porque el reescrito de 3d en R4 ya lo cambia.
*   ***Proposed Edit:*** cada viñeta da la línea y el cambio.
    *   **12.** "Hoy funciona:" pasa a "Hoy hace esto:".
    *   **28.** "Lo de hoy es el punto de partida" pasa a "El estado actual es el punto de partida".
    *   **49-50.** Se quita "A todo esto se suma lo que tiene que descargar alguien que lo instale desde cero"; ya lo cubre G3.
    *   **64.** "El código creció rápido y cuesta leerlo:" pasa a "La legibilidad:".
    *   **66 y 70.** Se quita "demasiado".
    *   **213.** "El costo oculto." pasa a "Lo que habría que reescribir."
    *   **223-226.** Se usa siempre "el agente de cliente", también en lugar de "el script".
    *   **267-269.** "choca" pasa a "da conflictos al mezclar".
    *   **307, 325 y 468.** Se usa siempre "elenco inventado".
    *   **406.** Se quita "reales".
    *   **421.** "Cuándo se cae" pasa a "Cuándo no sirve".
    *   **513-514.** Se quita "con el primer cambio hecho con prisa".
    *   **546-547.** Se quita "que es lo que diferencia a Jarvis".
    *   **598.** "lo más simple y seguro… una foto" se sustituye por el texto de R15b.
    *   **412 y 495.** Se cortan a 80 columnas.

### [R33] [`egm-structural`, `egm-style`] - Severity: Nit
*   **Affected Scope:** cabeceras, separadores, pseudotítulos, Pros y Cons en una línea, anclas, "Rechazado por el autor" repetido y la imagen solo para CPU.
*   **Discrepancy Description:** hallazgos de forma.
*   **Rationale:** la forma no es uniforme.
*   ***AI Suggestion:*** DECLINE
*   ***Justification:*** se quedan como están, por estos motivos:
    *   **Las H2 en inglés y "Rechazado por el autor" en cada alternativa.** Las pide la plantilla del diseño.
    *   **Los separadores, las negritas como pseudotítulo y los Pros y Cons en una línea.** No impiden leer el documento.
    *   **Las anclas duplicadas.** GitHub añade `-1` a la segunda, así que siguen funcionando.
    *   **La imagen solo para CPU.** Ya está en Future Improvements, con el motivo de dejarla fuera. Repetirla en las alternativas no aporta nada.
*   ***Proposed Edit:*** ninguno.

--------------------------------------------------------------------------------

## Trazabilidad

| Hallazgo | Tema |
|---|---|
| design-1-B1 | R1 |
| design-1-B2 | R2 |
| design-1-M1 | R5 |
| design-1-M2 | R3 |
| design-1-M3 | R9 |
| design-1-M4 | R6 |
| design-1-M5 | R7 |
| design-1-M6 | R8 |
| design-1-M7 | R18 |
| design-1-M8 | R17 |
| design-1-M9 | R10 |
| design-1-M10 | R11 |
| design-1-M11 | R12 |
| design-1-M12 | R13 |
| design-1-M13 | R14 |
| design-1-M14 | R15a, R15b |
| design-1-M15 | R19 |
| design-1-M16 | R16 |
| design-1-N1 | R31 |
| design-1-N2 | R15b |
| design-1-N3 | R29, R30 |
| design-1-N4 | R31 |
| design-1-N5 | R31 |
| design-1-N6 | R8, R31 |
| design-1-N7 | R28, R31 |
| structural-1-M1 | R16 |
| structural-1-M2 | R15a, R15b, R28 |
| structural-1-M3 | R21 |
| structural-1-M4 | R20 |
| structural-1-M5 | R3, R4 |
| structural-1-M6 | R22, R23 |
| structural-1-M7 | R5, R12 |
| structural-1-M8 | R8 |
| structural-1-N1 | R31 |
| structural-1-N2 | R33 |
| structural-1-N3 | R33 |
| structural-1-N4 | R33 |
| structural-1-N5 | R6, R29, R30 |
| structural-1-N6 | R11, R31 |
| structural-1-N7 | R31 |
| structural-1-N8 | R31 |
| structural-1-N9 | R25, R31, R33 |
| structural-1-N10 | R32, R33 |
| structural-1-N11 | R31, R33 |
| structural-1-N12 | R12 |
| style-1-B1 | R3 |
| style-1-B2 | R4 |
| style-1-M1 | R5 |
| style-1-M2 | R22 |
| style-1-M3 | R2 |
| style-1-M4 | R6 |
| style-1-M5 | R11 |
| style-1-M6 | R12 |
| style-1-M7 | R20 |
| style-1-M8 | R24 |
| style-1-M9 | R27 |
| style-1-M10 | R25 |
| style-1-M11 | R29 |
| style-1-M12 | R26 |
| style-1-M13 | R23 |
| style-1-M14 | R28 |
| style-1-M15 | R10 |
| style-1-M16 | R8 |
| style-1-N1 | R30 |
| style-1-N2 | R5 |
| style-1-N3 | R21, R30 |
| style-1-N4 | R18 |
| style-1-N5 | R17 |
| style-1-N6 | R31 |
| style-1-N7 | R15b |
| style-1-N8 | R31 |
| style-1-N9 | R32 |
| style-1-N10 | R28 |
| style-1-N11 | R32 |
| style-1-N12 | R32 |
| style-1-N13 | R30, R32 |
| style-1-N14 | R31 |
| style-1-N15 | R31 |
| style-1-N16 | R15b, R33 |
| style-1-N17 | R32 |
| style-1-N18 | R31 |
| style-1-N19 | R18 |
| style-1-N20 | R31 |
| style-1-N21 | R31 |


================================================================================

Status: resolved

# Etapa 9: resolución del plan detallado

**Fecha:** 2026-12-22.

**Resolución (2026-12-22):**

*   **Decisión del autor:** D6 = A. Se publican todos los modos tal como están.
*   **Qué se aplicó:** "auto accept". La copia pasó entera al documento, con D6 aplicada:
    *   la línea D6 en "Decisiones del autor";
    *   la Alternativa M, después de la L;
    *   la nota de qué está medido, en el README de la Fase 2;
    *   el extra `mac` en el paso 9 de la Fase 6.

    S9-R16 (la parte del español, CONTEST) y S9-R31 (DECLINE) no cambian nada.
*   **El documento queda así:** 2.414 líneas. La parte de diseño va de la 1 a la 1054, y el plan detallado empieza en la 1055.
*   **Las líneas que cita este informe** son las de la copia antes de aplicar D6. Sobre el documento final se mueven:

    | Líneas citadas | Desplazamiento |
    |---|---|
    | Hasta la 336 | ninguno |
    | De la 337 a la 540 | 6 más |
    | De la 541 a la 955 | 7 más |
    | De la 956 a la 1640 | 19 más |
    | De la 1641 a la 1690 | 22 más |
    | Desde la 1691 | 20 más |

**Qué entra.** Dos grupos de hallazgos:

*   Los 95 de la etapa 9 (`implementation_readiness_report.md`): 34 de `egm-implementation-readiness`, 31 de `egm-codebase-details` y 30 de `egm-style`. Revisan el plan detallado (936-1418).
*   Los 23 de la etapa 8 (`intermediate_zoom_out_report.md`): B1, M1-M10 y N1-N12. Revisan la parte de diseño (1-935).

Se agrupan en 32 temas (S9-R1 a S9-R32). La tabla del final dice en qué tema está cada hallazgo.

**Dónde está la propuesta.** Es una copia completa del diseño, `PLAN-staged.md`, en la carpeta temporal de esta sesión. La ruta está en el chat. La copia ya tiene aplicados todos los temas PROPOSE FIX. Falta la Decisión D6. El documento real no cambió. Para ver los cambios:
`diff -u docs/designs/PLAN-optimizar-y-publicar.md <copia>`.

**Cómo cambia el documento:**

| Parte | Hoy | En la copia |
|---|---|---|
| Diseño | 1-935 | 1-1035 |
| Plan detallado | 936-1418 (483 líneas) | 1036-2394 (unas 1.360 líneas) |

*   **El plan detallado se reescribió entero.** Los arreglos tocaban casi cada entrada, y la mitad de las tareas no existían.
*   **Crece casi al triple** porque ahora tiene una entrada por archivo y las órdenes exactas, que es lo que pedían los tres revisores.
*   **Las líneas de este informe** son las de la copia. Si apruebas la copia, pasan a ser las del documento.

| Categoría | Temas |
|---|---|
| PROPOSE FIX | 29 |
| CONTEST | 1 (una parte de M6 de la etapa 8) |
| DECLINE | 1 (N10 de la etapa 8) |
| ESCALATE | 1 (la Decisión D6) |

**Lo que comprobé en el código durante la resolución,** además de lo que ya dice `implementation_readiness_report.md`:

*   **El wav2vec2 en español no viene de Hugging Face.** `whisperx/alignment.py:32-36` lo toma de torchaudio (`VOXPOPULI_ASR_BASE_10K_ES`), así que el modo sin red no lo bloquea. Ver S9-R16.
*   **El modelo ONNX de Qwen3 cambió de sitio.** Ahora está en `OpenVoiceOS-Model-Exports/qwen3-asr-1.7b-onnx`. Necesita una rama de onnx-asr (PR #3 de TigreGotico/onnx-asr), porque la 0.13.0, la última publicada, no tiene el tipo `speech-llm`. El modelo no acepta contexto, y el int8 falla con frases largas. Ver S9-R18.
*   **El reparto de `cli.py` no tiene ciclos.** Un script AST sobre `main()` da las 16 variables que comparten la preparación y el cierre, y qué parte llama a cada función auxiliar. El reparto de `export_obsidian.py`, con `inputs.py`, tampoco tiene ciclos. Ver S9-R9 y S9-R10.
*   **El ejemplo de AMI.** IB4003, de 31:00 a 33:00, tiene 4 hablantes, que hablan 63, 42, 37 y 19 s.
*   **Hay cuatro problemas nuevos,** que no encontró ningún revisor. Ver S9-R13, S9-R22 y S9-R32:
    *   el repo privado se llama `<owner>/jarvis`, así que el público no puede llamarse igual sin antes renombrarlo;
    *   `docker compose config` imprime los secretos;
    *   el clon público no tiene el hook `pre-push`;
    *   una parte de un nombre del catálogo es también una palabra común en español («dan»). Buscada sin distinguir mayúsculas, haría fallar la prueba en casi cualquier doc en español.

--------------------------------------------------------------------------------

## Decisiones que te tocan

### Decisión D6 — Qué modos se publican (S9-R26; etapa 8 M10; etapa 5 M3)

El servidor y los dos lanzadores en modo cliente usan un solo camino:

*   el cliente graba (`--record-only`);
*   el servidor transcribe con `--mode single --diarize whisperx`.

Es el único camino que mide el bench. Además hay modos que ningún lanzador usa en modo cliente:

*   la transcripción en vivo por trozos (`--mode batch`, el valor por defecto);
*   Whisper con MLX en el Mac (`--whisper-backend mlx`, `jarvis/whisper_backends/mlx.py` y el extra `mac`);
*   la diarización `--diarize pyannote` al cerrar.

El flujo todo local del Mac usa los dos primeros. Ese flujo corre con `JARVIS_LOCAL=1`, o cuando el cliente no está configurado (`scripts/jarvis-record-macos:118-136`).

Las dos opciones tienen el mismo nivel de detalle, y ninguna va por defecto.

*   **A. Se publican todos los modos tal como están.**
    *   **Cómo funciona.** No se borra código. La Fase 4 mueve todos los modos a `record_session.py`, como dice la copia. El README dice que solo el camino del servidor está medido, y que los otros modos se ofrecen sin medir. Se añade la Alternativa M, "Recortar los modos que no se miden", rechazada por el autor con el motivo de abajo.
    *   **Qué cuesta.** Nada ahora. Después, mantenerlos en público: cada issue sobre MLX o sobre `--mode batch` es tuyo.
    *   **Cuándo falla.** Un usuario elige un modo sin medir y obtiene peor calidad, o se le rompe. El README avisa, pero el fallo llega como issue. La Fase 4 tiene que partir y probar más código: el transcriptor en vivo forma parte de `prepare_recording`.
*   **B. Se borran en la Fase 2, antes de partir los archivos.**
    *   **Cómo funciona.** Se borran:
        *   `--mode batch` y el transcriptor en vivo;
        *   `--whisper-backend mlx`, `jarvis/whisper_backends/mlx.py` y el extra `mac`;
        *   el flujo todo local del Mac (`BACKEND_FLAGS` y `JARVIS_LOCAL=1` en `scripts/jarvis-record-macos`);
        *   la opción `--diarize pyannote`.

        Se quedan:
        *   `jarvis/diarize_pyannote.py`, porque lo usan `voiceid.py` y `diarize_whisperx.py`;
        *   el flujo local de Linux (`JARVIS_LOCAL=1` en `jarvis-record-linux`), que corre el mismo runner que el servidor.

        La Fase 2 gana una entrada con la lista exacta y sus pruebas, y la Fase 4 parte menos código.
    *   **Qué cuesta.** Una entrada más en la Fase 2, y revisar qué pruebas cubren esos modos. Antes de borrar, `git grep` comprueba que ningún lanzador ni doc los usa.
    *   **Cuándo falla.** Necesitas transcribir en el Mac sin el PC. Por ejemplo, en el viaje del 2026-12-26 con el PC apagado o sin red, el Mac solo graba, y la sesión espera en la carpeta de salida hasta que vuelve el servidor. Tampoco queda nada para quien solo tiene un Mac, y eso es coherente con D5, que ya rechazó el Mac como servidor.

### Un supuesto que puedes cambiar: el usuario de GitHub (S9-R14; etapa 8 N7)

La copia supone que el repo público vive en tu misma cuenta de GitHub. Por eso el usuario de GitHub no entra en la lista privada, y solo las URL para clonar pasan a un marcador hasta la Fase 6. Si vas a publicar desde otra cuenta u organización, el usuario entra en la lista privada y en el mapa, y no cambia nada más.

--------------------------------------------------------------------------------

## Prioritized Findings & AI Suggestions

### [S9-R1] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Blocker
*   **Affected Scope:** el plan detallado entero (936-1418), frente a la parte de diseño (297-705).
*   **Discrepancy Description:** los tres revisores de la etapa 9 y la etapa 8 coinciden. El plan no implementa lo que añadió la resolución de la etapa 7, y en seis puntos dice lo contrario que el diseño. Las 17 filas de la tabla de la etapa 8 (B1) están todas.
*   **Rationale:** quien programe tiene que elegir entre dos versiones, o inventar tareas enteras.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobé cada fila contra el código, y ninguna es falsa. Parchear entrada por entrada habría dejado restos de la versión anterior, como la etiqueta `main-1a912c1` o el `literal==>`, así que el plan se reescribió.
*   ***Proposed Edit:***
    *   Location: 936-1418.
    *   Change: se sustituye por el plan de la copia (1036-2394). Cada fase tiene un apartado "Fuera del repo", con pasos numerados y órdenes, y después una entrada por archivo con su motivo. Cada tema de abajo dice qué entrada lo resuelve.

### [S9-R2] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Blocker
*   **Affected Scope:** Fase 0 (diseño 371-405; plan 942-955).
*   **Discrepancy Description:** `docker-compose.yml:16` fija `image: jarvis-server:latest`. Un `docker compose build` en el worktree le pone esa etiqueta a la imagen nueva, y con `restart: unless-stopped` producción correría el código del worktree. La etiqueta `main-1a912c1` (948) no lo evita, y ningún paso la usa.
*   **Rationale:** rompe G6 en cuanto se construye la primera imagen de prueba.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** basta con `JARVIS_IMAGE_TAG`. `JARVIS_QUEUE_DIR` sobra, como dice la etapa 8 en N1: con otro `JARVIS_HOME`, la cola ya es otra, porque el montaje de `docker-compose.yml:36` la sigue. Además, fijar la variable sin cambiar el montaje dejaría la cola dentro del contenedor.
*   ***Proposed Edit:***
    *   Diseño, Fase 0, "La etiqueta de la imagen" (copia 396-402): se quita `JARVIS_QUEUE_DIR`.
    *   Plan, Fase 0, entrada 2 (copia 1111-1123): `docker-compose.yml`, con la línea exacta y la comprobación `docker compose --env-file … config --images`.
    *   Se borra la línea de la etiqueta `main-1a912c1`.

### [S9-R3] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Blocker
*   **Affected Scope:** diseño 64-67 y 399-405; plan 950-955 y 1181; diseño 904-906.
*   **Discrepancy Description:** el diseño pide, en `1a912c1`, tres corridas, el tiempo de cada fase separando la carga del proceso, y los picos de VRAM y RAM de cada fase. El código no da nada de eso, y el plan pide una sola fila. "8 GB de VRAM" (1181) es una cifra puesta antes de medir.
*   **Rationale:** sin las tres corridas no se puede aplicar G2. 3e necesita los picos para decidir, y el README y `gpu_min_free_gb` dependen de ellos.
*   ***AI Suggestion:*** PROPOSE FIX, con otro arreglo que el que piden readiness B2 y codebase B2.
*   ***Justification:*** readiness y codebase piden instrumentar el runner y el bench con columnas nuevas. Eso cambia el código antes de medir, y las filas ya no serían de `1a912c1`. Se adopta el arreglo de la etapa 8 en M5:
    *   **Sin código nuevo.** Son tres corridas del bench actual.
    *   **Los segundos por fase** ya están en `timings`, dentro de cada `hyp.json`.
    *   **La VRAM** se mide desde fuera, con `nvidia-smi … -lms 500`. Ve también el subproceso de Qwen3, que un contador dentro del runner no vería.
    *   **La RAM** se mide con `/usr/bin/time -v`, que da el proceso más grande.
    *   **Cargar frente a procesar** se quita, porque ninguna decisión depende de esa separación: el diseño ya deja fuera la carga de librerías (590-592).
*   ***Proposed Edit:***
    *   Diseño, The Problem (copia 64-66): se quita "el desglose no separa cuánto tarda en cargar…".
    *   Diseño, Fase 0, "Las mediciones base" (copia 384-395).
    *   Plan, Fase 0, "Fuera del repo", paso 4 (copia 1071-1104): las órdenes, cómo se guarda cada `hyp.json` y qué sale de cada archivo. Las filas 2 y 3 salen `-dirty`, y la etiqueta dice qué corrida es cada una.
    *   Plan, Fase 3, entrada 14: el README y `gpu_min_free_gb` usan el pico medido. La cifra "8 GB" se quita.

### [S9-R4] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`] - Severity: Blocker
*   **Affected Scope:** diseño 434-451 y 896-897; plan 957-1099 (no hay entradas).
*   **Discrepancy Description:** no hay tarea para:
    *   `env_file` con `required: false`;
    *   `TZ:-UTC`;
    *   la carpeta de audio por defecto;
    *   `docker-compose.tailscale.yml`;
    *   `.env.example`;
    *   `SECURITY.md`;
    *   lo que el README tiene que pedir.
*   **Rationale:** el CUJ 2 y la instalación limpia fallan en otra máquina.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobé `docker-compose.yml` línea por línea: 25 (TZ), 32-33 (`env_file`), 42 (audio) y 43 (socket). `.env.example` tiene hoy la ruta real del autor.
*   ***Proposed Edit:***
    *   Plan, Fase 1, entradas 8, 9, 10 y 12 (copia 1411-1477), con su comprobación: `JARVIS_TOKEN=x JARVIS_HOME=/tmp/… docker compose config --quiet` sale con 0, sin secretos ni Tailscale.
    *   Plan, Fase 2, entrada 7: el README pide Compose 2.24, el NVIDIA Container Toolkit y la VRAM medida, y crea las carpetas con `mkdir -p` antes del primer `up`. Si no existen, Docker las crea como root.
    *   Diseño, Fase 1, `SECURITY.md` (copia 489-491).

### [S9-R5] [`egm-implementation-readiness`, `egm-style`, `egm-zoom-out`] - Severity: Blocker
*   **Affected Scope:** diseño 477-480, G5 y CUJ 2; plan sin entrada.
*   **Discrepancy Description:** el plan no dice qué reunión se usa, qué tramo, con qué orden se corta, qué dice la atribución ni cómo sube el audio una persona nueva.
*   **Rationale:** sin el audio, ni la instalación limpia ni el CUJ 2 se pueden hacer.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** el tramo se eligió con `ref.json`: IB4003, de 1860 a 1980 s, con 4 hablantes y unas 500 palabras. Una persona que solo tiene el servidor sube el audio con «Importar una grabación» del panel (`templates/panel.html:30-40`, `POST /import`).
*   ***Proposed Edit:***
    *   Diseño, CUJ 2 (copia 278-282).
    *   Diseño, Fase 1, "El audio de ejemplo" (copia 498-502).
    *   Plan, Fase 1, entrada 11 (copia 1453-1466): la orden `ffmpeg` y el texto de `ATTRIBUTION.md`.
    *   Plan, Fase 2, entrada 7: "First recording".

### [S9-R6] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-zoom-out`] - Severity: Blocker
*   **Affected Scope:** diseño 615-618; plan sin entrada ni comprobación.
*   **Discrepancy Description:** faltan la orden, las sesiones, los vaults y el criterio. "Si una nota lleva la fecha, se quita" es una condición que nunca se da.
*   **Rationale:** es la única prueba de la regla 1 para el cambio de estructura que más riesgo tiene.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobado en el código:
    *   `--export-obsidian-all` acepta `--vault`.
    *   La exportación solo escribe en el vault.
    *   `export_obsidian.py` no usa `datetime`, así que no escribe la fecha.

    Exportar todas las sesiones, y no 20, cuesta lo mismo y cubre más.
*   ***Proposed Edit:***
    *   Diseño, Fase 4, "Salida idéntica" (copia 673-676).
    *   Plan, Fase 4, entrada 8 (copia 2073-2090): las tres órdenes y el `diff -r` vacío.
    *   Verification Plan.

### [S9-R7] [`egm-codebase-details`, `egm-implementation-readiness`, `egm-style`] - Severity: Blocker
*   **Affected Scope:** plan 970-972, 1015-1066 y 1066 (`config.toml.proposed`).
*   **Discrepancy Description:** al cerrar la Fase 1, el propio guardián falla en la máquina del autor, por cuatro cosas:
    *   `config.toml.proposed` tiene nombres reales;
    *   el plan escribe la ruta personal real;
    *   su ejemplo de errata es un nombre del catálogo;
    *   a la lista le faltan `docs/designs/**`, el `.html` y el `.json` de `docs/adr/`, y un informe de `docs/adr/review/`.
*   **Rationale:** el hook `pre-push` bloquearía todo push, y en la Fase 6 el árbol cambiaría al reescribir.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** comprobado. La copia no escribe ningún nombre del catálogo ni la ruta real.
*   ***Proposed Edit:***
    *   Plan, Fase 1, entrada 4 (copia 1293-1350): la lista sale de la salida de la prueba, e incluye lo que faltaba.
    *   Plan, Fase 1, entrada 5 (copia 1351-1361): `config.toml.proposed` se borra en la Fase 1, después de comprobar con `tomllib` que sus claves están en `config.example.toml`.
    *   Diseño, Fase 2, "Archivos fuera de sitio" (copia 517-521).

### [S9-R8] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Blocker
*   **Affected Scope:** diseño 652-705; plan 961-978 y 1375-1384.
*   **Discrepancy Description:**
    *   **Faltan pasos:** comprobar la clave, buscar las variantes, el clon, `--replace-message`, los nombres de archivo y la comprobación del árbol.
    *   **El formato se contradice:** el plan dice `literal==>`, y el diseño `regex:\b…\b`.
    *   **El orden no sirve:** los identificadores se traducen antes de comprobar el árbol.
    *   **El mapa de commits:** guarda los hashes enteros, y `results.tsv` los cortos.
    *   **La comparación por erratas que cita no existe.**
*   **Rationale:** la reescritura del historial es el riesgo principal de la tarea (NFR).
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** se adopta la etapa 8 en N6. El mapa se arma y se aplica a los archivos en la Fase 1, con la misma herramienta que la Fase 6 (`git filter-repo --replace-text` sobre un clon). Así el árbol final de la Fase 6 es idéntico por construcción. Tres detalles:
    *   **El formato** es `regex:(?<!\w)Nombre(?!\w)==>Inventado`. No se usa `\b`, porque no corta después de una letra con tilde, como en «José».
    *   **Las variantes** se buscan con `SequenceMatcher ≥ 0,8`, la misma inicial y 4 letras o más. Con ese umbral entra una letra de más, de menos o cambiada.
    *   **Los identificadores** se cambian buscando cada palabra hexadecimal de 7 a 40 caracteres como prefijo en `commit-map`.
*   ***Proposed Edit:***
    *   Diseño, Fase 1, "Un mapa de reemplazos" (copia 418-430).
    *   Diseño, Fase 6, pasos 4-7 (copia 747-778).
    *   Plan, Fase 1, pasos 2 y 3 de "Fuera del repo" (copia 1150-1214).
    *   Plan, Fase 6, pasos 4-7 (copia 2247-2293).

### [S9-R9] [`egm-codebase-details`, `egm-implementation-readiness`, `egm-style`] - Severity: Blocker
*   **Affected Scope:** diseño 596-603; plan 1297-1327.
*   **Discrepancy Description:**
    *   **El `try` es una espera de 2 líneas** (`cli.py:1951-1953`). Las 352 líneas que el plan llama "el bucle" son el `finally` (1954-2306).
    *   **Faltan modos.** `main()` despacha unas 22 ramas y 6 modos que corren antes de leer la configuración, y el plan no les da sitio.
    *   **Las cinco áreas de `parse_args`** no cubren unas 30 opciones.
    *   **Cambia una firma:** `parse_args(argv)` en vez de `parse_args()`.
    *   **Cita algo que no existe:** las "2 líneas que parchean `jarvis.cli`".
*   **Rationale:** si el cierre sale del `finally`, un segundo Ctrl+C pierde la sesión y no la entrega al servidor.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** dos comprobaciones con scripts AST:
    *   **Las variables que comparten la preparación y el cierre** son 16.
    *   **Las funciones auxiliares** se reparten sin ciclos según quién las llama. Solo `_apply_args` y `_interactive_pick_devices_macos` las usan dos partes, y van a `record_session.py`.

    Las opciones de `parse_args` van en bloques seguidos, así que once funciones en ese orden dejan la ayuda igual.
*   ***Proposed Edit:***
    *   Diseño, Fase 4, `jarvis/cli.py` (copia 644-658).
    *   Plan, Fase 4, entradas 1-4 (copia 1923-2021):
        *   la tabla de las once funciones con sus líneas;
        *   `run_early_mode` y `run_config_mode`;
        *   `RecordingRun` con sus 16 campos;
        *   `prepare_recording` (1651-1950), `run_recording` (1952-1953) y `finish_recording` (1955-2306);
        *   `try: run_recording(run) finally: finish_recording(run)`;
        *   el reparto de las funciones auxiliares;
        *   `parse_args(argv=None)`;
        *   la comprobación de que `--help` y `vars(parse_args([]))` salen iguales.
    *   Se quita la frase de las "2 líneas".

### [S9-R10] [`egm-codebase-details`, `egm-implementation-readiness`, `egm-style`] - Severity: Blocker
*   **Affected Scope:** diseño 604-614; plan 1329-1354.
*   **Discrepancy Description:**
    *   **Import circular.** `meeting` y `architecture` se llaman entre sí a través de `_meeting_filename`, y `SessionInputs` se queda en la fachada.
    *   **`_update_index` va al sitio equivocado:** el plan lo manda a `ledger.py`, y el diseño a `index.py`.
    *   **Las cifras no cuadran.** La fachada no queda en "unas 600" líneas, y los archivos que la importan son 21, no 18.
*   **Rationale:** tal como está, el primer `import` del paquete da ImportError.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** codebase propone mover los nombres de archivo a `index.py` y usar `TYPE_CHECKING`. Un módulo nuevo, `inputs.py`, es más simple: lleva `SessionInputs`, `_load_session_inputs` y los dos nombres de archivo, e importa de `index.py`, que no lo importa a él. Comprobé con un script AST que el grafo de imports nuevo no tiene ciclos. La fachada queda en unas 770 líneas.
*   ***Proposed Edit:***
    *   Diseño, Fase 4, `jarvis/export_obsidian.py` (copia 659-672).
    *   Plan, Fase 4, entradas 5-7 (copia 2022-2072):
        *   la tabla de módulos, con las constantes;
        *   quién importa a quién;
        *   `__all__`, para que `ruff --fix` no borre las reexportaciones;
        *   los 21 archivos que importan la fachada.

### [S9-R11] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** diseño 484-499; plan 1103-1129.
*   **Discrepancy Description:**
    *   **El extra `dev` ya existe** (`pyproject.toml:46-49`), y el plan lo llama nuevo.
    *   **Faltan tres cambios en `pyproject.toml`:** borrar el extra `server`, borrar su comentario y subir `requires-python`.
    *   **Faltan tres archivos obsoletos:** `cuda.in`, `cuda.lock` y `whisperx.in`, y quitar sus menciones.
    *   **`client.in`** repite las dependencias de `pyproject.toml` (etapa 8, N4).
*   **Rationale:** G4 pide dos fuentes de dependencias. Con el plan de hoy quedarían tres.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:* `client.in` tiene las mismas tres líneas que `pyproject.toml:27-31`.** `uv pip install -e .` instala lo mismo.
*   ***Proposed Edit:***
    *   Diseño, la tabla de la Fase 2 (copia 509-515): `client.in` se borra.
    *   Plan, Fase 2, entradas 1-3 (copia 1502-1546), con cada mención que cambia: `requirements/README.md`, `setup.sh:146-151`, `Dockerfile.test-cpu:16`, `setup-macos.sh:108` y `CLIENTE-SERVIDOR.md:82,105`.

### [S9-R12] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** diseño 341 y 500-509; plan 1142-1160.
*   **Discrepancy Description:** mover el bench a `tools/bench/` rompe otras cosas:
    *   ocho scripts calculan la raíz del repo con `parent.parent`;
    *   `tests/test_eval_bench.py:70` depende de la ruta;
    *   los docstrings y `config.example.toml` citan la ruta vieja.
*   **Rationale:** hoy funcionan por la instalación editable, y por eso las pruebas no lo ven.
*   ***AI Suggestion:*** PROPOSE FIX, sin mover nada (etapa 8, N11).
*   ***Justification:*** `tools/README.md` ya separa los scripts por uso. Moverlos no aporta más, y cuesta ocho cambios de ruta, una prueba y varios docs.
*   ***Proposed Edit:***
    *   Diseño, el árbol del repo (copia 345-347).
    *   Diseño, G4 (copia 179-180).
    *   Diseño, Fase 2, "`tools/` por uso" (copia 522-534).
    *   Plan, Fase 2, entrada 5 (copia 1564-1580): tres grupos.

### [S9-R13] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** diseño 452-468; plan 980-1007 y 1128-1129.
*   **Discrepancy Description:** las dos partes describen el guardián distinto:
    *   **Mayúsculas:** el plan las distingue, y el diseño no.
    *   **Fuentes y modos:** no coinciden.
    *   **Falta el hook.**
    *   **No dice qué pasa sin las listas.**
    *   **Falla siempre en el historial,** porque `git log -p` imprime el correo de autor de cada commit (etapa 8, M8).
*   **Rationale:** es la protección principal contra el riesgo principal de la tarea.
*   ***AI Suggestion:*** PROPOSE FIX, con el arreglo de la etapa 8 en M8.
*   ***Justification:*** una prueba de pytest con `git grep -l -I -w -i -F -f` hace lo mismo que un script con dos modos, y con menos código. Cómo se comporta:
    *   **Se salta** si faltan las listas.
    *   **Falla** con `JARVIS_PRIVATE_SCAN=required`, que es lo que fija el hook.
    *   **Revisa el historial** con `--format=%B`, que deja fuera las cabeceras, y así no ve el correo de autor que G5 acepta.
    *   **Imprime solo los archivos.** Es más estricto que el "número de línea" que pedía style M3, así que esa parte se declina.
    *   **El número de serie del casco** entra en la lista privada (etapa 8, N3).
    *   **La regla de CONTRIBUTING** desaparece, porque quien no tiene las listas no puede cumplirla (codebase N8).
    *   **Nuevo, del orquestador.** Al pasar la prueba sobre la copia, el verbo «dan» coincide con una parte de un nombre del catálogo. Con la exclusión `!` del plan anterior, ese nombre dejaría de vigilarse. En la copia, una línea `!palabra` pasa esa palabra a una segunda lista, que se busca distinguiendo mayúsculas: «dan» no salta, y el nombre escrito con mayúscula sí. La prueba propia comprueba los dos casos.
*   ***Proposed Edit:***
    *   Diseño, Fase 1, "Un guardián…" (copia 465-483).
    *   Plan, Fase 1: la lista privada (paso 1 de "Fuera del repo", copia 1128-1149), la entrada 1 (`tests/test_no_private_data.py`, copia 1234-1277), la entrada 2 (el hook, copia 1278-1285) y el paso 4 de "Fuera del repo" (`core.hooksPath`; hoy no hay hooks activos, así que no se pierde ninguno).

### [S9-R14] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** diseño 414-417 y 655-664; plan 961-978.
*   **Discrepancy Description:**
    *   **Faltan categorías en el mapa:** workstreams, hubs, títulos, máquinas, el identificador de la app de macOS y la clave.
    *   **Faltan los marcadores exactos.**
    *   **`/home/user`** no coincide con `/home/<usuario>`.
    *   **Falta la regla del orden alfabético** (codebase N7).
    *   **El mapa mezcla nombres y personas** (style N14).
    *   **El usuario de GitHub** (etapa 8, N7).
*   **Rationale:** un dato sin marcador fijo hace que la Fase 1 y la Fase 6 den resultados distintos.
*   ***AI Suggestion:*** PROPOSE FIX. La parte del usuario de GitHub depende de un supuesto (ver "Decisiones que te tocan").
*   ***Justification:***
    *   **Los nombres inventados empiezan por la misma letra** que los reales, porque `index.py:438` ordena por nombre.
    *   **El usuario de GitHub no se quita,** porque el repo público vive en esa cuenta. Por eso codebase M1, que pide añadirlo a la lista privada, se declina en esa parte.
    *   **Las URL para clonar pasan a un marcador** hasta la Fase 6.
*   ***Proposed Edit:***
    *   Diseño, Fase 1, "Lo que también se limpia" (copia 411-417).
    *   Plan, Fase 1, paso 2 de "Fuera del repo" (copia 1150-1197): qué cubre, los marcadores y las reglas para los nombres inventados.

### [S9-R15] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** plan 1381, frente a diseño 373-375.
*   **Discrepancy Description:** el plan revoca la clave en la Fase 6, y el diseño en la Fase 0.
*   **Rationale:** mientras tanto, la clave sigue activa y está en GitHub.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** —
*   ***Proposed Edit:***
    *   Plan, Fase 0, paso 1 de "Fuera del repo" (copia 1059-1063): con la orden `curl` que tiene que dar 401. La clave no se escribe en ningún archivo.
    *   Plan, Fase 6, paso 1: solo la comprobación.

### [S9-R16] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** diseño G3 (164-167) y 3a (539-549); plan 1223-1231.
*   **Discrepancy Description:**
    *   **Falta la tarea del arreglo de la caché.**
    *   **Una trampa.** Si se importa `huggingface_hub` antes de la política sin red, `HF_HUB_OFFLINE` deja de tener efecto, porque la librería lo lee al importarse (`voiceid.py:556-560`).
    *   **Se mide de menos** con un `HF_HOME` vacío en vez de un HOME vacío.
    *   **La reserva no se puede descargar.** El runner trabaja 30 días sin red después de la primera corrida, así que en una instalación nueva la reserva no se descarga cuando hace falta (etapa 8, M6).
*   **Rationale:** el CUJ 2 falla en la primera reunión en la que Qwen3 se quede sin memoria.
*   ***AI Suggestion:*** PROPOSE FIX para la caché y para turbo. CONTEST para el español.
*   ***Justification:***
    *   **Caché y turbo.** El runner lee la carpeta de las variables de entorno sin importar la librería. Además cuenta turbo entre los modelos que necesita (`mobiuslabsgmbh/faster-whisper-large-v3-turbo`, el mismo que `faster_whisper.utils._MODELS`), y lo descarga en la primera corrida con red. G3 pasa a decir "la configuración por defecto y su reserva". Son las dos opciones que dio la etapa 8, juntas.
    *   **CONTEST, el español.** La etapa 8 dice que "su wav2vec2 viene de Hugging Face". Es falso: `whisperx/alignment.py:32-36` lo toma de torchaudio (`VOXPOPULI_ASR_BASE_10K_ES`), que se descarga a la caché de torch y no mira `HF_HUB_OFFLINE`. No hace falta cambiar nada para el español.
*   ***Proposed Edit:***
    *   Diseño, G3 (copia 163-167).
    *   Diseño, 3a (copia 565-584).
    *   Plan, Fase 3, entradas 1-4 (copia 1686-1739): `hf_hub_cache_dir()`, `_required_repos`, `WHISPER_REPOS`, `_prefetch_whisper` y sus pruebas.
    *   La medida pasa a la instalación limpia de la Fase 6, con un HOME vacío.

### [S9-R17] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** diseño 550-553; plan 1233-1256.
*   **Discrepancy Description:**
    *   **Falta el lote mayor.**
    *   **La prueba no se puede escribir contra `main()`,** porque importa whisperx.
    *   **El cambio a `eval_bench.py` sobra.**
    *   **No dice cuántas corridas.**
    *   **No queda claro qué envuelve el autocast.**
*   **Rationale:** sin estos datos, quien implementa tiene que decidir la medida.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:***
    *   **`eval_bench.py` ya pasa al runner** lo que va después de `--` y lo guarda en `runner_args` (`eval_bench.py:479-483`, 388).
    *   **El lote de pyannote** está hoy en 32.
    *   **El autocast envuelve toda la llamada** de pyannote, y los embeddings son el 95 % de ella.
*   ***Proposed Edit:***
    *   Diseño, 3b (copia 585-589).
    *   Plan, Fase 3, entradas 5-6 (copia 1740-1767): `--embedding-batch-size` (64 y 128), `--diarize-precision`, `_diarize_context(device, precision)` y sus pruebas. Al decidir, las opciones se borran.

### [S9-R18] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** Open Questions (243-245), diseño 3c (554-559); plan 1258-1273.
*   **Discrepancy Description:**
    *   **"La misma interfaz que Parakeet, con `--lang`" es falso.**
    *   **El runner necesitaría cambios:** `choices`, el préstamo de las librerías de CUDA y la etiqueta.
    *   **"Si cumple, se queda"** deja en `main` un backend que la imagen no puede usar (etapa 8, M9).
*   **Rationale:** una medición acaba cambiando el código de producción.
*   ***AI Suggestion:*** PROPOSE FIX, con el arreglo de la etapa 8 en M9.
*   ***Justification:***
    *   **El script de bench escribe segmentos.** El runner los alinea y los diariza con `--asr-segments`, que ya existe, y `eval_bench.py score --hyp-name` los puntúa, como las filas 13-15 de `results.tsv`. No se toca el runner.
    *   **Lo comprobé en Hugging Face y PyPI:**
        *   el repo se movió;
        *   hace falta la rama del PR #3, porque la 0.13.0 no carga el modelo;
        *   hay que usar fp32;
        *   el modelo no acepta contexto, así que el chequeo de nombres no se mide.
    *   **onnxruntime-gpu va en 1.23.2,** por el motivo que da `PLAN-mejoras-anarlog.md:158`.
    *   **Una fila de `score` deja `runner_s` en 0,** así que el tiempo del ASR va en la etiqueta.
*   ***Proposed Edit:***
    *   Open Questions (copia 244-248).
    *   Diseño, 3c (copia 590-599).
    *   Plan, Fase 3, entrada 7 (copia 1768-1820).

### [S9-R19] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** diseño 3d (560-582); plan 1275-1293.
*   **Discrepancy Description:**
    *   **El contenedor puede ver la GPU.** Falta vaciar `NVIDIA_VISIBLE_DEVICES`, y la imagen lo pone en `all`.
    *   **No dice cómo llega la configuración al contenedor.**
    *   **El "bloque CPU" rompe dos cosas:** la prueba de los valores por defecto, y el TOML, que repetiría una cabecera.
    *   **Falta la plantilla de `configfile.py`.**
    *   **Dos cifras fijadas antes de medir:** "i7-13700K" y "24 hilos".
    *   **Qwen3 en CPU** no lo pide nadie.
    *   **No dice qué pasa si la CPU sale más de 0,2 puntos peor** (etapa 8, N9).
*   **Rationale:** sin vaciar la variable, el criterio "el log muestra que corrió en CPU" no está garantizado en el PC.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:***
    *   **Basta con `asr = "whisper"`.** `device = "auto"` ya elige la CPU cuando no hay GPU visible (`config.py:840-848`), y `compute_type` en `auto` da int8 en CPU. Por eso se declina, en style N14, fijar `compute_type`.
    *   **El comentario va en prosa,** en `[diarize.whisperx]`. No empieza por `clave =`, así que `tests/test_config_example_defaults.py` no lo lee como valor por defecto.
    *   **Si la CPU sale peor, se documenta y no bloquea,** porque la referencia usa fp16.
*   ***Proposed Edit:***
    *   Diseño, 3d (copia 600-623).
    *   Plan, Fase 3, entradas 8-10 (copia 1821-1855).

### [S9-R20] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** diseño 3e (583-589); en el plan no aparece.
*   **Discrepancy Description:**
    *   **No hay tarea, mecanismo, regla ni prueba.**
    *   **"No cambia la calidad" no es cierto** si Qwen3 se queda sin memoria, porque entonces pasa a Whisper.
    *   **La regla de los picos** usa picos de antes de 3b.
    *   **No dice qué pasa en CPU,** ni cómo distingue la fila del bench el modo en paralelo.
*   **Rationale:** es el mayor ahorro posible, y el único cambio que añade un segundo camino al runner.
*   ***AI Suggestion:*** PROPOSE FIX, en la versión mínima de la etapa 8 (M4).
*   ***Justification:***
    *   **Qwen3 ya corre en un subproceso,** así que basta con arrancarlo con `Popen` y diarizar mientras tanto.
    *   **La regla** usa `torch.cuda.mem_get_info()`, que el runner ya puede llamar.
    *   **`--parallel-min-free-gb` vale 0 por defecto,** así que el camino de hoy no cambia hasta que se adopte.
    *   **Si Qwen3 falla en paralelo,** se repite en serie antes de pasar a Whisper.
*   ***Proposed Edit:***
    *   Diseño, 3e (copia 624-637).
    *   Plan, Fase 3, entradas 11-13 (copia 1856-1912): la medición de los picos, `start_external_asr` y `finish_external_asr`, `_asr_and_diarize` con las funciones inyectadas, y sus pruebas.

### [S9-R21] [`egm-implementation-readiness`, `egm-style`, `egm-zoom-out`] - Severity: Major
*   **Affected Scope:** diseño Fase 0 (377-398) y Fase 5 (620-650); plan 1367-1373; tabla de riesgos.
*   **Discrepancy Description:**
    *   **El reenvío.** No dice cómo se reenvían reuniones, ni qué se compara.
    *   **La grabación de prueba.** No dice cómo apunta al servidor de prueba, adónde va su nota, ni qué pasa si se pierde.
    *   **Las copias** se hacen en la Fase 0 y llegan viejas.
    *   **La GPU.** "Los dos servidores comparten solo la GPU" describe mal el fallo: Qwen3 pasa a Whisper en silencio (etapa 8, M2).
    *   **Al mezclar, producción pierde dos cosas,** Tailscale y la carpeta de audio, porque su `.env` no tiene `COMPOSE_FILE` ni `JARVIS_AUDIO_ARCHIVE` (etapa 8, M1).
    *   **Falta la copia de seguridad.**
    *   **"La memoria del proyecto"** no se explica.
*   **Rationale:** son los dos puntos que la etapa 8 da como más graves. Pueden cortar la grabación diaria, o hacer perder una reunión.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:***
    *   **Readiness M14 dice que la carpeta de salida no se puede cambiar. Eso no es del todo cierto:** `[client] outbox_dir` sí se lee (`settings.py:105-106`), y `default_config_path()` respeta `XDG_CONFIG_HOME`. Con eso, el cliente del worktree usa una configuración de prueba sin tocar la real.
    *   **El reenvío usa la carpeta de salida.** El cliente guarda cada sesión 7 días, y así llegan las dos pistas. «Importar una grabación», que proponía la etapa 8 en N2, solo sube una.
    *   **La comparación** es entre los pares (`speaker_id`, `text`) y las `matches` de voiceid de la sesión real.
    *   **La frase de "la memoria del proyecto"** se quita.
*   ***Proposed Edit:***
    *   Diseño, Fase 5 (copia 678-729). Lo del servidor de prueba pasa de la Fase 0 a la Fase 5, paso 4.
    *   Plan, Fase 5, pasos 4-6 (copia 2120-2204): las copias, la configuración de prueba con su comprobación, el `.env` del worktree, el reenvío, la grabación con `XDG_CONFIG_HOME` y `JARVIS_PYTHON`, la copia de seguridad, las dos líneas del `.env` de producción y el `diff` de `docker compose config`.
    *   Tabla de riesgos (copia 968-980): las filas 1 y 3 se corrigen, y se añaden la de la grabación que se pierde y la de la mezcla.

### [S9-R22] [`egm-implementation-readiness`, `egm-style`] y el orquestador - Severity: Major
*   **Affected Scope:** diseño 691-705; plan 1381-1384.
*   **Discrepancy Description:**
    *   **El plan solo dice** "borrar los worktrees viejos", sin esperar a la grabación de prueba.
    *   **Nuevo, del orquestador.** El repo privado se llama `<owner>/jarvis`, y GitHub no deja crear otro con ese nombre. Si se renombra el privado, GitHub redirige el nombre viejo al renombrado, pero solo hasta que otro repo toma ese nombre. Desde ese momento, un `git push` desde un clon viejo, como `assistant-cs` en el portátil, iría al repo público, con el historial privado.
*   **Rationale:** sería una filtración del historial entero, sin pasar por ninguna comprobación.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** `git remote -v` da `<owner>/jarvis`. El orden que lo evita es este: renombrar el privado, cambiar `origin` en cada clon y comprobarlo, y solo después crear el público. Si el público usa otro nombre, no hace falta nada.
*   ***Proposed Edit:***
    *   Diseño, Fase 6, pasos 8-9 (copia 779-797).
    *   Plan, Fase 6, pasos 8-9 (copia 2294-2350): cada máquina, con el `.venv` en su misma ruta, `git status` y `git log main..<rama>` antes de quitar cada worktree, y cuándo se borra cada clon viejo.
    *   Una fila nueva en la tabla de riesgos.

### [S9-R23] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`] - Severity: Major
*   **Affected Scope:** plan 1386-1412.
*   **Discrepancy Description:** al plan de verificación le faltan cosas:
    *   `--asr qwen3`;
    *   el archivo de nombres y las carpetas;
    *   las voces (97/97);
    *   G2 con la mediana y la dispersión;
    *   los criterios del modo CPU;
    *   la salida idéntica, el árbol idéntico y la ayuda igual;
    *   en la lista de lógica nueva, `JARVIS_TERMINAL` y 3c.
*   **Rationale:** sin estos datos, una validación puede pasar comparando con otra línea base.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** `eval_bench.py run` usa `whisper` por defecto (`eval_bench.py:499`), y `names.txt` es una sola línea separada por comas, que es justo lo que espera `--hotwords`.
*   ***Proposed Edit:***
    *   Plan, Fase 5, paso 3 (copia 2109-2119): las órdenes exactas.
    *   Verification Plan (copia 2351-2394): remite a G1, G2 y a cada paso.

### [S9-R24] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`] - Severity: Major
*   **Affected Scope:** plan 1128, 1163, 1176-1219 y 1215-1219.
*   **Discrepancy Description:**
    *   **La regla de CONTRIBUTING** contradice D3.
    *   **El aviso de idioma** no llega a `docs/designs/`, y no describe los informes de `review/`.
    *   **`requirements/base.in`** tiene comentarios en español.
    *   **Seis secciones del README no tienen sitio.**
    *   **`docs/ARCHITECTURE.md`** no nombra los ocho archivos grandes.
    *   **Los enlaces rotos de `docs/adr/`** no se aceptan por escrito.
    *   **Hay cifras viejas,** como "223 tests".
    *   **"Los docs de `docs/adr/` no se tocan"** se contradice con otras entradas.
*   **Rationale:** D3 y G4 quedan a medias.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** se usaron las secciones H2 del README de hoy, cada una con su línea.
*   ***Proposed Edit:***
    *   Plan, Fase 2, entradas 3 y 7-11 (copia 1526-1673):
        *   la regla copiada del diseño;
        *   la tabla de secciones;
        *   los ocho archivos con su nombre;
        *   el aviso: "Historical design record (designs, plans and their reviews)…";
        *   `base.in` en inglés;
        *   los enlaces rotos, aceptados por escrito.

### [S9-R25] [`egm-zoom-out`] - Severity: Major
*   **Affected Scope:** G5 (190-192), G6 (193-200) y Fase 5, pasos 5-6.
*   **Discrepancy Description:** el modo CPU y la instalación limpia bloquean la mezcla sin probar la grabación. La instalación en el mismo PC prueba menos de lo que dice (etapa 8, M7).
*   **Rationale:** alargan la vida de la rama, que es el costo que acepta la Alternativa L.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** —
*   ***Proposed Edit:***
    *   G5 y G6 (copia 190-201): pasan a la Fase 6, antes de subir.
    *   Diseño, Fase 6, pasos 2-3 (copia 733-746).
    *   Plan, Fase 6, pasos 2-3 (copia 2210-2246).
    *   *Risks & Limits*, Límites (copia 1004-1008): qué no prueba una instalación en el mismo PC.

### [S9-R26] [`egm-zoom-out`] - Severity: Major
*   **Affected Scope:** Fase 4 (594-603) y pyproject.
*   **Discrepancy Description:** no hay una decisión sobre qué modos se publican (etapa 8, M10, abierta desde la etapa 5).
*   **Rationale:** cada modo publicado es mantenimiento.
*   ***AI Suggestion:*** ESCALATE: la Decisión D6.
*   ***Justification:*** las dos respuestas se pueden defender, y una falla justo en el viaje.
*   ***Proposed Edit:***
    *   **Con A:**
        *   una línea D6 en "Decisiones del autor";
        *   la Alternativa M;
        *   una nota en el README (Fase 2, entrada 7).
    *   **Con B:**
        *   la línea D6;
        *   una entrada en la Fase 2, en el marcador `<!-- Decisión D6 -->` de la copia, con la lista de lo que se borra y sus pruebas;
        *   en la Fase 6, paso 9, se quita el extra `mac`.

### [S9-R27] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`, `egm-zoom-out`] - Severity: Nit
*   **Affected Scope:** plan 1072-1078; `scripts/jarvis-record-linux:36`, 114-117 y 247-250.
*   **Discrepancy Description:**
    *   **`JARVIS_TERMINAL`:** no dice el formato, y el título se parte en tres por sus espacios.
    *   **El número de serie del casco** sigue en el script.
    *   **"En tu máquina"** está en segunda persona.
    *   **`--title=…`** deja la orden a medias.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** el valor por defecto va en un array de bash, y la variable se lee con `read -ra`. El casco pasa a `JARVIS_PREFERRED_MIC` y `JARVIS_PREFERRED_MONITOR`, en `environment.d`. `PYBIN` respeta `JARVIS_PYTHON`, y la ruta de la configuración respeta `XDG_CONFIG_HOME`; los dos hacen falta para grabar desde el worktree.
*   ***Proposed Edit:*** Plan, Fase 1, entrada 6 (copia 1362-1398).

### [S9-R28] [`egm-implementation-readiness`, `egm-codebase-details`, `egm-style`] - Severity: Nit
*   **Affected Scope:** plan 1136-1140.
*   **Discrepancy Description:** el plan no dice qué es cada uno de los 9 avisos de ruff ni cómo se arregla.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** corrí `ruff check .`, y da 9 avisos:
    *   2 de orden de imports (I001);
    *   5 de `zip` sin `strict` (B905), que en todos los sitios tiene listas del mismo largo;
    *   2 de variables de bucle en una lambda (B023), en `silver_reference.py:135`.
*   ***Proposed Edit:*** Plan, Fase 2, entrada 4 (copia 1547-1563).

### [S9-R29] [`egm-implementation-readiness`, `egm-style`, `egm-zoom-out`] - Severity: Nit
*   **Affected Scope:** plan 1094-1099.
*   **Discrepancy Description:** gitleaks va a encontrar la clave de mayo en el historial privado. `fetch-depth` es una opción de `actions/checkout`.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** —
*   ***Proposed Edit:***
    *   Plan, Fase 1, entradas 13-14 (copia 1478-1499): `.gitleaksignore` con las dos huellas, que se borra en la Fase 6.
    *   Diseño, "Secretos" (copia 484-488).

### [S9-R30] [`egm-style`] - Severity: Nit
*   **Affected Scope:** el resto de los nits de estilo.
*   **Discrepancy Description:**
    *   "no tiene licencia válida";
    *   "está comprobado";
    *   frases repetidas;
    *   "lista suelta";
    *   "Se traducen con commit-map";
    *   la fila de 306 s sin su prueba;
    *   el CUJ 4 y `tools/`;
    *   los encabezados distintos;
    *   el pie que cita EGM.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** la reescritura los resuelve. La frase de los 306 s y el pie de EGM ya no están, y todas las fases usan el mismo encabezado, "Fuera del repo".
*   ***Proposed Edit:*** el plan de la copia.

### [S9-R31] [`egm-zoom-out`] - Severity: Nit
*   **Affected Scope:** plan 1329-1339 (etapa 8, N10).
*   **Discrepancy Description:** la tabla de las 41 funciones se queda vieja con cada arreglo que entra en `main`. Bastaría con la regla.
*   ***AI Suggestion:*** DECLINE
*   ***Justification:***
    *   **La tabla hace falta para implementar.** Sin ella, quien implementa tiene que decidir dónde va cada función, y eso es lo que el estándar de la etapa 9 prohíbe.
    *   **Su recuento ya no se queda viejo.** La Fase 5 trae `main` antes de partir.
    *   **La regla también está.** Una función nueva va con su tipo de nota.
    *   **Las cifras se corrigieron:** son 21 archivos, no 23, porque dos de los 23 nombran el módulo sin importarlo.
*   ***Proposed Edit:*** ninguno, aparte de lo que ya hace S9-R10.

### [S9-R32] [orquestador] - Severity: Nit
*   **Affected Scope:** plan nuevo, Fases 5 y 6.
*   **Discrepancy Description:** tres problemas que salieron al escribir el plan:
    *   **`docker compose config` imprime los secretos.** Guardarlo en `/tmp` lo deja legible para otros usuarios, como el que crea la instalación limpia.
    *   **Una fila de `score` deja `runner_s` en 0.**
    *   **El clon público no tiene el hook `pre-push`,** porque `core.hooksPath` no se copia al clonar.
*   ***AI Suggestion:*** PROPOSE FIX
*   ***Justification:*** —
*   ***Proposed Edit:***
    *   Plan, Fase 5, paso 6: las salidas van a `~/jarvis-backup-<fecha>/`, y se borran después del `diff`.
    *   Plan, Fase 3, entrada 7: el tiempo va en la etiqueta.
    *   Plan, Fase 6, paso 7: la prueba de datos privados corre a mano antes de subir.

--------------------------------------------------------------------------------

## Trazabilidad de la etapa 9

| Hallazgo | Tema |
|---|---|
| readiness-1-B1 | S9-R2, S9-R21 |
| readiness-1-B2 | S9-R3 |
| readiness-1-B3 | S9-R4 |
| readiness-1-B4 | S9-R5 |
| readiness-1-B5 | S9-R6 |
| readiness-1-B6 | S9-R8 |
| readiness-1-M1 | S9-R15 |
| readiness-1-M2 | S9-R13 |
| readiness-1-M3 | S9-R14 |
| readiness-1-M4 | S9-R7 |
| readiness-1-M5 | S9-R11 |
| readiness-1-M6 | S9-R12 |
| readiness-1-M7 | S9-R16 |
| readiness-1-M8 | S9-R17 |
| readiness-1-M9 | S9-R18 |
| readiness-1-M10 | S9-R19 |
| readiness-1-M11 | S9-R20 |
| readiness-1-M12 | S9-R9 |
| readiness-1-M13 | S9-R10 |
| readiness-1-M14 | S9-R21, S9-R25 |
| readiness-1-M15 | S9-R23 |
| readiness-1-M16 | S9-R4, S9-R24 |
| readiness-1-M17 | S9-R22 |
| readiness-1-M18 | S9-R4 |
| readiness-1-N1 | S9-R17 |
| readiness-1-N2 | S9-R27 |
| readiness-1-N3 | S9-R28 |
| readiness-1-N4 | S9-R29 |
| readiness-1-N5 | S9-R24 |
| readiness-1-N6 | S9-R21 |
| readiness-1-N7 | S9-R19 |
| readiness-1-N8 | S9-R24 |
| readiness-1-N9 | S9-R24 |
| readiness-1-N10 | S9-R2 |
| codebase-1-B1 | S9-R2, S9-R4 |
| codebase-1-B2 | S9-R3, S9-R20 |
| codebase-1-B3 | S9-R10 |
| codebase-1-B4 | S9-R9 |
| codebase-1-B5 | S9-R7 |
| codebase-1-B6 | S9-R11 (a), S9-R18 (b), S9-R9 (c), S9-R12 (d) |
| codebase-1-M1 | S9-R13, S9-R14 |
| codebase-1-M2 | S9-R8 |
| codebase-1-M3 | S9-R11 |
| codebase-1-M4 | S9-R16 |
| codebase-1-M5 | S9-R17 |
| codebase-1-M6 | S9-R18 |
| codebase-1-M7 | S9-R19 |
| codebase-1-M8 | S9-R9 |
| codebase-1-M9 | S9-R10 |
| codebase-1-M10 | S9-R6 |
| codebase-1-M11 | S9-R4, S9-R5, S9-R15, S9-R24 |
| codebase-1-M12 | S9-R8 |
| codebase-1-M13 | S9-R23 |
| codebase-1-M14 | S9-R27 |
| codebase-1-N1 | S9-R28 |
| codebase-1-N2 | S9-R9 |
| codebase-1-N3 | S9-R3, S9-R19 |
| codebase-1-N4 | S9-R24 |
| codebase-1-N5 | S9-R12 |
| codebase-1-N6 | S9-R13 |
| codebase-1-N7 | S9-R14 |
| codebase-1-N8 | S9-R13 |
| codebase-1-N9 | S9-R13 |
| codebase-1-N10 | S9-R6 |
| codebase-1-N11 | S9-R19 |
| style9-1-B1 | S9-R4, S9-R5 |
| style9-1-B2 | S9-R2, S9-R3 |
| style9-1-M1 | S9-R7 |
| style9-1-M2 | S9-R8 |
| style9-1-M3 | S9-R13 |
| style9-1-M4 | S9-R15 |
| style9-1-M5 | S9-R11 |
| style9-1-M6 | S9-R24 |
| style9-1-M7 | S9-R7, S9-R8, S9-R24 |
| style9-1-M8 | S9-R16, S9-R17, S9-R19, S9-R20 |
| style9-1-M9 | S9-R18 |
| style9-1-M10 | S9-R3 |
| style9-1-M11 | S9-R9 |
| style9-1-M12 | S9-R10 |
| style9-1-M13 | S9-R23 |
| style9-1-M14 | S9-R21, S9-R22, S9-R8 |
| style9-1-N1 | S9-R27 |
| style9-1-N2 | S9-R21 |
| style9-1-N3 | S9-R8 |
| style9-1-N4 | S9-R24 |
| style9-1-N5 | S9-R24 |
| style9-1-N6 | S9-R30 |
| style9-1-N7 | S9-R30 |
| style9-1-N8 | S9-R11 |
| style9-1-N9 | S9-R28 |
| style9-1-N10 | S9-R11 |
| style9-1-N11 | S9-R29 |
| style9-1-N12 | S9-R9 |
| style9-1-N13 | S9-R9 |
| style9-1-N14 | S9-R14, S9-R17, S9-R18, S9-R19, S9-R23, S9-R27, S9-R30 |
| zoomout8-1-B1 | S9-R1 |
| zoomout8-1-M1 | S9-R21 |
| zoomout8-1-M2 | S9-R21 |
| zoomout8-1-M3 | S9-R21 |
| zoomout8-1-M4 | S9-R20 |
| zoomout8-1-M5 | S9-R3 |
| zoomout8-1-M6 | S9-R16 (turbo: PROPOSE FIX; español: CONTEST) |
| zoomout8-1-M7 | S9-R25 |
| zoomout8-1-M8 | S9-R13 |
| zoomout8-1-M9 | S9-R18 |
| zoomout8-1-M10 | S9-R26 |
| zoomout8-1-N1 | S9-R2 |
| zoomout8-1-N2 | S9-R21 |
| zoomout8-1-N3 | S9-R13, S9-R27 |
| zoomout8-1-N4 | S9-R11 |
| zoomout8-1-N5 | S9-R29 |
| zoomout8-1-N6 | S9-R8 |
| zoomout8-1-N7 | S9-R14 |
| zoomout8-1-N8 | S9-R17 |
| zoomout8-1-N9 | S9-R19 |
| zoomout8-1-N10 | S9-R31 |
| zoomout8-1-N11 | S9-R12 |
| zoomout8-1-N12 | S9-R5, S9-R3 |
