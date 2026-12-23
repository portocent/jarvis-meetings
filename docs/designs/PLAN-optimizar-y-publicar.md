> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Jarvis: optimizar sin perder calidad y preparar el código para publicarlo

*   **Autor:** Jacobo Porto
*   **Estado:** Proposed
*   **Fecha:** 2026-12-21

--------------------------------------------------------------------------------

## Overview

Jarvis graba reuniones, las transcribe en la GPU, dice qué persona dijo cada
palabra, resume la reunión con un LLM y la exporta a Obsidian. Hoy hace esto:

*   Transcribe con Qwen3-ASR, alinea cada palabra en el tiempo con wav2vec2 y
    asigna hablantes con pyannote.
*   El servidor corre en Docker, en el PC, con una cola. Si la GPU está
    ocupada, espera a que se libere.
*   El PC, el portátil y el Mac graban en modo cliente y entregan el audio al
    servidor.

Esta tarea tiene tres partes:

1.  **Optimizar:** medir cuánto ocupa, no descargar lo que no se usa y que vaya
    más rápido, sin que baje la calidad medida.
2.  **Ordenar:** que otra persona, o un agente, entienda el código sin ayuda.
3.  **Publicar:** dejarlo listo para un repo público en GitHub, sin claves ni
    datos personales, y con una instalación que funcione en otra máquina.

El estado actual es el punto de partida: lo que se cambie no puede romper la
grabación diaria. Por eso el trabajo se hace en un worktree aparte. `main` sigue
siendo lo que graba cada día hasta que el worktree pase la validación y se
mezcle.

## The Problem

**El tamaño.** El entorno local ocupa 7,6 GB. De eso, 6,3 GB son PyTorch y las
librerías de NVIDIA (CUDA 4,1 GB, torch 1,7 GB, triton 0,5 GB). La imagen del
servidor ya bajó de 24,3 a 13,5 GB, al pasar Qwen3 al entorno principal y quitar
Parakeet de la imagen. Parakeet sigue como opción, con su propio entorno. Los
modelos ocupan unos 6,8 GB:

| Modelo | Tamaño |
|---|---|
| Qwen3-ASR | 4,4 GB |
| Whisper turbo, de reserva | 1,6 GB |
| wav2vec2, inglés y español | 0,7 GB |
| pyannote | 0,1 GB |

Gran parte de ese tamaño viene de PyTorch, porque whisperx, pyannote y qwen-asr
lo necesitan. No es un costo fijo de Python. Qwen3-ASR, pyannote y wav2vec2
tienen versiones ONNX, hechas por la comunidad, que corren con ONNX Runtime. En
la GPU, ONNX Runtime sigue necesitando parte de CUDA: cuDNN y cuBLAS.

**La velocidad.** Una reunión propia de 39 minutos tarda unos 96 s:

| Fase | Tiempo |
|---|---|
| Qwen3 | ~40 s |
| Diarización | ~37 s (el 95 % son los embeddings de voz) |
| Alineación | ~11 s |
| Cargar librerías de Python | ~5 s |
| Resto | ~3 s |

Casi todo el tiempo es trabajo de la GPU, así que cambiar de lenguaje no
ayuda. Lo que se puede ganar está en las fases de GPU. Hoy esas fases corren una
detrás de otra.

**La legibilidad:**

*   **Archivos largos.** Diez pasan de 800 líneas:
    `jarvis/export_obsidian.py` (2.402), `jarvis/cli.py` (2.389),
    `jarvis/label_speakers.py` (1.552), `jarvis/voiceid.py` (1.284) y otros
    seis.
*   **Un README largo y desactualizado.** Tiene 2.670 líneas y dice "with
    Whisper", aunque el modelo por defecto es Qwen3. La descripción de
    `pyproject.toml` también lo dice.
*   **Trece archivos de dependencias.** Cinco en la raíz, siete en
    `requirements/` y `pyproject.toml`. Ocho están obsoletos o no los usa nadie.
*   **Scripts sin clasificar.** `tools/` tiene 18 scripts. No se sabe cuáles usa
    Jarvis y cuáles eran experimentos o bench.
*   **Archivos fuera de sitio.** En la raíz hay `config.toml.proposed` y
    `JARVIS_ROADMAP.md`.
*   **Dos idiomas.** Los docs están en español y el código en inglés.
*   **Avisos del linter.** `ruff check` da 9 avisos.

**Lo que impide publicarlo hoy:**

*   **Una clave en el historial.** Hay una clave de Hugging Face en dos commits
    de mayo de 2026 (`6ce1f5e`, `f1a27f2`), que ya están en GitHub. El repo es
    privado y la clave no es la que se usa ahora, pero hacer público el repo la
    expone.
*   **Datos personales en el repo.** Hay nombres de colegas en 16 archivos
    (tests, `jarvis/people.py`, docs). También aparecen el nombre de la empresa
    (2 archivos), el correo (2), la IP de Tailscale (3) y rutas personales
    `/home/<usuario>` (7). Quedan por contar los nombres de workstreams, hubs y
    proyectos, los títulos de reuniones y los nombres de máquina (Fase 1).
*   **No hay archivo de licencia.** `pyproject.toml` dice MIT, pero no hay
    `LICENSE`.
*   **Depende de la máquina del autor.** La instalación está pensada para esta
    máquina: Omarchy (la configuración de Arch Linux con Hyprland que usa el
    autor), scripts de calendario, Syncthing y rutas propias.
    `docker-compose.yml` exige un archivo de secretos, monta el socket de
    Tailscale y trae por defecto la zona horaria y la carpeta de audio del
    autor.

**Qué se puede medir y qué no:**

*   **La transcripción sí.** El bench de AMI mide WER, DER y WDER, y el chequeo
    de nombres mide cuántos nombres reconoce en 3 sesiones propias.
*   **El resumen y la exportación no.** Si se cambian, no hay forma de demostrar
    que la calidad se mantuvo. Sí se puede demostrar que un cambio de estructura
    no cambia la exportación: exportar las mismas sesiones antes y después tiene
    que dar las mismas notas.
*   **El español tampoco.** AMI es solo inglés.

**El riesgo para el uso diario.** La grabación de cada día corre desde `main`.
Las 483 pruebas no cubren una reunión real de principio a fin, así que un cambio
de estructura grande puede romperla sin que ninguna prueba falle. Trabajar en un
worktree protege `main`, pero trae dos problemas:

*   **Las ramas se separan.** Mientras dura el trabajo, `main` sigue recibiendo
    arreglos. Partir archivos grandes como `cli.py` hace difícil traer esos
    arreglos al worktree.
*   **Solo hay una GPU.** Para probar el worktree con reuniones reales hace
    falta un segundo servidor. No puede compartir la cola con el de producción:
    al arrancar, el servidor devuelve a la cola los trabajos en curso
    (`recover_running()`), así que le quitaría al otro el que está procesando.
    Tampoco puede escribir en el vault real, porque Syncthing copiaría
    cualquier fallo a todas las máquinas.

## Goals

*   **G1 — La calidad no baja.** Se compara con la línea base que la Fase 0
    mide en `<base>`: el `main` del 2026-12-22, después de mezclar
    `feat/anarlog-fase2`. Hasta entonces, la fila más cercana de
    `docs/bench/results.tsv` es `d1def1a-dirty`, con la misma configuración
    (Qwen3 en el entorno principal):

    | Métrica | Línea base |
    |---|---|
    | WER | 18,25 % |
    | Palabras con contenido (cWER) | 19,23 % |
    | DER | 13,50 % |
    | WDER | 10,10 % |

    Ninguna métrica puede empeorar más de 0,2 puntos. El bench repetido con el
    mismo entorno da las mismas cifras (filas 3 y 9, 4 y 11, y 8 y 10).
    Cambiar de entorno movió 0,03–0,05 puntos (filas 12 y 16: otro venv,
    torch 2.8). El margen de 0,2 deja sitio a cambios de librerías como ese. Si
    un arreglo que se trae de `main` cambia la transcripción, la línea base se
    vuelve a medir. Además:
    *   **Nombres.** En el chequeo de nombres (`tools/names_check.py`, 3
        sesiones propias), Qwen3 con contexto encuentra hoy 40 nombres de las
        personas presentes, y turbo 33. Tiene que seguir en al menos 40.
    *   **Voces.** `tools/eval_voiceid_loo.py` sigue dando 97 de 97 etiquetas
        automáticas correctas.
*   **G2 — Velocidad medida, no supuesta.** La velocidad es el tiempo del
    runner (`runner_s`) del bench en las 4 reuniones de AMI. Se corre tres
    veces, con la cola del servidor en pausa, y se usa la mediana. Un cambio de
    velocidad se queda si la mediana baja al menos un 5 %, si esa bajada es
    mayor que la diferencia entre su corrida más rápida y la más lenta, y si
    cumple G1. La reunión propia de 39 minutos se mide aparte para confirmar.
    No decide nada y no se publica.
*   **G3 — Una instalación nueva no descarga modelos que no usa.** Se
    descargan solo los modelos de la configuración por defecto y su reserva,
    Whisper turbo (1,6 GB), que se usa si Qwen3 falla. La primera corrida con
    red deja los dos en la caché, y las siguientes trabajan sin red. El tamaño
    total (entorno más modelos) queda medido y documentado en el README.
*   **G4 — Código legible:**
    *   Dos fuentes de dependencias, cada una con su uso: `pyproject.toml` para
        el cliente y el desarrollo, y `requirements/` para el servidor. Lo que
        no se usa se borra, según la tabla de la Fase 2.
    *   `ruff check` da 0 avisos en todo el repo, y lo corre el CI.
    *   `cli.py` y `export_obsidian.py` se parten por responsabilidad (Fase 4).
        La guía es de unas 800 líneas por archivo. Los otros ocho archivos que
        pasan de 800 líneas, como `label_speakers.py` y `voiceid.py`, se quedan
        como están, y `docs/ARCHITECTURE.md` dice qué hace cada uno.
    *   El README tiene menos de 300 líneas y explica qué hace Jarvis, cómo se
        instala y la primera grabación. El detalle se va a `docs/`.
    *   `tools/README.md` separa lo que usa Jarvis de lo que es bench o
        evaluación, y dice para qué sirve cada script en una línea.
*   **G5 — Publicable en GitHub:**
    *   Un escaneo de secretos sobre todo el historial no encuentra nada, y la
        clave de mayo está revocada en Hugging Face.
    *   Ni los archivos ni el historial tienen nombres de colegas, el nombre de
        la empresa, el correo, la IP de Tailscale ni rutas personales. La única
        excepción es el correo del autor como autor de los commits, que se
        queda como está (Fase 6). Las pruebas usan nombres inventados.
    *   Hay un `LICENSE` que coincide con `pyproject.toml`, y el README lista la
        licencia de cada modelo que se descarga.
    *   Una persona con Linux, con GPU NVIDIA o sin ella, instala siguiendo solo
        el README y transcribe el audio de ejemplo del repo, sin tocar el
        código. La Fase 6 lo comprueba con un usuario nuevo, antes de subir.
*   **G6 — `main` sigue grabando hasta que el worktree demuestre que
    funciona.** El trabajo va en la rama `feat/tuning`, en el worktree
    `~/python/assistant-tuning`. Se mezcla en `main` solo cuando se cumplen
    los pasos de validación de la Fase 5: pruebas y ruff, bench, y reuniones
    reales en un servidor de prueba. El modo CPU y la instalación limpia no
    prueban la grabación, así que no frenan la mezcla: se comprueban en la
    Fase 6, antes de subir. Mientras tanto, el servidor de producción sigue
    corriendo desde `main`, sin cambios. Los arreglos que entren en `main` se
    traen al worktree antes de cada validación.

## Non-Goals

*   **Reescribir en Rust.** Python solo carga librerías unos 5 s de los ~96 s;
    el resto es GPU. El tamaño está en los modelos y en las librerías de GPU.
*   **Cambiar los modelos o el flujo.** Qwen3, wav2vec2 y pyannote con hablante
    por palabra se quedan. Probar un modelo más pequeño es otra tarea.
*   **Optimizar el resumen del LLM o la exportación a Obsidian.** No tienen una
    medida de calidad. Solo se reordena su código, sin cambiar lo que hace.
*   **Cambiar decisiones de diseño ya fijadas:**
    *   Todo vive dentro de la app: Jarvis no usa sincronizadores, rsync ni
        claves SSH aparte, y Tailscale es solo la red
        ([ADR-001](../adr/ADR-001-cliente-servidor.md)).
    *   El servidor corre en Docker.
    *   Syncthing sincroniza en los dos sentidos.
    *   No hay cancelación de eco.
    *   Las sesiones borradas van a una papelera, y Jarvis no la vacía solo.
*   **Distribuirlo como paquete.** No habrá PyPI, instalador de escritorio ni
    imagen publicada en un registro.
*   **Transcribir en la nube.**

## Open Questions

*   **Sin PyTorch:** ¿vale la pena un diseño aparte para quitar PyTorch del
    servidor? La medición 3c mide la pieza más grande, Qwen3 en ONNX. Las otras
    dos conversiones, pyannote y wav2vec2, quedan sin medir en esta tarea.
    *   **Cuánto ahorraría.** Es una estimación hecha con los tamaños del
        entorno actual. Torch, CUDA y triton ocupan hoy 6,3 GB. Con ONNX
        Runtime, esa parte pasaría a unos 2,7 GB, así que el entorno bajaría de
        7,6 a unos 4 GB: un ahorro de unos 3,6 GB.

        | Pieza | Tamaño |
        |---|---|
        | onnxruntime-gpu | 0,46 GB |
        | cuDNN | 1,0 GB |
        | cuBLAS | 0,83 GB |
        | cuFFT | 0,27 GB |
        | cuRAND | 0,13 GB |
        | Total | 2,69 GB |

    *   **Qué haría falta.** Tres conversiones, y las tres tienen que cumplir
        G1:
        *   Qwen3-ASR: la de OpenVoiceOS
            (`huggingface.co/OpenVoiceOS-Model-Exports/qwen3-asr-1.7b-onnx`),
            hecha para onnx-asr, la librería que Jarvis ya usa con Parakeet.
            Necesita una rama de onnx-asr que todavía no está publicada: la
            0.13.0, la última versión, no la carga.
        *   pyannote community-1: la de Scriba
            (`huggingface.co/daniel-g-c/scriba-models`), que dice dar el mismo
            DER en AMI.
        *   wav2vec2: es un modelo CTC, así que se exporta directo.
    *   **Lo que habría que reescribir.** La alineación y la diarización usan
        hoy whisperx y pyannote, y los dos importan torch.
*   **Las licencias de los modelos:** ¿permiten las de pyannote community-1,
    Qwen3-ASR y wav2vec2 que otra persona los descargue para este uso? Está sin
    verificar. Se resuelve en la Fase 1, y *Risks & Limits* dice qué se hace si
    una no lo permite.

## Critical User Journeys (CUJs)

### CUJ 1: Grabar una reunión del día a día

*   **Given**: el agente de cliente está activo en una de las máquinas que
    graban (PC, portátil o Mac), y el servidor de producción corre en Docker,
    construido desde `main`.
*   **When**: empieza una reunión del calendario y el agente de cliente la
    graba.
*   **Then**: la nota aparece en Obsidian con hablantes y nombres, igual que
    antes de esta tarea. Si la GPU está ocupada, la reunión espera en la cola y
    se procesa al liberarse.

### CUJ 2: Una persona nueva instala Jarvis desde GitHub

*   **Given**: una máquina con Linux y Docker, con GPU NVIDIA o sin ella, sin
    nada de Jarvis.
*   **When**: sigue solo el README.
*   **Then**: transcribe el audio de ejemplo con hablantes sin editar código.
    Lo sube desde el panel del servidor, con «Importar una grabación». El
    README le dice de antemano cuánto va a descargar y qué token de Hugging
    Face necesita. Sin GPU usa `docker-compose.cpu.yml`; tarda más, y el README
    dice cuánto.

### CUJ 3: Probar una optimización

*   **Given**: un cambio que promete ser más rápido o más pequeño.
*   **When**: se corre el bench de AMI y el chequeo de nombres.
*   **Then**: la fila nueva de `docs/bench/results.tsv` muestra si cumple G1 y
    cuánto ahorra. El cambio se queda solo si cumple G1 y, si busca velocidad,
    también G2.

### CUJ 4: Alguien lee el código para cambiar algo

*   **Given**: una persona que no conoce Jarvis quiere cambiar cómo se escribe
    la nota de una reunión en Obsidian.
*   **When**: abre el README y el mapa del código en `docs/`.
*   **Then**: llega al módulo que la genera (`jarvis/obsidian/meeting.py`) sin
    leer archivos de 2.000 líneas, y las pruebas de ese módulo le dicen si lo
    rompió.

## Technical Plan (Architecture)

### Cómo se trabaja

Todo pasa en el worktree `~/python/assistant-tuning`, rama `feat/tuning`, que
sale de `main` en `<base>` (G1). Hay dos reglas:

1.  **Un cambio de comportamiento solo entra si pasa la medición.** Lo que
    cambia la salida (transcripción, hablantes, notas) tiene que cumplir G1 y,
    si busca velocidad, G2. Mover código, borrar archivos sin uso o reescribir
    docs no cambia la salida. Para eso bastan las pruebas, `ruff` y, si toca la
    exportación, la prueba de salida idéntica de la Fase 4.
2.  **Lo que más conflictos da al mezclar va al final.** Mientras dura el
    trabajo, `main` sigue recibiendo arreglos. Partir `cli.py` y
    `export_obsidian.py` da conflictos con cualquier arreglo en esos archivos,
    así que se hace en la última fase antes de validar.

### Decisiones del autor

Se tomaron durante el diseño. Aquí va lo que se decidió. El porqué está en la
alternativa descartada, y el detalle en la fase.

*   **D1 — Scripts y docs personales: se generalizan dentro del repo.**
    `scripts/` se queda donde está. El atajo de Hyprland y dos guías pasan a
    `examples/`. Fase 1. Descartadas: Alternativas D y E.
*   **D2 — El historial: se reescribe con `git filter-repo`** y se conservan
    los 138 commits. Fase 6. Descartada: Alternativa F.
*   **D3 — El idioma.** El README, los docs de uso, el código y los comentarios
    van en inglés. Los documentos de diseño se quedan en español. Fase 2.
    Descartada: Alternativa G.
*   **D4 — La medida en español: no se mide.** El README dice que la calidad se
    midió en reuniones en inglés. Fase 2. Descartada: Alternativa H.
*   **D5 — El hardware.** El servidor corre en Linux con GPU NVIDIA y Docker,
    y en CPU como opción lenta. El cliente corre en Linux y macOS. Fase 3
    (3d). Descartada: Alternativa I.
*   **D6 — Los modos: se publican todos, tal como están.** El único camino
    medido es el del servidor: el cliente graba (`--record-only`) y el
    servidor transcribe con `--mode single --diarize whisperx`. La
    transcripción en vivo (`--mode batch`), Whisper con MLX en el Mac y
    `--diarize pyannote` se publican sin medir, y el README lo dice. Fase 2.
    Descartada: Alternativa M.

### Cómo queda el repo

```text
jarvis/                  la app: cliente, servidor y pipelines
  cli.py                 despachador por modo (Fase 4)
  export_obsidian.py     fachada; el trabajo pasa a jarvis/obsidian/
  obsidian/              un módulo por tipo de nota (Fase 4), más los que ya existen
tools/                   scripts que usa Jarvis, bench y evaluaciones;
                         tools/README.md los separa (Fase 2)
tests/                   pruebas, con la de datos privados (Fase 1)
scripts/                 lanzadores de grabación e instalación, y el hook pre-push
examples/                atajo de Omarchy, guías por máquina, audio de ejemplo
docs/                    ARCHITECTURE.md, instalación, configuración, servidor,
                         solución de problemas; adr/ y designs/ como historia
docker/, docker-compose*.yml   servidor: GPU, CPU y Tailscale
requirements/            dependencias del servidor
pyproject.toml           dependencias del cliente y de desarrollo
```

### Las fases

```text
 main (graba cada día; el servidor de producción no cambia)
   │
   ├── Fase 0  punto de partida: clave revocada, worktree, mediciones, etiqueta de la imagen
   │
   │   worktree feat/tuning
   │     ├── Fase 1  publicable   (datos personales, compose, licencia, secretos) ── pruebas
   │     ├── Fase 2  ordenado     (dependencias, tools/, docs, ruff)             ── pruebas
   │     ├── Fase 3  optimizado   (un cambio = una fila en el bench)             ── G1 (+ G2)
   │     └── Fase 4  partir cli.py y export_obsidian.py               ── pruebas + salida idéntica
   │                    │
   │              Fase 5  validar en el servidor de prueba (G6)
   │                    │ pasa                 │ falla
   ◄────────────────────┘ mezclar en main      └── se corrige en el worktree
   │
   └── Fase 6  publicar: modo CPU, instalación limpia, limpiar el historial,
               subir a GitHub, pasar cada máquina
```

### Fase 0 — Punto de partida

*   **La clave de mayo.** El autor la revoca ya en Hugging Face: no se usa, así
    que no hay motivo para esperar. Se comprueba que
    `https://huggingface.co/api/whoami-v2` la rechaza (401).
*   **El worktree.** Se crea `~/python/assistant-tuning` desde `<base>`. Este
    diseño y sus informes ya están commiteados en `main` (`efd3554`), así que
    llegan con él.
*   **Las mediciones base.** Se corre el bench tres veces en `<base>`, tal
    cual, sin cambiar código, con la cola de producción en pausa (panel,
    **Cola**) y nada más en la GPU. De ahí salen la calidad base de G1 y la
    mediana de tiempo de G2.
    *   **Los segundos de cada fase** ya están en el `hyp.json` de cada
        reunión: el ASR, la alineación y la diarización.
    *   **El pico de VRAM** se mide desde fuera, con `nvidia-smi`, mientras
        corre el bench.
    *   **El pico de RAM** se lee con `getrusage`, desde un envoltorio de
        Python de una línea. GNU `time` no está instalado en el PC.

    La reunión propia de 39 minutos se mide aparte, solo para confirmar, y no
    se publica.
*   **La etiqueta de la imagen.** Es el primer cambio de código.
    `docker-compose.yml` fija hoy `image: jarvis-server:latest`, así que
    construir desde el worktree le pondría esa etiqueta a una imagen nueva, y
    el siguiente arranque de producción correría el código del worktree. La
    etiqueta pasa a leerse de una variable, `JARVIS_IMAGE_TAG`, que por
    defecto vale `latest`. Así el servidor de prueba de la Fase 5 construye
    `jarvis-server:tuning` sin tocar la imagen de producción.

### Fase 1 — Publicable, sin cambiar lo que hace

*   **Datos personales en el código y las pruebas.** Los nombres reales de las
    pruebas se cambian por un elenco inventado y fijo, siempre los mismos
    nombres, para que las pruebas sigan leyéndose igual. Los comentarios de
    `jarvis/people.py`, `jarvis/remote/tasks.py` y `app.js` usan ese mismo
    elenco inventado.
*   **Lo que también se limpia.** Los nombres de workstreams, hubs y proyectos,
    los títulos de reuniones y los trozos de transcripción que haya en pruebas
    y docs. También los nombres de máquina, el número de serie del casco del
    autor y el identificador de la app de macOS de `docs/CLIENTE-SERVIDOR.md`.
    Las URL para clonar el repo pasan a un marcador, y la Fase 6 pone la del
    repo público. El usuario de GitHub se queda, porque el repo público vive
    en esa misma cuenta.
*   **Un mapa de reemplazos para los archivos y para el historial.** Es un
    archivo fuera del repo, `~/.config/jarvis/history-replacements.txt`. Cambia
    cada nombre real por uno del elenco inventado, y cada dato personal por un
    marcador, como `/home/<usuario>`. Cada regla es de palabra completa, para
    no cambiar trozos de otras palabras.
    *   **Antes de armarlo se buscan las variantes** de cada nombre en los
        archivos y en el historial: minúsculas, erratas y apodos. El autor
        revisa la lista a mano, y lo que sea un nombre entra en el mapa.
    *   **La misma herramienta en las dos fases.** La Fase 1 aplica el mapa a
        los archivos con `git filter-repo --replace-text` sobre un clon, y
        trae el resultado al worktree. La Fase 6 aplica el mismo mapa al
        historial. Así los dos dan lo mismo, y la Fase 6 puede comprobar que
        el árbol final no cambió.
*   **Scripts y docs personales (D1):**
    *   **`scripts/` se queda donde está.** Sus scripts ya son genéricos,
        salvo `jarvis-record-linux`, que abre Ghostty desde un atajo de
        Hyprland y trae el número de serie del casco del autor. El comando del
        terminal y el casco pasan a variables de entorno, y el atajo de
        Hyprland pasa a `examples/omarchy/`. Así el enlace
        `~/.local/bin/jarvis-record` sigue funcionando sin cambios.
    *   **Los docs atados a las máquinas del autor pasan a `examples/`.** Son
        `docs/HANDOFF-MAC.md` y `docs/PC-ARRANQUE-DESATENDIDO.md`. Las rutas se
        escriben con `~`, y los nombres de máquina y las IP como marcadores.
    *   **`docs/CLIENTE-SERVIDOR.md` se queda en `docs/`.** Se le quitan la IP
        de Tailscale y las rutas personales.
    *   **`docs/adr/` y `docs/designs/`, con sus carpetas `review/`, se quedan
        como historia del diseño.** Incluyen este diseño, sus informes de
        revisión y `docs/adr/arquitectura-cliente-servidor.html` y `.json`. Los
        nombres reales se cambian por el elenco inventado.
*   **Un `docker-compose.yml` que sirva en otra máquina.** En el PC no cambia
    lo que hace. Se cambian cinco cosas:
    *   El archivo de secretos (`env_file`) pasa a ser opcional
        (`required: false`).
    *   El socket de Tailscale se monta desde un archivo aparte,
        `docker-compose.tailscale.yml`. El `.env` del autor lo añade con
        `COMPOSE_FILE`.
    *   La zona horaria por defecto pasa a `UTC`, y la carpeta de audio por
        defecto pasa a `${JARVIS_HOME}/Jarvis_Audio`. El `.env` del autor fija
        sus propios valores.
    *   `.env.example` escribe `JARVIS_HOME=/home/<usuario>`, con una nota:
        tiene que ser una ruta absoluta, porque compose no expande `~`.
    *   El README pide el NVIDIA Container Toolkit y Docker Compose 2.24 o más
        nuevo. También explica que, sin Tailscale, el servidor solo escucha en
        127.0.0.1. Eso basta para usarlo en la misma máquina; un cliente remoto
        necesita Tailscale.

    Se comprueba que el servidor arranca sin Tailscale.
*   **Un guardián para que no vuelvan: `tests/test_no_private_data.py`.** Es
    una prueba de pytest. Busca en los archivos del repo, como palabras
    completas y sin distinguir mayúsculas, una lista que arma con tres fuentes
    de fuera del repo:
    *   los nombres del catálogo de personas (`~/.config/jarvis/people.toml`,
        leído con `load_people()`);
    *   los nombres de los hubs de workstreams;
    *   una lista privada, `~/.config/jarvis/private-denylist.txt`, con la
        empresa, el correo, las IP, las rutas personales, los nombres de
        máquina y las variantes que encontró el mapa.

    Una parte de un nombre que también es una palabra común en español, como
    «dan», se busca distinguiendo mayúsculas, para que los docs en español no
    fallen y el nombre siga vigilado. Si encuentra algo, nombra el archivo y
    no la palabra. En el CI público se salta, porque las listas no están. En
    las máquinas del autor corre también desde un hook `pre-push`, que la hace
    fallar si faltan las listas. Con una variable de entorno, revisa además el
    contenido y los mensajes de todos los commits, sin las cabeceras, donde
    está el correo de autor que G5 acepta. La Fase 6 lo usa así.
*   **Secretos.** El CI corre gitleaks en cada push. Mientras la clave de mayo
    siga en el historial privado, un `.gitleaksignore` con sus dos huellas
    evita que el CI falle por ella. La Fase 6 lo borra al reescribir el
    historial, y antes de publicar pasa gitleaks sobre todo el historial
    nuevo.
*   **`SECURITY.md`.** Dice cómo avisar de un fallo de seguridad (un aviso
    privado de GitHub) y para qué está pensado el servidor (ver *Risks &
    Limits*).
*   **La licencia.** Se añade `LICENSE` (MIT, como dice `pyproject.toml`). Una
    sección del README lista la licencia de cada modelo que se descarga y la
    condición de pyannote: hay que aceptar sus términos en Hugging Face y usar
    un token. Las licencias se comprueban en la página de cada modelo antes de
    escribirlas. Si una no deja que otra persona descargue el modelo para este
    uso, se sigue lo que dice *Risks & Limits*.
*   **El audio de ejemplo.** Dos minutos de la reunión IB4003 de AMI, de 31:00
    a 33:00, con cuatro hablantes, en FLAC (unos 2 MB), en `examples/sample/`.
    AMI tiene licencia CC BY 4.0: el README y `examples/sample/ATTRIBUTION.md`
    dan la atribución. Es el único audio del repo.

### Fase 2 — Ordenado, sin cambiar lo que hace

*   **Dos fuentes de dependencias:**

    | Archivo | Destino |
    |---|---|
    | `pyproject.toml` | Se queda, con las dependencias del cliente y los extras `dev` y `mac`. Se borra el extra `server`: nadie lo usa, repite `base.in` y no lleva `qwen-asr`. |
    | `requirements/base.in`, `base.lock` | Se quedan: son el servidor, en la imagen de Docker. |
    | `requirements/overrides.txt` | Se queda: lo usa `docker/Dockerfile.server`. |
    | `requirements/client.in` | Se borra: repite las tres dependencias de `pyproject.toml`. El cliente se instala con `uv pip install -e .`, y se cambian `docs/CLIENTE-SERVIDOR.md` y `scripts/setup-macos.sh`. |
    | `requirements/cuda.in`, `cuda.lock`, `whisperx.in` | Se borran, porque su README ya los marca como obsoletos. Se quitan sus menciones en `requirements/README.md`, `scripts/setup.sh` y `docker/Dockerfile.test-cpu`. |
    | `requirements.txt`, `requirements-cuda.txt`, `requirements-whisperx.txt`, `uv.lock` | Se borran. |
    | `requirements-dev.txt` | Se borra: pytest y ruff ya están en el extra `dev`. Se cambian el CI, `CONTRIBUTING.md` y el README. |

*   **Archivos fuera de sitio.** `config.toml.proposed` tiene nombres reales,
    así que se borra antes, en la Fase 1, después de comprobar que sus claves
    ya están en `config.example.toml`. `JARVIS_ROADMAP.md` pasa a `docs/`. La
    descripción de `pyproject.toml` deja de decir "with Whisper", y
    `requires-python` pasa a `>=3.13`, la versión que se prueba.
*   **`tools/` por uso:**
    *   Se quedan en `tools/` los que usa Jarvis: `run_whisperx.py`,
        `asr_qwen3.py`, `asr_parakeet.py`, `doctor.py` y
        `jarvis_audio_helper.swift`. También `workstreams.py` y
        `rebuild_topic_synthesis.py`, porque los llama el skill
        `organize-vault` (un skill de Claude Code del autor que ordena las
        reuniones del vault), que vive fuera del repo.
    *   El bench y las evaluaciones también se quedan en `tools/`. Moverlos a
        una subcarpeta obligaría a cambiar cómo encuentran la raíz del repo
        ocho scripts, una prueba y varios docs.
    *   `spike_whisperx.py` se borra.
    *   `tools/README.md` separa los scripts en tres grupos (los que usa
        Jarvis, los de `organize-vault` y el bench), y dice en una línea para
        qué sirve cada uno.
*   **ruff en todo el repo.** Se arreglan los 9 avisos. El CI pasa de revisar
    una lista de carpetas a revisar todo.
*   **README corto y un mapa del código:**
    *   El README baja de 2.670 a menos de 300 líneas: qué hace, requisitos,
        instalación, primera grabación, modelos y licencias, con la nota de que
        la calidad se midió en reuniones en inglés (D4) y solo en el camino
        del servidor (D6).
    *   El resto se reparte en `docs/` por tema: instalación detallada,
        configuración, servidor y solución de problemas.
    *   `docs/ARCHITECTURE.md` explica el flujo de una reunión y qué módulo
        hace cada paso, también los archivos grandes que no se parten. Es la
        entrada para el CUJ 4.
    *   **Idioma (D3): el README, los docs de uso, el código y los comentarios
        van en inglés.**
        *   El README nuevo y `docs/ARCHITECTURE.md` se escriben en inglés.
        *   Se traducen `docs/CLIENTE-SERVIDOR.md` (178 líneas) y las dos guías
            que pasan a `examples/` (unas 380).
        *   Los ADR, los planes, los informes de `docs/adr/review/` y
            `docs/designs/review/` y este diseño se quedan en español, como
            historia, con una línea al principio que lo avisa.
        *   `CONTRIBUTING.md` gana la regla: el README, los docs de uso, el
            código y los comentarios van en inglés; los documentos de diseño
            pueden ir en español.

### Fase 3 — Optimizado, un cambio por fila del bench

Cada punto es un cambio aparte. Los que cambian la salida tienen su fila en
`docs/bench/results.tsv` y siguen la regla 1: cumplen G1 y, si buscan
velocidad, G2. 3a y 3c solo miden. 3d tiene su propia referencia de calidad.

*   **3a — Lo que descarga una instalación nueva (G3).**
    *   **La ruta de la caché.** `tools/run_whisperx.py` (dos sitios) y
        `jarvis/voiceid.py` construyen `~/.cache/huggingface` a mano y no
        miran `HF_HOME`. Pasan a leer la carpeta de las variables de entorno,
        en el mismo orden que `huggingface_hub`, pero sin importar la
        librería: importarla antes de tiempo deja sin efecto el modo sin red.
        Con la configuración del servidor no cambia nada, porque allí
        `HF_HOME` ya es esa ruta.
    *   **La reserva.** Whisper turbo se carga si Qwen3 falla o si la reunión
        está en un idioma que Qwen3 no tiene (`EXTERNAL_ASR`). Hoy el runner
        decide si sale a la red mirando solo los modelos de pyannote, y
        después trabaja 30 días sin red. En una instalación nueva, turbo no se
        podría descargar justo cuando hace falta. El runner pasa a contarlo
        entre los modelos que necesita, y lo descarga en la primera corrida
        con red. El wav2vec2 en español no tiene este problema, porque viene
        de torchaudio y no de Hugging Face.
    *   **La medida.** Se mide en la instalación limpia de la Fase 6, con un
        HOME vacío. Así se cuentan las dos cachés, la de Hugging Face y la de
        torch, donde se descarga el wav2vec2 en inglés. El total medido va al
        README.
*   **3b — Embeddings de la diarización.** Son el 95 % de los 37 s de la
    diarización. Antes se prueba un lote mayor, que no cambia la calidad.
    Después, la media precisión: se mide el DER y el WDER, porque pyannote
    avisa que bajar la precisión puede bajar la calidad. Cada valor se corre
    tres veces, y decide la mediana.
*   **3c — Qwen3 en ONNX, solo medir.** Se prueba la versión ONNX de
    OpenVoiceOS con la rama de onnx-asr que la carga, en un entorno aparte,
    como Parakeet. Un script de bench, `tools/asr_qwen3_onnx.py`, escribe los
    segmentos de texto, y el runner los alinea y los diariza con la opción
    `--asr-segments`, que ya existe. Así no se toca el código de producción.
    Se mide WER y tiempo en AMI. Este modelo no acepta contexto, así que el
    chequeo de nombres no se mide. El resultado dice si Qwen3 en ONNX cumple
    G1. No cierra la pregunta abierta "Sin PyTorch", porque faltan pyannote y
    wav2vec2. Quitar PyTorch no entra en esta tarea: si Qwen3 en ONNX cumple
    G1, se escribe otro diseño.
*   **3d — Modo CPU para quien no tiene GPU (D5).** Es una opción lenta, y se
    documenta con lo que se mide.
    *   **Qué usa.** `asr = "whisper"`, con Whisper turbo, fijado en la
        configuración. El dispositivo ya está en `auto`, que elige la CPU
        cuando el contenedor no ve la GPU. Qwen3 en CPU no se mide. Si una hora
        de reunión tarda menos de una hora, el README lo menciona.
    *   **Qué se mide.** El tiempo total de las 4 reuniones de AMI, con
        `tools/eval_bench.py --device cpu`, y su WER, DER y WDER. Su
        referencia de calidad es la fila de Whisper turbo en GPU
        (`fad176d-dirty`, WER 23,18 %), no la línea base de G1. En CPU el bench
        usa int8, y esa fila usa fp16, así que si el modo CPU sale más de 0,2
        puntos peor, el README lo dice y no bloquea. El README da las cifras
        junto con el modelo de CPU y los hilos de la máquina donde se midió.
    *   **Docker sin GPU.** `docker-compose.yml` reserva una GPU NVIDIA, y en
        una máquina sin ella `docker compose up` falla. Un archivo nuevo,
        `docker-compose.cpu.yml`, quita esa reserva con `!reset` y vacía
        `NVIDIA_VISIBLE_DEVICES`, para que el contenedor no vea la GPU aunque
        exista. Se usa la misma imagen: torch con CUDA también corre en CPU, así
        que no hace falta construir y mantener otra.
    *   **La cola.** Ya funciona sin GPU: si no puede leer la memoria de la GPU,
        `gpu_free_gb()` devuelve `None`, y la cola nunca espera por eso.
    *   **Cuándo no sirve.** Si una reunión de una hora tarda más de una hora
        en CPU, el README lo dice tal cual y el modo queda como "solo para
        probar".
*   **3e — Diarizar mientras se transcribe.** Hoy el runner transcribe, alinea
    y diariza en serie. La diarización solo necesita el audio, así que puede
    correr a la vez que Qwen3, que ya corre en un subproceso. Puede ahorrar
    hasta unos 37 s de 96.
    *   **Cuándo.** Se hace después de 3b, porque 3b cambia el pico de los
        embeddings.
    *   **Solo si cabe en la GPU.** El umbral es la suma del pico de Qwen3
        solo y el de la diarización sola, medidos después de 3b, más 0,5 GB.
        El runner las junta si la VRAM libre al empezar alcanza el umbral; si
        no, sigue en serie. En CPU siempre va en serie.
    *   **La calidad no cambia,** porque cada parte recibe la misma entrada,
        mientras Qwen3 no se quede sin memoria. Si Qwen3 falla en paralelo, se
        repite en serie antes de pasar a Whisper.
    *   **El bench** dice en cada fila si corrió en paralelo.
*   **Fuera de la tarea.** Cargar las librerías tarda unos 5 s, el 5 % del
    total, así que ni quitándolo entero se pasaría con claridad el umbral de
    G2. No se toca.

### Fase 4 — Partir los archivos grandes

*   **`jarvis/cli.py`.** El problema no es el archivo, son dos funciones:
    `main()` tiene 855 líneas y `parse_args()` 606.
    *   `parse_args()` se parte en una función por área, que se llaman en el
        mismo orden de hoy, así que la ayuda no cambia: grabación,
        dispositivos, cómputo, diarización, reparación de sesiones,
        exportación, reproceso, listados, personas y voces, LLM y
        configuración.
    *   `main()` queda como un despachador en tres pasos. Primero, los modos
        que corren antes de leer la configuración. Después, los que la usan:
        unas 22 ramas, en el mismo orden de hoy, que llaman a los comandos que
        ya existen en `jarvis/commands/`. Al final, la grabación, partida en
        preparar, esperar y cerrar.
    *   El cierre sigue en un `finally`, para que un segundo Ctrl+C no pierda
        la sesión.
    *   El punto de entrada `jarvis.cli:main` no cambia.
*   **`jarvis/export_obsidian.py`.** Tiene 48 funciones que generan y
    actualizan las notas: reunión, persona, día, tema, proyecto (con los
    workstreams, las series de reuniones con las mismas personas y el mismo
    fin), arquitectura y el registro de decisiones, además del índice.
    *   Cada tipo de nota pasa a su módulo dentro de `jarvis/obsidian/`, que ya
        existe: `meeting.py`, `person.py`, `daily.py`, `topic.py`,
        `project.py`, `architecture.py` y `ledger.py` (registro de decisiones).
        La actualización del índice pasa a `index.py`, que ya existe.
    *   Lo que usan varios de esos módulos (los datos de entrada de la sesión
        y los nombres de archivo) va a un módulo nuevo, `inputs.py`, para que
        no haya imports circulares.
    *   `export_obsidian.py` queda como fachada, de unas 770 líneas: mantiene
        `export_session_to_obsidian` y los nombres que importan 21 archivos
        (9 de código y 12 pruebas), para que nada de afuera cambie.
*   **Salida idéntica.** Después de partir los archivos, se exportan todas las
    sesiones a dos vaults vacíos, uno con `main` y otro con el worktree.
    `diff -r` tiene que salir vacío. La exportación no escribe la fecha, así
    que no hay campos que quitar antes de comparar.

### Fase 5 — Validar y mezclar (G6)

1.  Se traen al worktree los arreglos que entraron en `main`.
2.  Pasan todas las pruebas y `ruff check` da 0 avisos.
3.  El bench cumple G1, con el chequeo de nombres y el de voces incluidos.
4.  **El servidor de prueba.** Corre desde el worktree, al lado del de
    producción, que no se toca:
    *   Usa la imagen `jarvis-server:tuning`, otro puerto (8767) y otro HOME,
        `~/jarvis-test/`. La carpeta es otra, así que compose lo trata como
        otro proyecto, con su propio contenedor y su propia cola.
    *   `~/jarvis-test/` tiene copias de `~/.config/jarvis` y del vault,
        hechas en este paso, para que no lleguen viejas. Las cachés de modelos
        se copian con enlaces duros (`cp -al`), así que no ocupan más disco.
        Nada de `~/jarvis-test/` está en una carpeta de Syncthing.
    *   Todas las rutas de la configuración de prueba apuntan dentro de
        `~/jarvis-test/`, y se comprueba que ninguna apunta a los datos
        reales.
    *   Solo se enciende durante una sesión de validación, con la cola de
        producción en pausa, y se apaga al acabar. Si los dos servidores
        corrieran a la vez, Qwen3 podría quedarse sin memoria, y entonces el
        runner pasa a Whisper con solo un aviso en el log. Nunca queda
        encendido durante el viaje.
5.  **Reuniones reales.** El servidor de prueba procesa al menos 3 reuniones
    reales sin errores:
    *   Se le reenvían reuniones que producción ya procesó. El cliente guarda
        cada sesión 7 días después de entregarla, así que se copian a la
        carpeta de salida de prueba y se envían otra vez. Las palabras y los
        hablantes que pone el runner tienen que coincidir con los de la sesión
        real; las etiquetas puestas a mano no se comparan. Si se quedó un
        cambio de la Fase 3 que cambia la salida, se aceptan diferencias
        pequeñas, dentro de G1. El resumen del LLM cambia en cada corrida, así
        que se revisa a mano. El log no puede mostrar que se pasó a Whisper.
    *   Al menos una la graba el PC con el cliente del worktree, apuntando al
        servidor de prueba, porque la Fase 4 cambia el código de grabación de
        `cli.py`. Si esa grabación falla, se pierde, así que se graba una
        llamada de prueba (un audio de AMI por los altavoces) o una reunión
        que también graba otra máquina.
6.  **Mezclar.**
    *   Se para el servidor de prueba.
    *   Se copian el vault, las sesiones y `~/.config/jarvis` a
        `/mnt/media/backups/jarvis-backup-<fecha>/`, en el disco de copias, porque desde ese momento el código nuevo
        escribe en los datos reales.
    *   Se mezcla en `main` con un merge commit, para poder revertir con
        `git revert -m 1`.
    *   El `.env` de producción gana dos líneas: el archivo de Tailscale
        (`COMPOSE_FILE`) y la carpeta de audio del autor. La Fase 1 sacó los
        dos valores de `docker-compose.yml`, y sin ellos producción dejaría de
        llegar a los clientes por Tailscale y de archivar el audio. Se
        comprueba que `docker compose config` da lo mismo antes y después,
        salvo la forma de `env_file`.
    *   Producción se reconstruye desde `main`.

### Fase 6 — Publicar

1.  Comprobar que la clave de mayo sigue rechazada.
2.  **El modo CPU.** Una reunión de AMI termina en modo CPU
    (`docker-compose.cpu.yml`) sin errores, en un tiempo que no se aleja más
    de un 20 % del que midió 3d, y el log muestra que corrió en CPU. Se hace
    en el PC, con el servidor de prueba. Comprueba que el modo CPU funciona el
    día que se publica, no después, porque el CI no descarga modelos.
3.  **Instalación limpia.** Un usuario de Linux nuevo en el PC, con el HOME
    vacío, sigue solo el README desde un clon de `main`. En su `.env` pone
    otra etiqueta de imagen y otro puerto, para no tocar producción.
    Construye la imagen con `--no-cache`, arranca el servidor sin Tailscale y
    transcribe el audio de ejemplo. Lo que se descarga y el tiempo van al
    README (G3), en un commit en `main`. `scripts/setup.sh`, la instalación
    nativa completa, sigue como hoy y queda fuera de esta prueba: el README
    solo documenta Docker para el servidor. *Risks & Limits* dice lo que esta
    prueba no cubre.
4.  **Revisar el mapa.** Se repite la búsqueda de variantes de la Fase 1 sobre
    todo el historial. Lo nuevo entra en el mapa y en la lista privada.
5.  **Reescribir el historial (D2).** Se reescribe en un clon nuevo de
    `main`, nunca en el repo de trabajo, con `git filter-repo` y el mismo mapa
    de la Fase 1, sobre el contenido (`--replace-text`) y los mensajes
    (`--replace-message`). Abarca los 138 commits; los 2 mensajes que nombran
    a colegas también cambian. El historial no tiene audio, sesiones ni
    binarios, así que el reemplazo cubre el contenido y los mensajes. Quedan
    fuera dos cosas:
    *   El autor y el correo de cada commit. Se quedan como están: el autor
        acepta que su correo sea público como autor de los commits.
    *   Los nombres de archivo. Se revisan con `git log --all --name-only`, y
        si alguno lleva un dato personal se cambia con `--path-rename`.

    Solo se reescribe y se publica `main`.
6.  **Comprobar,** antes de cualquier commit nuevo. Hay tres comprobaciones,
    cada una de una cosa distinta:
    *   gitleaks busca secretos.
    *   La prueba de datos privados, en su modo de historial, busca nombres y
        datos personales en el contenido y los mensajes.
    *   El árbol del último commit reescrito tiene que ser idéntico al de
        `main`, porque la Fase 1 ya aplicó el mismo mapa a los archivos. Si no
        lo es, un reemplazo cambió algo que no debía.

    Además, las pruebas pasan sobre el resultado. Si algo falla, se corrige el
    mapa y se vuelve al paso 5.
7.  **Un commit después de la reescritura.** filter-repo deja el mapa de
    commits viejos a nuevos en `.git/filter-repo/commit-map`. Con él se
    sustituyen los identificadores que citan `docs/bench/results.tsv`,
    `docs/adr/` y `docs/designs/`. Solo cambia la parte hexadecimal, así que
    un `-dirty` detrás se queda. En el mismo commit se pone la URL del repo
    público en los docs y se borra `.gitleaksignore`.
8.  **Subir.** El historial reescrito va a un repo público nuevo. Si tiene
    que llevar el nombre del privado, antes se renombra el privado y se
    cambia la dirección del repo (`origin`) en cada clon. Si no, un `git push`
    desde un clon viejo podría subir el historial privado al repo público. El
    repo privado queda privado, como archivo del historial original. Borrarlo
    es decisión del autor, más adelante.
9.  **Pasar cada máquina al repo público.** En cada máquina, en este orden:
    clonar el repo público, copiar lo que no está en git (el `.env` en el PC),
    apuntar al clon nuevo el enlace `~/.local/bin/jarvis-record` y el agente de
    cliente (`scripts/install-client-agent.sh`) y grabar una reunión de prueba.
    *   Las máquinas son el PC (servidor en `~/python/assistant`, y cliente),
        el portátil y el Mac. Hoy el portátil y el Mac graban desde clones
        `assistant-cs` en `feat/client-server`.
    *   Se comprueba que los scripts de `tools/` que llama `organize-vault`
        siguen en su ruta.
    *   El clon viejo de cada máquina se borra solo después de su grabación de
        prueba. Antes se comprueba que no tiene cambios sin mezclar. Los
        worktrees `assistant-mejoras` y `assistant-tuning` se borran igual.

## Alternatives Considered

### Alternativa A: Reescribir Jarvis en Rust, como anarlog

[anarlog](https://github.com/fastrepl/anarlog) es un grabador de reuniones de
código abierto, escrito en Rust. Jarvis se comparó con él en
`docs/adr/PLAN-mejoras-anarlog.md`.

*   **Pros**: un binario pequeño, sin intérprete ni entorno de Python. Los
    instaladores de anarlog para Linux pesan 241 MB (sus releases de GitHub,
    2026-12-21).
*   **Cons**:
    *   Python solo cuesta unos 5 s de los ~96 s de la reunión propia de 39
        minutos. El resto es trabajo de la GPU, que tarda lo mismo en cualquier
        lenguaje.
    *   qwen-asr, whisperx y pyannote son librerías de Python. Habría que
        reescribir la alineación y la diarización por palabra.
    *   Anarlog tiene unas 349.000 líneas de Rust (contadas en una copia de su
        repo, 2026-12-21); Jarvis, unas 35.000 de Python.
*   **Reason for Rejection**: Rechazado por el autor: el tamaño de Jarvis está
    en los modelos (6,8 GB) y en las librerías de GPU, y una app en Rust
    también los necesitaría. En tiempo, lo más que se ahorra son los 5 s de
    cargar Python, a cambio de reescribirlo todo.

### Alternativa B: Quitar PyTorch en esta tarea

*   **Pros**: la estimación es que el entorno baja de 7,6 a unos 4 GB. Hay
    versiones ONNX comunitarias de los tres modelos.
*   **Cons**:
    *   Ninguna conversión es oficial, y la cuantización cambia la calidad.
    *   La alineación y la diarización usan whisperx y pyannote, que importan
        torch, y habría que reescribirlas.
    *   El modelo más grande, Qwen3 con 4,4 GB, sigue pesando lo mismo.
    *   Solo ahorra en el servidor: el cliente ya no lleva torch.
*   **Reason for Rejection**: Rechazado por el autor para esta tarea; se deja
    en la pregunta abierta "Sin PyTorch". La medición 3c mide solo Qwen3 en
    ONNX, que es lo más barato. Si cumple G1, se escribe un diseño aparte.

### Alternativa C: Optimizar directamente en `main`, con code freeze

*   **Pros**: una sola rama y nada que mezclar al final.
*   **Cons**:
    *   Cada cambio llega a la grabación diaria sin haberse probado con
        reuniones reales.
    *   El viaje del autor empieza el 2026-12-26, y `main` se congela el
        2026-12-23 ([ADR-001](../adr/ADR-001-cliente-servidor.md)). En `main`,
        partir archivos habría tenido que esperar a la vuelta.
*   **Reason for Rejection**: Rechazado por el autor. El trabajo va en el
    worktree `feat/tuning` y se mezcla solo tras pasar la validación de G6.
    El costo es mezclar al final, y por eso partir archivos va en la Fase 4.

### Alternativa D: Lo personal en un repo privado aparte (D1)

*   **Pros**: el público queda limpio sin reescribir los docs personales.
*   **Cons**: hay dos repos, y el lanzador privado depende de las opciones del
    CLI del público.
*   **Reason for Rejection**: Rechazado por el autor. Si cambia una opción del
    CLI, el lanzador privado se rompe y ninguna prueba lo detecta.

### Alternativa E: Publicar una copia filtrada del repo privado (D1)

*   **Pros**: se trabaja como hoy, en un solo repo privado, sin reescribir nada
    personal.
*   **Cons**: el historial público es una serie de copias, no los commits
    reales.
*   **Reason for Rejection**: Rechazado por el autor. Un PR de GitHub habría
    que pasarlo a mano al repo privado.

### Alternativa F: Repo público nuevo con un solo commit (D2)

*   **Pros**: elimina del todo el riesgo principal de la tarea, porque solo hay
    un árbol que revisar.
*   **Cons**: se pierden los 138 commits, `git blame` y el porqué de cada
    cambio.
*   **Reason for Rejection**: Rechazado por el autor: conservar los 138
    commits, `git blame` y el porqué de cada cambio vale más que eliminar del
    todo el riesgo de filtrar un nombre. El precio de reescribir son los pasos
    4 a 7 de la Fase 6. El riesgo que queda es un nombre escrito de una forma
    que no está en los reemplazos. Lo reducen la búsqueda de variantes y las
    comprobaciones del paso 6 de la Fase 6.

### Alternativa G: Docs públicos en español, o un README bilingüe (D3)

*   **Pros**: no hay que traducir, o casi nada. La mayoría de los docs ya están
    en español.
*   **Cons**:
    *   Si todo va en español, quien no lo lee no puede instalar Jarvis.
    *   Con dos README, hay que mantener los dos iguales.
*   **Reason for Rejection**: Rechazado por el autor: traducir unas 560 líneas
    (`docs/CLIENTE-SERVIDOR.md` y las dos guías) cuesta menos que dejar fuera a
    quien no lee español. Un README bilingüe duplica el trabajo de cada cambio.

### Alternativa H: Medir la calidad en español antes de optimizar (D4)

*   **Pros**:
    *   Con un set público en español, se vería si la transcripción en español
        empeora.
    *   Con el chequeo de nombres en sesiones propias, se usarían reuniones
        reales.
*   **Cons**:
    *   Los sets públicos en español más usados son habla leída o de una sola
        persona por grabación, así que no prueban la diarización.
    *   El chequeo de nombres solo cuenta nombres.
    *   El español es el 3 % de las sesiones que guardan el idioma (7 frente a
        240).
*   **Reason for Rejection**: Rechazado por el autor. El README dice que la
    calidad está medida en inglés. El riesgo que queda: si se escribe el
    diseño sin PyTorch, ese diseño tiene que medir el español, porque la
    cuantización puede afectar más a un idioma que a otro.

### Alternativa I: Soportar solo lo medido, o el Mac como servidor (D5)

*   **Pros**:
    *   Soportar solo lo medido no da trabajo extra, y todo lo que dice el
        README está comprobado.
    *   El Mac como servidor abriría Jarvis a quien solo tiene Mac.
*   **Cons**:
    *   Soportar solo lo medido deja fuera a quien no tiene GPU NVIDIA.
    *   En el Mac, Qwen3 correría sobre torch con MPS, sin medir, y Whisper
        (CTranslate2) no usa su GPU. Tampoco está claro qué partes de pyannote
        corren en MPS.
*   **Reason for Rejection**: Rechazado por el autor. Se añade un modo CPU
    medido (3d), que cubre a quien no tiene GPU con un costo conocido.

### Alternativa J: Un límite fijo de líneas por archivo

*   **Pros**: es fácil de comprobar en el CI.
*   **Cons**: invita a partir archivos solo para cumplir la cifra. En `cli.py`
    lo que cuesta leer son dos funciones de 855 y 606 líneas, no el archivo.
*   **Reason for Rejection**: Rechazado por el autor: un límite fijo obliga a
    partir archivos que se leen bien, y no arregla las dos funciones largas de
    `cli.py`. Las 800 líneas de G4 quedan como guía, y la Fase 4 parte por
    responsabilidad.

### Alternativa K: Medir la velocidad en una reunión propia en vez de en AMI

*   **Pros**: es una reunión real, como las de cada día.
*   **Cons**: es privada. Nadie más puede repetir la medida, y no se puede
    publicar en `results.tsv`.
*   **Reason for Rejection**: Rechazado por el autor: una medida privada no se
    puede repetir ni publicar. G2 se mide en AMI, y la reunión propia de 39
    minutos solo confirma.

### Alternativa L: Mezclar las Fases 1 y 2 en `main` antes que el resto

*   **Pros**: las ramas se separan menos, y el repo está listo para publicar
    antes. Las Fases 1 y 2 no cambian la salida, y la prueba de salida
    idéntica lo comprueba.
*   **Cons**: `main`, que graba cada día, cambia antes de que nada se pruebe con
    reuniones reales. Un archivo movido puede romper algo que las pruebas no
    ven, como una ruta de `tools/` que usa un skill de fuera del repo.
*   **Reason for Rejection**: Rechazado por el autor: `main` no cambia hasta
    que todo esté validado. Las Fases 1 y 2 tocan sobre todo pruebas, docs y
    archivos de dependencias, que los arreglos de `main` casi no tocan, así que
    mezclarlas antes ahorra pocos conflictos.

### Alternativa M: Borrar los modos que no se miden (D6)

*   **Pros**: menos código que mantener en público y que partir en la Fase 4.
    Todo lo que se publica está medido.
*   **Cons**: el Mac pierde el flujo todo local. Si el PC está apagado o sin
    red, por ejemplo en un viaje, el Mac solo graba, y la sesión espera en la
    carpeta de salida hasta que vuelve el servidor. Quien solo tiene un Mac no
    puede usar Jarvis.
*   **Reason for Rejection**: Rechazado por el autor: el flujo local del Mac es
    la reserva cuando el servidor no está, y eso vale más que el costo de
    mantener los modos sin medir. El README dice qué está medido y qué no.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Privacidad.** El riesgo principal de la tarea es publicar datos de
    terceros: nombres de colegas y de la empresa. Lo reducen la prueba de
    datos privados, que también corre antes de cada push, gitleaks y las
    comprobaciones del historial de la Fase 6. Las listas con los datos reales
    nunca entran en el repo.

## Risks & Limits

**Modos de fallo**

| Qué puede fallar | Qué se hace |
|---|---|
| El servidor de prueba escribe mal notas o sesiones. | Solo escribe en copias, dentro de `~/jarvis-test/` y fuera de Syncthing. La comparación con las sesiones reales del paso 5 de la Fase 5 lo detecta. |
| El servidor de prueba toca algo de producción. | Cada uno tiene su puerto, su cola, su imagen y su HOME. El paso 4 de la Fase 5 comprueba que ninguna ruta de la configuración de prueba apunta a los datos reales. |
| Qwen3 se queda sin memoria, por ejemplo si los dos servidores corren a la vez o en el modo en paralelo de 3e. El runner pasa a Whisper con solo un aviso en el log, y la nota sale con peor texto. | El servidor de prueba solo se enciende con la cola de producción en pausa, y nunca durante el viaje. En 3e, si Qwen3 falla en paralelo, se repite en serie antes de pasar a Whisper. La Fase 5 busca ese aviso en el log. |
| La grabación con el cliente del worktree falla a mitad de reunión, y se pierde. | Esa grabación es una llamada de prueba o una reunión que también graba otra máquina (paso 5 de la Fase 5). |
| Después de mezclar, producción deja de llegar a los clientes por Tailscale o de archivar el audio, porque la Fase 1 sacó esos valores de `docker-compose.yml`. | El paso 6 de la Fase 5 los pone en el `.env` de producción, y comprueba que `docker compose config` da lo mismo antes y después, salvo la forma de `env_file`. |
| Después de mezclar, un fallo que la validación no vio escribe en los datos reales. | La copia del paso 6 de la Fase 5. La mezcla es un merge commit, y `git revert -m 1` la deshace. |
| La reescritura del historial deja un dato personal, o cambia algo que no debía. | Las comprobaciones del paso 6 de la Fase 6. Se reescribe en un clon aparte, y el repo privado original no se borra. |
| Un `git push` desde un clon viejo sube el historial privado al repo público, si los dos repos tienen el mismo nombre. | El paso 8 de la Fase 6: antes de crear el público, se renombra el privado y se cambia `origin` en cada clon. |
| Una máquina deja de grabar al pasar al repo público. | El paso 9 de la Fase 6: el clon viejo se borra solo después de una grabación de prueba. |
| La licencia de un modelo no deja que otra persona lo descargue para este uso. | El autor comprueba las licencias en la Fase 1, antes de escribir el README. Un modelo que no lo permita sale de la configuración por defecto, y el README explica cómo lo descarga cada persona con su cuenta. |

**Seguridad**

*   El servidor está pensado para una sola persona dentro de su red de
    Tailscale. Escucha en la IP de Tailscale y en 127.0.0.1, usa HTTP sin
    cifrar dentro de esa red y pide un token (`JARVIS_TOKEN`). En la web solo
    entra el dueño del nodo.
*   Con `JARVIS_BIND=0.0.0.0` escucharía en toda la red local, sin cifrar. El
    README dice que eso no se soporta.
*   El contenedor recibe el socket de Tailscale solo si se usa
    `docker-compose.tailscale.yml`.
*   Un `SECURITY.md` explica cómo avisar de un fallo de seguridad: con un aviso
    privado de GitHub.
*   El CI no usa secretos, así que un PR desde un fork no puede leer nada. Se
    mantiene así.

**Límites**

*   Hay una GPU y una cola, así que se procesa una reunión a la vez.
*   La VRAM y la RAM que hacen falta son las que mida la Fase 0. Hoy solo se
    conoce el pico de Qwen3, unos 7,6 GB (`jarvis/remote/settings.py`). El
    README y `gpu_min_free_gb` usan la cifra medida.
*   Disco: 13,5 GB la imagen del servidor y unos 6,8 GB los modelos, más el
    audio que se guarde.
*   La instalación limpia se hace con otro usuario en el mismo PC. Ese PC ya
    tiene el driver de NVIDIA, el NVIDIA Container Toolkit, Compose y la
    imagen base de CUDA, así que la prueba no cubre instalarlos. Tampoco
    prueba el modo CPU en una máquina sin GPU: el paso 2 de la Fase 6 lo
    prueba en el PC, con la GPU oculta al contenedor.

--------------------------------------------------------------------------------

## Additional Resources

*   [`docs/adr/PLAN-mejoras-anarlog.md`](../adr/PLAN-mejoras-anarlog.md): la
    comparación con anarlog y las mediciones de Qwen3.
*   [`docs/bench/results.tsv`](../bench/results.tsv): todas las filas del
    bench, con la línea base (las filas `<base>` que añade la Fase 0).
*   [`docs/CLIENTE-SERVIDOR.md`](../CLIENTE-SERVIDOR.md) y
    [`docs/adr/ADR-001-cliente-servidor.md`](../adr/ADR-001-cliente-servidor.md):
    el diseño del servidor y de la cola.
*   Las releases de anarlog en GitHub
    (`github.com/fastrepl/anarlog/releases`): el tamaño de sus instaladores.

## Future Improvements

*   **Un diseño sin PyTorch.** Solo si la medición 3c cumple G1. Tiene que
    medir también el español (D4).
*   **Una imagen solo para CPU, con torch para CPU.** Ahorraría unos 6 GB a
    quien no tiene GPU. Quedó fuera de esta tarea para no mantener dos imágenes.
*   **Pasar a Qwen3 solo los nombres de cada workstream.** Hoy recibe el
    catálogo entero.
*   **Guardar los WAV como FLAC.** Ocupan menos en disco y no pierden calidad.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Las rutas son relativas a la raíz del repo, salvo las que empiezan por `~`, que
viven fuera de él y nunca se commitean. "Mover" quiere decir `git mv`, para que
el historial siga el archivo.

Las órdenes se corren desde el worktree, `~/python/assistant-tuning`, salvo que
digan otra cosa:

*   **`PY`** es `~/python/assistant/.venv/bin/python`. El worktree no tiene
    entorno propio, y ningún paso reinstala el entorno.
*   **Cómo se corre el código del worktree.** `$PY -m …` desde el worktree, y
    `$PY tools/<script>.py`, corren el código del worktree, porque ponen la
    carpeta del worktree primero en la ruta de Python. Los ejecutables de
    `.venv/bin` (`jarvis`, `jarvis-client`, `jarvis-server`) no sirven para
    esto, porque corren el código de `main`.
*   **`JARVIS_PYTHON=$PY`** sirve para `jarvis-cli`, para el lanzador de
    grabación y para el hook `pre-push`.

### Fase 0 — Punto de partida

#### Fuera del repo

1.  **Revocar la clave de mayo** en Hugging Face (Settings → Access Tokens).
    Se comprueba con
    `curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $CLAVE" https://huggingface.co/api/whoami-v2`,
    que tiene que dar `401`. La clave se copia de los commits `6ce1f5e` y
    `f1a27f2` y no se escribe en ningún archivo.
2.  **Crear el worktree.**
    *   Primero termina el test final de `docs/adr/PLAN-mejoras-anarlog.md`,
        que usa la GPU, y su rama se mezcla en `main`:
        `git -C ~/python/assistant merge --ff-only feat/anarlog-fase2`. Esa
        rama cambia `tools/run_whisperx.py` y `tools/eval_bench.py`. Si se
        quedara fuera, chocaría con las Fases 3 y 4 en la mezcla de la Fase 5.
    *   El `main` que resulta es `<base>`. El worktree sale de él:
        `git -C ~/python/assistant worktree add -b feat/tuning ~/python/assistant-tuning main`.
    *   Este diseño y sus informes ya están commiteados en `main` (`efd3554`),
        así que llegan con el worktree. No hay que moverlos.
3.  **Las mediciones base.** Se hacen antes de cualquier commit en el worktree:
    *   Se pausa la cola de producción (panel, **Cola**). Con `nvidia-smi` se
        comprueba que ningún proceso usa la GPU.
    *   **El bench se corre tres veces.** En cada corrida `<n>`, mientras corre
        el bench, otra terminal guarda la VRAM:
        `nvidia-smi --query-gpu=timestamp,memory.used --format=csv,noheader -lms 500 > ~/.cache/jarvis-bench/baseline/vram-<n>.csv`.
        El bench es:
        `$PY -c 'import resource,subprocess,sys; r=subprocess.run(sys.argv[2:]); open(sys.argv[1],"w").write(f"{resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss} KB\n"); sys.exit(r.returncode)' ~/.cache/jarvis-bench/baseline/rss-<n>.txt $PY tools/eval_bench.py run --split validation --shard 0 --asr qwen3 --label "baseline <base>, run <n>/3"`.
        El envoltorio hace lo que hacía `/usr/bin/time -v`, que no está
        instalado: lanza el bench, espera a que acabe y guarda el
        `ru_maxrss` de sus hijos.
    *   Después de cada corrida, el `hyp.json` de cada reunión se copia como
        `hyp.baseline-<n>.json` en su carpeta de
        `~/.cache/jarvis-bench/ami-validation-0/`, porque la corrida
        siguiente lo sobrescribe.
    *   **Qué sale de ahí:**
        *   **La calidad de G1.** Es la de las tres filas, y tiene que ser la
            misma en las tres.
        *   **El tiempo de G2.** Es la mediana de los tres `runner_s`. La
            dispersión es la diferencia entre la corrida más rápida y la más
            lenta.
        *   **Los segundos de cada fase.** Están en `timings`, dentro de cada
            `hyp.baseline-<n>.json`: `whisper` (el ASR, aunque sea Qwen3),
            `align` y `diarize`.
        *   **El pico de VRAM.** Es el máximo de `vram-<n>.csv` menos lo que
            marcaba antes de empezar.
        *   **El pico de RAM.** Es el número de `rss-<n>.txt`, en KB. Es el
            del proceso más grande, el runner o el
            subproceso de Qwen3, no la suma de los dos.
    *   **El commit de cada fila.** La primera fila sale con `<base>`. Las
        otras dos salen con `<base>-dirty`, porque la primera ya cambió
        `results.tsv`. La etiqueta dice qué corrida es cada fila.
    *   **La reunión propia de 39 minutos**, la de
        `docs/adr/PLAN-mejoras-anarlog.md`, se corre una vez con
        `tools/run_whisperx.py`, y se apunta su tiempo. No se publica.
    *   Al acabar, se reanuda la cola.

#### 1. `docs/bench/results.tsv` (primer commit)

*   **Qué cambia y por qué:** el primer commit de `feat/tuning` lleva las tres
    filas de la línea base. Va antes que cualquier cambio de código, para que
    la línea base sea la de `<base>` tal cual.

#### 2. `docker-compose.yml` (Modificar)

*   **Qué cambia y por qué:** `image: jarvis-server:latest` pasa a
    `image: jarvis-server:${JARVIS_IMAGE_TAG:-latest}`.
    *   Con el valor por defecto, hace lo mismo que hoy.
    *   Con `JARVIS_IMAGE_TAG=tuning`, construir desde el worktree crea
        `jarvis-server:tuning` y no toca `jarvis-server:latest`, que es la
        imagen de producción.
*   **Comprobación:**
    *   `docker compose --env-file ~/python/assistant/.env config --images` da
        `jarvis-server:latest`.
    *   Con `JARVIS_IMAGE_TAG=tuning` delante, da `jarvis-server:tuning`.

### Fase 1 — Publicable

#### Fuera del repo

1.  **La lista privada: `~/.config/jarvis/private-denylist.txt` (Crear).**
    *   **Formato.** Una entrada por línea. Cada entrada se busca como palabra
        completa y sin distinguir mayúsculas.
    *   **Qué lleva:**
        *   el nombre de la empresa y sus variantes;
        *   los correos del autor;
        *   cada IP de Tailscale completa que aparece en los docs. Hoy están en
            `docs/CLIENTE-SERVIDOR.md:39` y en
            `docs/adr/ADR-001-cliente-servidor.md:24-26`;
        *   la ruta `/home/<usuario real>`;
        *   los nombres de máquina;
        *   el identificador de la app de macOS
            (`docs/CLIENTE-SERVIDOR.md:126`);
        *   el número de serie del casco (`scripts/jarvis-record-linux:114-115`);
        *   los primeros 8 caracteres de la clave de mayo.
    *   **Palabras comunes.** Algunas partes de nombres del catálogo son
        también palabras comunes en español, como el verbo «dan». Buscadas sin
        distinguir mayúsculas, harían fallar cualquier doc en español. Una
        línea `!palabra` no la quita de la búsqueda: la pasa a buscarse
        distinguiendo mayúsculas, tal como está escrita en el catálogo. Así
        «dan» no salta, y el nombre escrito con mayúscula sigue vigilado.
    *   **Variantes.** Las que encuentra el paso 2 también entran aquí.
2.  **El mapa de reemplazos: `~/.config/jarvis/history-replacements.txt`
    (Crear).** Sirve para los archivos (paso 3) y para el historial (Fase 6).
    *   **Primero se buscan las variantes.** Una orden de un solo uso junta las
        palabras distintas de los archivos (`git ls-files`, sin binarios) y del
        historial (`git log --all -p --format=%B`).
        *   **Qué marca.** Para cada nombre de la lista, marca las palabras que
            cumplen tres cosas: empiezan por la misma letra, tienen 4 letras o
            más y dan
            `difflib.SequenceMatcher(None, a.lower(), b.lower()).ratio() >= 0.8`.
            Con ese umbral entra una letra de más, de menos o cambiada en un
            nombre de 4 letras o más. También marca las formas en minúsculas
            y los slugs.
        *   **La revisión.** El autor revisa la lista a mano. Una variante real
            entra en el mapa y en la lista privada. Lo que no lo es, se
            descarta.
    *   **El formato** es el de `git filter-repo`, con una regla por línea:
        `regex:(?<!\w)Nombre(?!\w)==>Inventado`.
        *   Se usan esos límites y no `\b`, porque `\b` no corta después de
            una letra con tilde, como en «José».
        *   Las reglas más largas van primero, por ejemplo «Nombre Apellido»
            antes que «Nombre».
    *   **Qué cubre:**
        *   cada palabra de cada nombre del catálogo, canónico y alias, y cada
            slug;
        *   los nombres de los hubs de workstreams;
        *   cada entrada de la lista privada;
        *   la clave de mayo, que pasa a `REDACTED`.
    *   **Los marcadores:**
        *   la IP pasa a `<tailscale-ip>`;
        *   el correo, a `you@example.com`;
        *   la ruta personal, a `/home/<usuario>`;
        *   cada máquina, a `pc`, `laptop` o `mac`;
        *   el identificador de la app de macOS, a `com.example.jarvis`;
        *   las URL de clonado del repo privado, a
            `https://github.com/<owner>/jarvis`. La URL real la pone la
            Fase 6.
    *   **Reglas para los nombres inventados:**
        *   El mapa va por nombre, no por persona. Cada nombre real tiene un
            solo nombre inventado, y ningún inventado se repite.
        *   El inventado empieza por la misma letra que el real, para que no
            cambie el orden alfabético que comprueban las pruebas
            (`jarvis/obsidian/index.py:438` ordena por nombre).
        *   Si dos personas reales comparten nombre de pila, sus inventados
            también.
        *   Una errata de un nombre real se vuelve la misma errata del
            inventado.
        *   Ningún inventado puede estar en el catálogo. Si lo estuviera,
            `tests/test_no_private_data.py` fallaría.
3.  **Aplicar el mapa a los archivos.** Se hace con todo commiteado y con la
    misma herramienta que la Fase 6, así que el resultado es el mismo:

    ```text
    git clone --no-local --single-branch --branch feat/tuning ~/python/assistant /tmp/jarvis-map
    git -C /tmp/jarvis-map filter-repo --replace-text ~/.config/jarvis/history-replacements.txt
    git fetch /tmp/jarvis-map feat/tuning:map-applied
    git checkout map-applied -- .
    git branch -D map-applied && rm -rf /tmp/jarvis-map
    ```

    Después se revisa `git diff`.
    *   El mapa solo debe cambiar comentarios, docstrings, textos de ayuda,
        pruebas y docs. Si cambia una cadena que usa la lógica, se revisa a
        mano.
    *   Las pruebas tienen que seguir pasando.
    *   El cambio va en un commit propio.
4.  **Activar el hook:**
    `git -C ~/python/assistant config core.hooksPath scripts/git-hooks`.
    *   Vale para todos los checkouts del repo.
    *   Hoy no hay ningún hook activo en `.git/hooks`, así que no se pierde
        ninguno.
    *   En un checkout que todavía no tiene esa carpeta, como `main` hasta la
        mezcla, git no corre ningún hook.
5.  **Las licencias de los modelos.** Se leen en la página de cada modelo que
    se descarga:
    *   `pyannote/speaker-diarization-community-1` y
        `pyannote/segmentation-3.0`;
    *   el Qwen3-ASR que carga `tools/asr_qwen3.py`;
    *   `mobiuslabsgmbh/faster-whisper-large-v3-turbo`;
    *   los dos wav2vec2 de torchaudio, el de inglés y el de español.

    Lo que digan va a la sección de modelos del README (Fase 2, entrada 7). Si
    una licencia no deja que otra persona descargue el modelo para este uso,
    se sigue lo que dice *Risks & Limits*.

#### 1. `tests/test_no_private_data.py` (Crear)

*   **Tipo:** prueba de pytest.
*   **La lista.** Una función arma el conjunto de palabras que no pueden
    aparecer:
    *   **Del catálogo** (`load_people(default_people_path())`): cada palabra de
        3 letras o más de `Person.names()`, y `Person.slug`.
    *   **Los nombres de los hubs:**
        `workstream_catalog(resolve_paths(load_cfg()).workstreams_dir)`.
        *   `load_cfg` viene de `jarvis/remote/tasks.py`.
        *   Solo se usa si `workstreams_dir` está configurada. `Path("")`
            quiere decir que no lo está, y leer esa ruta leería la raíz del
            repo.
    *   **De la lista privada:** las líneas que no empiezan por `!`.
    *   **Dos listas.** Las palabras de las líneas `!` salen de la lista sin
        mayúsculas y pasan a una segunda lista, con las mayúsculas del
        catálogo.
*   **`scan_tree(root, nocase, exact)`.** Escribe cada lista en un archivo
    temporal y corre `git grep -l -I -w -F -f <archivo>` en `root` dos veces:
    con `-i` para `nocase`, y sin `-i` para `exact`. Devuelve la unión de los
    archivos que coinciden. `git grep` sale con 1 cuando no encuentra nada;
    con otro código que no sea 0, la función lanza el error de git.
*   **`test_tree_clean`.** Llama a `scan_tree` en la raíz del repo. Si
    encuentra algo, falla y lista solo los archivos, nunca la palabra.
*   **`test_history_clean`.**
    *   Solo corre con `JARVIS_PRIVATE_SCAN_HISTORY=1`.
    *   Pasa `git log --all -p --format=%B` por
        `grep -c -I -w -F -f <archivo>`, con `-i` para la primera lista y sin
        `-i` para la segunda, y falla si alguna cuenta no es 0.
    *   `--format=%B` deja fuera las cabeceras de los commits, donde está el
        correo de autor que G5 acepta.
    *   Imprime solo la cuenta.
*   **Cuándo se saltan.** Si no existen ni el catálogo ni la lista privada,
    como en el CI público, las dos pruebas se saltan. Con
    `JARVIS_PRIVATE_SCAN=required` fallan en vez de saltarse.
*   **`test_scan_reports_files_not_words`.** Planta palabras en un repo git
    temporal y llama a `scan_tree` con listas de prueba. Comprueba tres
    cosas:
    *   devuelve el archivo, y el mensaje de fallo nombra el archivo y no la
        palabra;
    *   una palabra de la primera lista se encuentra en minúsculas;
    *   una palabra de la segunda lista se encuentra con mayúscula y no en
        minúsculas.

#### 2. `scripts/git-hooks/pre-push` (Crear)

*   **Qué cambia y por qué:** el hook corre
    `JARVIS_PRIVATE_SCAN=required "${JARVIS_PYTHON:-.venv/bin/python}" -m pytest -q tests/test_no_private_data.py`,
    y para el push si falla.
    *   Se guarda en git como ejecutable.
    *   En el worktree, el autor fija `JARVIS_PYTHON=$PY`.

#### 3. `LICENSE` (Crear)

*   **Qué cambia y por qué:** el texto MIT con "Copyright (c) 2026 Jarvis
    contributors", como dice `pyproject.toml`. Sin este archivo, GitHub no
    detecta la licencia, y falta el texto que la MIT pide incluir con el
    código.

#### 4. Archivos con datos personales (Modificar: los cambia el paso 3 de "Fuera del repo")

*   **La lista de archivos sale de la prueba.** Antes de aplicar el mapa,
    `test_tree_clean` dice qué archivos tienen datos personales. Hoy son, al
    menos, estos:
*   **Código:**
    *   `jarvis/export_obsidian.py`
    *   `jarvis/label_speakers.py`
    *   `jarvis/people.py`
    *   `jarvis/remote/tasks.py`
    *   `jarvis/remote/web/static/app.js`
    *   `jarvis/transcribe.py`
    *   `scripts/jarvis-record-macos`
    *   `tools/eval_transcription.py`
    *   `tools/eval_voiceid_enrollment.py`
    *   `tools/names_check.py`
*   **Pruebas:**
    *   `tests/conftest.py`
    *   `tests/remote/test_label_page.py`
    *   `tests/remote/test_server.py`
    *   `tests/test_archive_audio.py`
    *   `tests/test_correct.py`
    *   `tests/test_eval_transcription.py`
    *   `tests/test_export_obsidian_crosssession.py`
    *   `tests/test_export_obsidian_e2e.py`
    *   `tests/test_export_obsidian_helpers.py`
    *   `tests/test_export_obsidian_links.py`
    *   `tests/test_export_obsidian_stats.py`
    *   `tests/test_export_obsidian_tasks_format.py`
    *   `tests/test_export_obsidian_wikilink.py`
    *   `tests/test_topic_synthesis.py`
    *   `tests/test_topic_synthesis_links.py`
    *   `tests/test_transcription_instrumentation.py`
    *   `tests/test_voiceid.py`
*   **Docs y configuración:**
    *   `.env.example`
    *   `README.md`
    *   `JARVIS_ROADMAP.md`
    *   `docs/CLIENTE-SERVIDOR.md`
    *   `docs/HANDOFF-MAC.md`
    *   `docs/PC-ARRANQUE-DESATENDIDO.md`
    *   `docs/adr/ADR-001-cliente-servidor.md`
    *   `docs/adr/PLAN-cliente-servidor.md`
    *   `docs/adr/PLAN-mejoras-anarlog.md`
    *   `docs/adr/arquitectura-cliente-servidor.html`
    *   `docs/adr/arquitectura-cliente-servidor.json`
    *   `docs/adr/review/RESOLUCION.md`
    *   `docs/adr/review/codebase_details_report.md`
    *   `docs/adr/review/design_critic_report.md`
    *   `docs/adr/review/implementation_readiness_report.md`
    *   `docs/adr/review/zoom_out_report.md`
    *   `docs/bench/results.tsv`
    *   `docs/designs/PLAN-optimizar-y-publicar.md`
    *   `docs/designs/review/*.md`
*   **Este documento.** Sus ejemplos ya usan nombres inventados y
    `/home/<usuario>`. Al aplicarle el mapa solo cambia lo que cite de los
    informes de revisión.

#### 5. `config.toml.proposed` (Borrar)

*   **Qué cambia y por qué:** su `proper_nouns` tiene nombres reales y haría
    fallar la prueba de esta fase. Por eso se borra aquí, y no en la Fase 2.
*   **Antes de borrarlo:**
    *   Se comprueba con `tomllib` que cada una de sus claves aparece en su
        sección de `config.example.toml`, leída como la lee
        `tests/test_config_example_defaults.py`.
    *   Si falta alguna, se añade comentada en su sección, después de la línea
        con el valor por defecto.

#### 6. `scripts/jarvis-record-linux` (Modificar)

*   **El casco.** `JABRA_MIC` y `JABRA_OUT` pasan a ser dos variables de
    entorno, `JARVIS_PREFERRED_MIC` y `JARVIS_PREFERRED_MONITOR`, vacías por
    defecto.
    *   Si están definidas y el micrófono está conectado, se usan como hoy.
    *   El autor las fija en `~/.config/environment.d/jarvis.conf`, que el
        lanzador ya carga.
    *   Sin ellas, Jarvis usa `[audio] mic_device_name` o los dispositivos por
        defecto de PipeWire, como hoy cuando el casco no está conectado.
*   **El terminal.** La orden que abre el terminal pasa a un array de bash,
    `TERM_CMD`:
    *   Si `JARVIS_TERMINAL` está definida, se parte en palabras con
        `read -ra`. Su valor no puede llevar comillas.
    *   Si no lo está y existen `uwsm-app` y `ghostty`, es la orden de hoy:
        `uwsm-app -- ghostty "--title=Jarvis — recording" --class=jarvis-record -e`.
    *   Si no, es `"$TERMINAL" -e` cuando `$TERMINAL` está definida, y
        `xterm -e` cuando tampoco lo está.

    La última línea pasa a
    `exec "${TERM_CMD[@]}" env JARVIS_RECORD_INNER=1 JARVIS_TITLE="$_title" "$0"`.
    El título es un solo elemento del array, así que sus espacios no lo parten.
    En la máquina del autor no cambia nada.
*   **El Python y la configuración.**
    *   `PYBIN` pasa a `${JARVIS_PYTHON:-$REPO_ROOT/.venv/bin/python}`, como
        en `jarvis-cli`.
    *   `_resolve_sessions_dir` lee
        `${XDG_CONFIG_HOME:-$HOME/.config}/jarvis/config.toml`, como
        `jarvis/configfile.py:252`.

    La Fase 5 graba con el lanzador del worktree gracias a estos dos cambios.
*   **Lo que sigue igual.** Los comentarios citan Hyprland solo como ejemplo,
    y el enlace `~/.local/bin/jarvis-record` sigue apuntando aquí.
*   **Comprobación:**
    *   `bash -n scripts/jarvis-record-linux` no da errores.
    *   En el PC, `SUPER + R` abre la misma ventana de Ghostty que hoy.

#### 7. `examples/omarchy/README.md` y `examples/omarchy/jarvis_status.sh` (Crear)

*   **Qué cambia y por qué:** la integración del autor con Omarchy, como
    ejemplo (decisión D1):
    *   El atajo de Hyprland (`SUPER + R` → `~/.local/bin/jarvis-record`).
    *   El script de estado de la barra, copiado de
        `~/.config/omarchy/bar/scripts/jarvis_status.sh`, con las rutas
        pasadas a `$HOME` y XDG.
    *   Cómo arranca una grabación el calendario. Está en
        `~/.config/omarchy/shell.json`.
*   **Lo que no cambia.** Los archivos originales, que están fuera del repo.

#### 8. `docker-compose.yml` (Modificar)

*   **Qué cambia y por qué:** cinco cambios, para que sirva en otra máquina.
    En el PC no cambia lo que hace:
    *   `TZ: ${TZ:-America/Bogota}` pasa a `TZ: ${TZ:-UTC}`.
    *   `env_file` pasa a la forma larga: `path:`, con la ruta de hoy, y
        `required: false`. Esta forma necesita Compose 2.24 o más nuevo.
    *   La carpeta de audio por defecto pasa de `/mnt/media/Jarvis_Audio` a
        `${JARVIS_HOME}/Jarvis_Audio`, en los dos lados del montaje.
    *   El montaje del socket de Tailscale sale de este archivo y pasa a
        `docker-compose.tailscale.yml`.
    *   El comentario del principio deja de hablar del PC del autor y remite
        al README.
*   **Comprobación:**
    `JARVIS_TOKEN=x JARVIS_HOME=/tmp/jarvis-config-check docker compose config --quiet`
    sale con 0. Es decir, el archivo es válido sin archivo de secretos y sin
    Tailscale.

#### 9. `docker-compose.tailscale.yml` (Crear)

*   **Qué cambia y por qué:** solo añade al servicio `jarvis-server` el
    volumen
    `/var/run/tailscale/tailscaled.sock:/var/run/tailscale/tailscaled.sock`.
    *   Compose suma los volúmenes de los dos archivos.
    *   Se activa con
        `COMPOSE_FILE=docker-compose.yml:docker-compose.tailscale.yml` en el
        `.env`.

#### 10. `.env.example` (Modificar)

*   **Qué cambia y por qué:** el archivo pasa a inglés y a valores genéricos:
    *   `JARVIS_HOME=/home/<usuario>`, con una nota: tiene que ser una ruta
        absoluta, porque compose no expande `~`.
    *   `JARVIS_UID` y `JARVIS_GID`, con una nota: sus valores son los de
        `id -u` e `id -g`.
    *   `TZ=UTC`.
    *   Una línea comentada `COMPOSE_FILE=docker-compose.yml:docker-compose.tailscale.yml`,
        con la nota "with Tailscale".
    *   Líneas comentadas para `JARVIS_IMAGE_TAG`, `JARVIS_VAULT`,
        `JARVIS_AUDIO_ARCHIVE` y `JARVIS_SECRETS_FILE`, con rutas bajo
        `/home/<usuario>`.

#### 11. `examples/sample/ami-IB4003-2min.flac` y `examples/sample/ATTRIBUTION.md` (Crear)

*   **Qué es el audio.** El tramo de 31:00 a 33:00 de la reunión IB4003 de
    AMI, con 4 hablantes, que hablan 63, 42, 37 y 19 s. Ocupa unos 2 MB.
*   **Cómo se hace:**
    `ffmpeg -ss 1860 -t 120 -i ~/.cache/jarvis-bench/ami-validation-0/IB4003/others.wav -ac 1 -ar 16000 -c:a flac examples/sample/ami-IB4003-2min.flac`.
*   **`ATTRIBUTION.md`**, en inglés: "AMI Meeting Corpus, meeting IB4003, ©
    University of Edinburgh, CC BY 4.0
    (https://creativecommons.org/licenses/by/4.0/). Taken from the
    `edinburghcstr/ami` dataset on Hugging Face. Changes: each speaker's
    headset clips laid on one track at their start times, as
    `tools/eval_bench.py` does, and cut to 31:00–33:00, 16 kHz mono FLAC."
*   **Por qué:** el CUJ 2. Es el único audio del repo.

#### 12. `SECURITY.md` (Crear)

*   **Qué cambia y por qué:** en inglés, dice cómo avisar de un fallo de
    seguridad: con un aviso privado de GitHub (Security → Report a
    vulnerability). También dice para qué está pensado el servidor:
    *   una sola persona, dentro de su red de Tailscale;
    *   HTTP sin cifrar dentro de esa red;
    *   `JARVIS_BIND=0.0.0.0` no se soporta.

    El aviso privado se activa al crear el repo público (Fase 6).

#### 13. `.gitleaksignore` (Crear)

*   **Qué cambia y por qué:** lleva las dos huellas de la clave de mayo, tal
    como las imprime `gitleaks git --verbose` (`Fingerprint:`), y nada más.
    Así el CI no falla por esa clave mientras siga en el historial privado.
    La Fase 6 borra este archivo.

#### 14. `.github/workflows/tests.yml` (Modificar)

*   **Qué cambia y por qué:** un job nuevo, `secrets`, que detecta un secreto
    nuevo antes de que llegue a `main`:
    *   Corre `actions/checkout@v4` con `fetch-depth: 0`, que es una opción del
        checkout, para que gitleaks vea todo el historial.
    *   Después corre `gitleaks/gitleaks-action@v2` con
        `GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}` y
        `GITLEAKS_ENABLE_COMMENTS: false`.
    *   El job tiene `permissions: contents: read`.
*   **El token.** `GITHUB_TOKEN` es el token que GitHub crea en cada corrida,
    no un secreto del repo. Un PR desde un fork recibe uno de solo lectura.
*   **Comprobación:** en el primer push, el job pasa. La action es gratuita
    para repos de una cuenta personal.

#### Notas de la implementación (2026-12-22)

*   **Variantes.** La búsqueda dio 86 candidatas; 16 son variantes reales y
    entran en el mapa. La lista, marcada, está en
    `~/.config/jarvis/name-variants-review.txt`. El autor la revisa antes de
    la Fase 6.
*   **El mapa** tiene 427 reglas. Cambios frente al plan:
    *   El límite de palabra también acepta un escape `\n`, `\t` o `\r`
        justo antes del nombre. Sin eso, un nombre al principio de una cadena
        con `"\n..."` no se cambiaba.
    *   Los hubs y los proyectos se cambian en cualquier combinación de
        mayúsculas, no solo como se escriben en el vault.
    *   Cubre además los nombres de los proyectos del vault, dos siglas
        internas y dos nombres internos de producto.
    *   Un nombre de pila se cambió por otro que sigue a 2 ediciones de
        «this», para que `test_common_word_can_sit_inside_the_cap` pruebe lo
        mismo.
    *   El mapa no cambia su propia salida: la segunda pasada solo tocó las
        dos líneas que tenía que tocar.
    *   Aplicado en memoria a todo `git log --all -p --format=%B`, la prueba
        del guardián no encuentra nada. La Fase 6 debería pasar a la primera.
*   **La lista privada** tiene un tercer tipo de línea, `-palabra`: quita esa
    palabra de la búsqueda por palabras sueltas. Es para una parte de un
    nombre que es una palabra corriente incluso con mayúscula. Las otras
    palabras del nombre y el slug siguen vigilando a esa persona.
*   **Una entrada que el plan no tenía: `jarvis/config.py`.** Sus valores por
    defecto de `project_map` (75 temas del autor) y `default_project` eran
    datos de esta instalación. Ahora son `{}` y `""`. El cargador no leía
    `[summarize.topic_synthesis]` ni `project_map`, aunque
    `config.example.toml` decía que se podían cambiar; ahora los lee, con una
    prueba. El mapa del autor espera en
    `~/.config/jarvis/project-map.pending.toml`, porque `main` avisa de las
    claves nuevas.
*   **gitleaks** encuentra una sola huella, no dos: el segundo commit de mayo
    solo borró la clave, y gitleaks no informa de las líneas borradas.
*   **Las licencias de los modelos:**

    | Modelo | Licencia | Condición |
    |---|---|---|
    | `pyannote/speaker-diarization-community-1` | CC BY 4.0 | aceptar los términos en HF y usar un token |
    | `pyannote/segmentation-3.0` | MIT | ídem |
    | `pyannote/embedding` (voice ID) | MIT | ídem |
    | `Qwen/Qwen3-ASR-1.7B` | Apache 2.0 | |
    | `Qwen/Qwen3-ForcedAligner-0.6B` (opción del runner) | Apache 2.0 | |
    | `faster-whisper-large-v3-turbo` (el repo pasó a `dropbox-dash/`; HF redirige) | MIT | |
    | wav2vec2 de torchaudio, inglés (`WAV2VEC2_ASR_BASE_960H`) | MIT | |
    | wav2vec2 de torchaudio, español, francés, alemán, italiano (VoxPopuli) | CC BY-NC 4.0 | solo uso no comercial |

    Los VoxPopuli solo se usan al alinear una reunión en esos idiomas.
    Pregunta para el autor: ¿se quitan de la configuración por defecto, como
    dice *Risks & Limits*, o basta con avisarlo en el README?
*   **Pendiente para cuando este código sustituya a producción:**
    *   añadir `~/.config/jarvis/project-map.pending.toml` al final de
        `config.toml`;
    *   añadir
        `COMPOSE_FILE=docker-compose.yml:docker-compose.tailscale.yml` al
        `.env` (con el compose de `main` rompería `docker compose`).
        `JARVIS_AUDIO_ARCHIVE` ya está en el `.env`, con el mismo valor que
        el de `main` por defecto;
    *   `JARVIS_PREFERRED_MIC` y `JARVIS_PREFERRED_MONITOR` ya están en
        `~/.config/environment.d/jarvis.conf` y en el entorno de systemd.

### Fase 2 — Ordenado

#### 1. `pyproject.toml` (Modificar)

*   **Qué cambia y por qué:**
    *   **La descripción** pasa a "Local meeting recorder: speech
        recognition, per-word speakers, LLM summaries and Obsidian export".
    *   **`requires-python`** pasa a `">=3.13"`, la versión que prueba el CI.
    *   **El extra `server`** se borra (líneas 34-45). Su comentario (líneas
        24-26) pasa a una línea: "Base = the recording client (no torch, no
        models). The server image installs requirements/base.lock."
    *   **Los extras `dev` y `mac`** se quedan. `dev` ya tiene pytest y ruff,
        con las versiones de `requirements-dev.txt`.

#### 2. Archivos que sobran (Borrar)

*   `requirements.txt`, `requirements-cuda.txt`, `requirements-whisperx.txt` y
    `requirements-dev.txt`.
*   `uv.lock`: es un archivo de bloqueo que no usa nadie.
*   `requirements/cuda.in`, `requirements/cuda.lock` y
    `requirements/whisperx.in`: `requirements/README.md` ya los marca como
    obsoletos.
*   `requirements/client.in`: repite las tres dependencias de
    `pyproject.toml`.
*   `tools/spike_whisperx.py`: era un experimento.

#### 3. Referencias a los archivos borrados (Modificar)

*   **`requirements/README.md`:** solo describe `base.in`, `base.lock` y
    `overrides.txt`, y dice que el cliente se instala desde `pyproject.toml`.
*   **`scripts/setup.sh:146-151` y `docker/Dockerfile.test-cpu:16`:** se
    quitan las menciones a `cuda.lock`.
*   **`scripts/setup-macos.sh:108` y `docs/client-server.md`:**
    `-r requirements/client.in` pasa a `-e .`. Las dos líneas de
    `docs/client-server.md` son hoy `docs/CLIENTE-SERVIDOR.md:82` y `:105`.
*   **`CONTRIBUTING.md`:**
    *   El desarrollo se instala con `uv pip install -e ".[dev]"`.
    *   Gana la regla del idioma, copiada de la parte de diseño: "The README,
        user docs, code and comments are in English. Design records
        (`docs/adr/`, `docs/designs/`) may be in Spanish."
*   **`.github/workflows/tests.yml`:**
    *   Las dependencias de desarrollo se instalan con
        `uv pip install --python .venv/bin/python -e ".[dev]"`.
    *   El paso de lint corre `ruff check .`.
    *   El comentario del principio deja de dar un número de pruebas. Hoy dice
        223, y son 483.

#### 4. Avisos de ruff (Modificar)

*   **Orden de imports (I001):** `ruff check --fix` en
    `jarvis/pipelines/correct.py:11` y `tools/run_whisperx.py:356`.
*   **`zip()` sin `strict` (B905):** se pone `strict=True` en los cinco
    sitios, porque en todos las dos listas tienen el mismo largo por
    construcción:
    *   `jarvis/pipelines/correct.py:117`: los inicios y sus resultados.
    *   `tools/asr_qwen3.py:89`: cada corte y su texto.
    *   `tools/eval_bench.py:468`: `correct_words` devuelve una palabra por
        cada una que recibe.
    *   `tools/silver_reference.py:125` y `:147`.
*   **Variables de bucle en una lambda (B023):** en
    `tools/silver_reference.py:135`, la lambda pasa a recibir `audio` y
    `model` como argumentos por defecto. Se ejecuta en la misma vuelta del
    bucle, así que no cambia nada.

#### 5. `tools/README.md` (Crear)

*   **Qué cambia y por qué:** una línea por script, que dice qué hace. Los
    scripts van en tres grupos:
    *   **Los que usa Jarvis:** `run_whisperx.py`, `asr_qwen3.py`,
        `asr_parakeet.py`, `doctor.py` y `jarvis_audio_helper.swift`.
    *   **Los que usa el skill `organize-vault`:** `workstreams.py` y
        `rebuild_topic_synthesis.py`.
    *   **El bench y las evaluaciones:** `eval_bench.py`, `eval_ami.py`,
        `eval_transcription.py`, `eval_voiceid_enrollment.py`,
        `eval_voiceid_loo.py`, `eval_voiceid_selection.py`, `names_check.py`,
        `silver_reference.py`, `compare_llm.py` y `compare_models.py`.
        También `asr_qwen3_onnx.py`, si 3c lo deja.
*   **Por qué no se mueven a una subcarpeta.** Moverlos obligaría a cambiar la
    ruta de la raíz en ocho scripts, una prueba y varios docs. Este README ya
    los separa.

#### 6. `JARVIS_ROADMAP.md` → `docs/ROADMAP.md` (Mover)

*   **Qué cambia y por qué:** saca el archivo de la raíz. Se cambian sus
    referencias en `README.md`, `jarvis/macos_audio.py` y `jarvis/storage.py`.

#### 7. `README.md` (Modificar: reescribir en inglés)

*   **Qué cambia y por qué:** baja de 2.670 a menos de 300 líneas (G4). Tiene
    estas secciones:
    *   **What it does.** Sale de "Features" y de "TL;DR".
    *   **Requirements:**
        *   Linux, y Docker con Compose 2.24 o más nuevo.
        *   Con GPU: el driver de NVIDIA, el NVIDIA Container Toolkit y la VRAM
            que midió la Fase 0.
        *   Sin GPU: el modo CPU, lento, con las cifras de 3d.
        *   Un token de Hugging Face, con los términos de pyannote aceptados.
        *   El disco: 13,5 GB de imagen, más los modelos que mide la Fase 6.
    *   **Install (server):**
        1.  Clonar el repo.
        2.  `cp .env.example .env`, y en el `.env`: `JARVIS_HOME`, `JARVIS_UID`
            y `JARVIS_GID` (`id -u`, `id -g`), y `JARVIS_TOKEN`. El token sale
            de `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`,
            que es lo que hace `jarvis-server --init`.
        3.  `HF_TOKEN=…` en el archivo de secretos.
        4.  `mkdir -p` de las carpetas que monta compose: `Jarvis_Logs`,
            `Jarvis_Queue`, `Jarvis_Audio`, `obsidian_vault`,
            `.config/jarvis` y las tres cachés. Si no existen, Docker las crea
            como root.
        5.  `docker compose build && docker compose up -d`.
        6.  Con Tailscale, `COMPOSE_FILE` en el `.env`. Sin Tailscale, el
            servidor solo escucha en 127.0.0.1, y `JARVIS_BIND=0.0.0.0` no se
            soporta.
    *   **Install (client).** Enlaza a `docs/client-server.md`.
    *   **First recording.** Se abre el panel (`http://127.0.0.1:<puerto>`), se
        sube `examples/sample/ami-IB4003-2min.flac` con el botón «Importar»
        del bloque «Importar una grabación», y se abre la sesión cuando
        termina. El panel está en español: el README nombra los botones tal
        como aparecen.
    *   **Models, licenses and download size.** Las licencias del paso 5 de
        "Fuera del repo" de la Fase 1, y lo que se descarga. Incluye Whisper
        turbo, que se descarga en la primera corrida como reserva.
    *   **Quality.** Las cifras de G1, con la nota "measured on English
        meetings (AMI)" (D4), y la atribución del audio de ejemplo. También
        dice que solo está medido el camino del servidor, y que la
        transcripción en vivo (`--mode batch`), MLX en el Mac y
        `--diarize pyannote` se ofrecen sin medir (D6).
    *   **Where to go next.** Los enlaces a `docs/`.
*   **Lo que se elimina.** Lo que describe comportamiento que ya no existe se
    borra, no se traduce. Antes de borrar una sección se comprueba en el
    código que la opción que describe ya no está.

#### 8. Docs nuevos en `docs/` (Crear, en inglés)

| Archivo | Secciones del README actual que recibe |
|---|---|
| `docs/install.md` | Quick Start, Compatibility, System requirements, Non-Linux platforms, Validate reproducibility before sharing |
| `docs/usage.md` | Quick usage, Bookmarks during the session, Outputs, Command summary |
| `docs/configuration.md` | Configuration, AI layer, Post-session summarization |
| `docs/diarization.md` | Speaker diarization, Advanced diarization with WhisperX y Quality metrics (hoy unas 900 líneas; se recorta a lo que sigue siendo verdad) |
| `docs/obsidian.md` | Obsidian export, Stats, Meetings, la sección de notas privadas sobre una persona (con un nombre inventado), Workstreams and cross-session questions |
| `docs/troubleshooting.md` | Diagnostics |
| `docs/ARCHITECTURE.md` | Structure, más lo nuevo: el flujo de una reunión, qué módulo hace cada paso, en qué se va el tiempo (la tabla de The Problem) y qué hace cada uno de los ocho archivos de más de 800 líneas que no se parten: `label_speakers.py`, `voiceid.py`, `pipelines/summarize.py`, `storage.py`, `configfile.py`, `config.py`, `capture.py` y `remote/server.py` |

*   **Las otras secciones del README:**
    *   "Analysis tooling" pasa a `tools/README.md`.
    *   "Roadmap" pasa a `docs/ROADMAP.md`.
    *   "Client-server mode" pasa a `docs/client-server.md`.
    *   "Contents" se borra.
    *   Cómo se corren las pruebas pasa a `CONTRIBUTING.md`.

#### 9. Docs que se mueven y se traducen (Mover y modificar)

*   Los tres docs que se mueven:
    *   `docs/CLIENTE-SERVIDOR.md` → `docs/client-server.md`.
    *   `docs/HANDOFF-MAC.md` → `examples/mac-client.md`.
    *   `docs/PC-ARRANQUE-DESATENDIDO.md` → `examples/unattended-boot.md`.
*   **Qué cambia y por qué:** D1 y D3.
    *   Se traducen al inglés, y se borra el original en español.
    *   Se cambian las referencias de `README.md` y de los propios docs.
    *   Los enlaces desde `docs/adr/` a las rutas viejas se quedan como están,
        porque son historia. Se acepta que esos enlaces queden rotos.

#### 10. `docs/adr/`, `docs/designs/` y sus carpetas `review/` (Modificar)

*   **Qué cambia y por qué:** cada `.md` gana una primera línea en inglés:
    "Historical design record (designs, plans and their reviews), written in
    Spanish. Paths and commands may be out of date." Avisa a quien no lee
    español (D3). El resto del documento no cambia.

#### 11. `requirements/base.in` (Modificar)

*   **Qué cambia y por qué:** sus comentarios pasan a inglés (D3). Las
    versiones no cambian, así que `base.lock` tampoco.

#### Notas de la implementación de la Fase 2 (2026-12-22)

*   **El README** tiene 177 líneas. Las cifras de calidad son las de la
    prueba final en AMI test (13 reuniones, 6,9 horas), no las de la
    validación de G1: son las que no se usaron para afinar. Dice además que
    los clientes de otras máquinas necesitan Tailscale, porque sin él el
    servidor solo escucha en `127.0.0.1` (`bind` por defecto).
*   **Lo que se corrigió al mover los docs**, porque el código ya no lo
    hace así: la búsqueda LEANN borrada, `cuda.lock`, `--migrate` (es
    `--migrate-sessions`) y la lista de modelos cuyos términos hay que
    aceptar. Esa lista pedía `speaker-diarization-3.1` y no pedía
    `pyannote/embedding`, que carga el voice ID.
*   **Las pruebas tardaban 264 s, y ahora 25 s.** Cada prueba del servidor
    esperaba 20 s a Tailscale, aunque el servidor de prueba no escucha en
    Tailscale. Ahora solo espera si `bind` incluye `tailscale`
    (`84af5c3`). La Fase 2 y las siguientes corren la suite entera tras
    cada cambio.
*   **Pregunta para el autor:** su nombre de pila sale como ejemplo de
    `speakers.me` en unos 50 sitios (pruebas, docs y la ayuda de
    `--names`), y su nombre completo en la cabecera de este diseño. Los
    commits también llevan su nombre. ¿Se queda, o el mapa de la Fase 6 lo
    cambia por uno inventado?

### Fase 3 — Optimizado

**Cómo se mide cada punto.** Cada punto es un commit aparte. Si cambia la
salida, tiene tres filas del bench, corridas con la cola de producción en
pausa:

```text
$PY tools/eval_bench.py run --split validation --shard 0 --asr qwen3 --label "<qué cambia>, run <n>/3" -- <opciones del runner>
```

Decide la mediana de las tres filas, como dice G2.

#### 1. `jarvis/runtime_env.py` (Modificar) para 3a

*   **Qué cambia y por qué:** una función nueva, `hf_hub_cache_dir() -> Path`,
    que busca la carpeta en este orden:
    1.  `HF_HUB_CACHE`, si está definida;
    2.  si no, `$HF_HOME/hub`, si `HF_HOME` está definida;
    3.  si no, `~/.cache/huggingface/hub`.

    Es el mismo orden que usa `huggingface_hub`, pero sin importarlo, porque
    importarlo antes de tiempo deja sin efecto `HF_HUB_OFFLINE=1`
    (`jarvis/voiceid.py:556-560`).

#### 2. `tools/run_whisperx.py` (Modificar) para 3a

*   **La caché.**
    *   La raíz del repo entra en `sys.path` al principio de `main()`, antes de
        la política sin red. Hoy entra hacia la línea 453.
    *   `_hf_cache_dir_for` y `_has_pyannote_cache` usan `hf_hub_cache_dir()`.
    *   El mensaje de error que hoy dice `~/.cache/huggingface/` pasa a dar la
        ruta real.
*   **La reserva.** `_required_pyannote_repos` pasa a
    `_required_repos(args)`.
    *   **Qué devuelve.** Los dos repos de pyannote de hoy, más el repo del
        modelo de Whisper. El repo sale de un mapa pequeño:
        `WHISPER_REPOS = {"large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo", "turbo": <el mismo>}`.
        Un modelo que no está en el mapa no se cuenta, y el runner lo dice una
        vez en el log.
    *   **La descarga.** Cuando la corrida sale a la red con token y ese repo
        no está en la caché, `_prefetch_whisper(repo)` lo descarga en ese
        momento con `huggingface_hub.snapshot_download`. Ahí sí se puede
        importar, porque en esa rama no se fija `HF_HUB_OFFLINE`.
    *   **El resultado.** La primera corrida con red deja turbo en la caché, y
        las siguientes trabajan sin red.
*   **El español no necesita nada.** Su wav2vec2 viene de torchaudio, no de
    Hugging Face (`DEFAULT_ALIGN_MODELS_TORCH` en `whisperx/alignment.py`),
    así que `HF_HUB_OFFLINE` no lo bloquea.

#### 3. `jarvis/voiceid.py` (Modificar) para 3a

*   **Qué cambia y por qué:** `_hf_cache_dir_for` (línea 430) usa
    `hf_hub_cache_dir()`.

#### 4. `tests/test_transcription_instrumentation.py` (Modificar) para 3a

*   **Casos:**
    *   `hf_hub_cache_dir()` usa `HF_HUB_CACHE`, después `HF_HOME` y después
        la ruta por defecto. Las variables se cambian con `monkeypatch`.
    *   `_required_repos` incluye el repo de turbo con
        `--model large-v3-turbo`.
    *   `WHISPER_REPOS` coincide con `faster_whisper.utils._MODELS`. Se salta
        si `faster_whisper` no está instalado.
    *   `_prefetch_whisper` descarga solo si el repo falta, con
        `snapshot_download` cambiado por una función de prueba.

#### 5. `tools/run_whisperx.py` (Modificar) para 3b

*   **`--embedding-batch-size N`.** Por defecto no cambia nada: usa el lote
    del pipeline, que hoy es 32.
    *   Con un valor, se fija `diarize_model.model.embedding_batch_size = N`
        después de construir el pipeline de diarización.
    *   Es el primer experimento: 64 y 128, tres corridas cada uno.
*   **`--diarize-precision {fp32,fp16}`.** Por defecto es `fp32`.
    *   La llamada al pipeline de pyannote corre dentro de
        `_diarize_context(device, precision)`.
    *   Esa función devuelve `torch.autocast("cuda", dtype=torch.float16)` con
        CUDA y fp16, y `contextlib.nullcontext()` en los demás casos.
    *   Envuelve toda la llamada, y los embeddings son el 95 % de ella.
*   **Al decidir, las dos opciones se borran.**
    *   Si un valor cumple G1 y G2, queda fijo en el código.
    *   Si no, el código queda como hoy.
    *   Las filas del bench quedan como prueba.
*   **Lo que no cambia.** `jarvis/diarize_whisperx.py` y `tools/eval_bench.py`.
    El bench ya pasa al runner lo que va después de `--` y lo guarda en
    `runner_args`.

#### 6. `tests/test_transcription_instrumentation.py` (Modificar) para 3b

*   **Casos:**
    *   `_diarize_context` solo devuelve autocast con CUDA y fp16. Se salta si
        `torch` no está instalado.
    *   El lote se aplica sobre un pipeline de prueba.

#### 7. `tools/asr_qwen3_onnx.py` (Crear) para 3c

*   **Tipo:** script de bench. No entra en `EXTERNAL_ASR` ni en las opciones
    del runner, así que no toca el código de producción.
*   **Qué hace:** sigue el patrón de `tools/asr_parakeet.py`:
    *   **El modelo.** El repo es
        `OpenVoiceOS-Model-Exports/qwen3-asr-1.7b-onnx`, en fp32. Sus
        archivos son `config.json`, `vocab.json`, `encoder.onnx`,
        `embed_tokens.onnx`, `decoder.onnx` y `decoder.onnx_data`. Se
        descargan a una carpeta propia,
        `~/.cache/jarvis/models/qwen3-asr-1.7b-onnx`.
    *   **El int8 no se usa.** La página del modelo avisa que el int8 falla
        con frases largas.
    *   **El reconocimiento.** Carga el modelo con
        `onnx_asr.load_model("speech-llm", path=MODEL_DIR, providers=…)`, y
        corta el audio con Silero en trozos de hasta 20 s.
    *   **La salida.** Escribe `[{start, end, text}]`, el formato de
        `--asr-segments`. En stderr escribe
        `qwen3-onnx: <N> segments in <s> s (<proveedor>)`.
    *   **El uso.** `asr_qwen3_onnx.py IN.wav OUT.json [--device cuda|cpu]`.
*   **El entorno:**

    ```text
    uv venv --python 3.13 ~/.local/share/jarvis/qwen3-onnx-venv
    uv pip install --python ~/.local/share/jarvis/qwen3-onnx-venv/bin/python \
        "onnx-asr[gpu,hub] @ git+https://github.com/TigreGotico/onnx-asr@<commit>" "onnxruntime-gpu==1.23.2"
    ```

    *   **`<commit>`.** Es el último commit del PR #3 de esa rama el día que
        se implementa, y queda escrito en el docstring del script. onnx-asr
        0.13.0, la última versión publicada, no tiene el tipo `speech-llm`.
    *   **La versión de onnxruntime.** 1.23.2 usa CUDA 12, la que trae torch.
        Con 1.32, la inferencia pasaba a la CPU sin avisar
        (`docs/adr/PLAN-mejoras-anarlog.md:158`).
    *   **Las librerías de CUDA.** Al correr el script, `LD_LIBRARY_PATH`
        lleva las de `~/python/assistant/.venv/lib/python3.13/site-packages/nvidia/*/lib`,
        como hace el runner con Parakeet.
*   **La medición.** Para cada carpeta de reunión `M`:
    1.  Se corre el script y se suman sus segundos:
        `…/qwen3-onnx-venv/bin/python tools/asr_qwen3_onnx.py M/others.wav M/segs.qwen3-onnx.json`.
    2.  `$PY tools/run_whisperx.py --audio M/others.wav --output-json M/hyp.qwen3-onnx.json --asr-segments M/segs.qwen3-onnx.json --device cuda --compute-type float16 --lang en`.

    Al final, una vez:
    `$PY tools/eval_bench.py score --split validation --shard 0 --hyp-name qwen3-onnx --label "Qwen3-ASR ONNX fp32 (onnx-asr PR #3), ASR <s> s"`.
    Una fila de `score` deja `runner_s` en 0, por eso el tiempo del ASR va en
    la etiqueta. El modelo no acepta contexto, así que
    el chequeo de nombres no se corre, y la etiqueta lo dice.
*   **Qué se hace con el resultado:**
    *   Si la rama no instala o no corre, no hay fila, y la pregunta abierta
        lo dice.
    *   Si no cumple G1, el script se borra antes de mezclar, y la fila queda.
    *   Si cumple, el script se queda para el diseño sin PyTorch.

#### 8. `docker-compose.cpu.yml` (Crear) para 3d

*   **Qué cambia y por qué:** el servicio `jarvis-server` recibe dos cosas:
    *   `environment: NVIDIA_VISIBLE_DEVICES: ""`. Con esa variable vacía, el
        runtime de NVIDIA no da ninguna GPU al contenedor, aunque sea el
        runtime por defecto de Docker. Así `device = "auto"` elige la CPU.
    *   `deploy: !reset null`, que quita la reserva de GPU.
*   **Cómo se usa:**
    `COMPOSE_FILE=docker-compose.yml:docker-compose.cpu.yml`, o lo mismo con
    `-f`. Usa la misma imagen. `!reset` necesita Compose 2.24 o más nuevo.

#### 9. `config.example.toml` y `jarvis/configfile.py` (Modificar) para 3d

*   **Qué cambia y por qué:** en `[diarize.whisperx]`, después de la línea
    `# asr = "qwen3"` (línea 375), una línea de comentario en prosa:
    `# CPU mode (docker-compose.cpu.yml): use "whisper"; Qwen3 on CPU is not measured. device = "auto" already picks the CPU.`
    *   La línea no empieza por `clave =`, así que
        `tests/test_config_example_defaults.py` no la lee como un valor por
        defecto.
    *   La misma línea va en la plantilla de `--init-config` de
        `jarvis/configfile.py`, si esa plantilla tiene `asr`.

#### 10. La medición del modo CPU (3d)

*   **Qué se corre:**
    `$PY tools/eval_bench.py run --split validation --shard 0 --device cpu --label "CPU: Whisper turbo int8, <modelo de CPU>, <hilos>"`.
    *   Se corre una vez. G2 no se aplica al modo CPU.
    *   Después, el `hyp.json` de cada reunión se copia como `hyp.cpu.json`.
        La Fase 6 lo usa.
*   **La referencia es `fad176d-dirty`,** Whisper turbo en GPU (WER 23,18 %).
    Si la fila de CPU sale más de 0,2 puntos peor, el README lo dice. No
    bloquea, porque en CPU el bench usa int8 y la referencia usa fp16.
*   **Qué dan el README y `docs/install.md`:** los tiempos, con el modelo de
    CPU y el número de hilos de la máquina donde se midió (`lscpu`).

#### 11. La medición de los picos (3e)

*   **Qué se mide.** Se hace después de 3b, con lo que 3b haya dejado.
    *   **Qwen3 solo.** Se guarda `nvidia-smi` mientras corre
        `$PY tools/asr_qwen3.py M/others.wav /tmp/q.json --device cuda --lang en`
        sobre la reunión más larga de AMI.
    *   **La diarización sola.** Se guarda lo mismo mientras el runner corre
        con `--asr-segments /tmp/q.json`.
*   **El umbral `X`** es la suma de los dos picos, más 0,5 GB de margen.

#### 12. `tools/run_whisperx.py` (Modificar) para 3e

*   **`run_external_asr` se parte en dos:**
    *   `start_external_asr(args, out_json) -> Popen | None` hace las mismas
        comprobaciones y arma la misma orden que hoy, pero arranca el
        subproceso con `Popen`.
    *   `finish_external_asr(proc, args, out_json) -> Path | None` espera,
        escribe en el log las mismas líneas que hoy, y devuelve `None` si el
        ASR falló.
    *   `run_external_asr` queda como `start` más `finish`, así que el camino
        en serie no cambia.
*   **`--parallel-min-free-gb X`.** Por defecto es 0, que quiere decir "nunca
    en paralelo", mientras 3e se mide. Corre en paralelo solo si se cumplen
    cuatro cosas:
    *   el ASR es externo;
    *   el dispositivo es CUDA;
    *   `X` es mayor que 0;
    *   la memoria libre de `torch.cuda.mem_get_info()` al empezar alcanza
        `X`.
*   **El orden en paralelo:**
    1.  arrancar el ASR;
    2.  cargar y correr la diarización;
    3.  esperar al ASR;
    4.  alinear;
    5.  asignar los hablantes.
*   **Si el ASR falla en paralelo,** se libera el modelo de diarización
    (`del` y `torch.cuda.empty_cache()`) y el ASR se repite en serie con
    `run_external_asr`. Solo si eso también falla se pasa a Whisper.
*   **El bench.** `timings` gana `"parallel": true|false`, y la etiqueta de la
    fila dice "parallel".
*   **Si cumple G1 y G2,** con la mediana de tres corridas, `X` pasa a ser el
    valor por defecto. En CPU nunca corre en paralelo.
*   **Para poder probarlo,** el orden vive en una función,
    `_asr_and_diarize(parallel, start_asr, finish_asr, run_asr_serial, diarize)`,
    que recibe cada paso como una función.

#### 13. `tests/test_transcription_instrumentation.py` (Modificar) para 3e

*   **Casos de `_asr_and_diarize`, con funciones de prueba:**
    *   En paralelo, el ASR arranca antes de la diarización y se espera
        después.
    *   Si el ASR falla en paralelo, se repite en serie.
    *   En serie, el orden es el de hoy.
*   **Casos de `start_external_asr` y `finish_external_asr`:** con un script
    falso, como las pruebas de `run_external_asr` que ya existen (líneas
    602-640).

#### 14. `docs/bench/results.tsv`, `README.md`, `docs/install.md` y `jarvis/remote/settings.py` (Modificar)

*   **Las filas.** Las de 3b, 3c, 3d y 3e.
*   **La VRAM que pide el README.** Es el pico medido: el de la Fase 0, o el
    de 3e si se queda el modo en paralelo.
*   **`gpu_min_free_gb`** (`jarvis/remote/settings.py:34`) pasa a ese pico,
    con su comentario. Hoy vale 6,0, y el pico de Qwen3 es de unos 7,6 GB.

#### Notas de la implementación de la Fase 3 (2026-12-22)

*   **3a encontró un fallo.** El runner contaba `pyannote/segmentation-3.0`
    entre los modelos necesarios, pero community-1 trae su propia
    segmentación y ese repo nunca se descarga. Cada corrida lo daba por
    faltante y salía a Hugging Face: la política de 30 días sin red no se
    cumplía nunca. Ahora solo se pide con los pipelines 3.x (`83caca4`).
    *   `WHISPER_REPOS` lleva también `medium`, porque el autoajuste puede
        elegirlo.
    *   La descarga usa `faster_whisper.utils.download_model`, que baja los
        mismos archivos que carga faster-whisper, en vez de
        `snapshot_download` del repo entero.
*   **3b no se queda.** Tres corridas de control en el mismo código
    (mediana 263 s) contra:

    | Prueba | Mediana | Calidad |
    |---|---|---|
    | Lote de embeddings 64 | 260 s (−1,1 %) | igual |
    | Lote 128 | 268 s (+1,9 %) | igual |
    | fp16 en toda la diarización | 220 s (−16 %) | DER 52,2 %, WDER 55,3 % |

    Además se probó fp16 solo en el modelo de embeddings, con la salida en
    float32: en el audio de ejemplo encuentra 1 hablante en vez de 4. Las
    dos opciones se borraron (`79d0e4a`).
*   **3c no cumple G1.** El autor aprobó la instalación el 2026-12-23. La
    rama de onnx-asr (`b822e4b`) instala y corre. Qwen3 en ONNX fp32, sin
    contexto como la línea base en AMI:

    | | WER | cWER | DER | WDER | Tiempo del ASR |
    |---|---|---|---|---|---|
    | Qwen3 en PyTorch (línea base) | 18,25 % | 19,23 % | 13,50 % | 10,10 % | 113 s |
    | Qwen3 en ONNX fp32 | 19,54 % | 21,50 % | 13,50 % | 10,09 % | 740 s |

    *   **No cabe en la GPU.** Los pesos fp32 ocupan 9,4 GB, y con el
        escritorio quedan 9,25 GB libres. Solo el decoder (6,9 GB) va a la
        GPU; el encoder y la tabla de embeddings van a la CPU. El pico es de
        10 GB, y el decoder necesita `kSameAsRequested` y los pesos fuera del
        pool de memoria para cargar.
    *   **Es 6,5 veces más lento,** en parte por esa división y porque el
        bucle de decodificación pasa la caché por la CPU en cada token.
    *   **La pregunta "Sin PyTorch" queda cerrada por ahora:** Qwen3 en ONNX
        pierde 1,3 puntos de WER, y no hay otro diseño. El script
        (`tools/asr_qwen3_onnx.py`) se borró después de la fila, como dice el
        plan; está en el historial de la rama. El entorno
        (`~/.local/share/jarvis/qwen3-onnx-venv`, 0,6 GB) y el modelo
        (`~/.cache/jarvis/models/qwen3-asr-1.7b-onnx`, 9,4 GB) quedan hasta
        que el autor decida borrarlos.
*   **3d.** `docker-compose.cpu.yml` funciona: con `NVIDIA_VISIBLE_DEVICES`
    vacío, torch no ve la GPU dentro de la imagen.
    *   **La medida, en el i7-13700K del autor (24 hilos), fuera de Docker:**
        las 4 reuniones (108 min) tardaron 4.281 s, 1,5 veces el tiempo
        real: una hora de reunión, unos 40 minutos. Dos tercios son la
        diarización. WER 22,72 %, DER 13,50 %, WDER 10,13 %, frente a
        23,18 %, 13,50 % y 10,42 % de turbo en la GPU (`fad176d-dirty`):
        el int8 en CPU no sale peor. Los `hyp.cpu.json` quedan para la
        Fase 6, que prueba el modo CPU dentro de Docker.
*   **3e se queda: −6,1 %.** Mediana 247 s frente a 263 s, por encima de la
    dispersión (13 s), con la misma calidad. En la reunión propia de 39
    minutos, 97 s pasa a 91 s, con la misma diarización.
    *   **El umbral.** El plan sumaba los dos picos: Qwen3 solo (6,1 GiB) y
        la alineación con la diarización (3,4 GiB). En paralelo solo la
        diarización (2,35 GiB) coincide con Qwen3, y el runner mide la VRAM
        libre con su propio contexto de CUDA ya creado (unos 0,5 GiB). El
        umbral queda en 6,1 + 2,35 − 0,5 + 0,5 = 8,5 GiB. Con la suma del
        plan (10 GiB) nunca correría en paralelo en un PC de 12 GB con
        escritorio.
    *   **`gpu_min_free_gb` sigue en 6, y no pasa al pico.** Qwen3 parte su
        lote a la mitad cuando le falta memoria, así que un umbral más alto
        haría esperar trabajos que corren bien. Su comentario da los picos
        medidos: 7,4 GiB en serie y 8,2 GiB en paralelo.
    *   **El camino en serie no cambia:** `run_external_asr` sigue con
        `subprocess.run`. El ASR en segundo plano escribe stderr a un
        archivo, porque un pipe que nadie lee mientras se diariza se llena y
        lo bloquea. Si la diarización falla, el ASR se mata.
*   **Las pruebas del servidor** tardaban 20 s cada una (ver la Fase 2).

### Fase 4 — Partir los archivos grandes

#### 1. `jarvis/cli_args.py` (Crear)

*   **Qué cambia y por qué:** `parse_args()` pasa aquí, partida en once
    funciones. Cada función lleva un bloque de las opciones de hoy, y se
    llaman en el mismo orden, así que la ayuda no cambia. Las líneas son las
    de hoy en `cli.py`:

    | Función | Opciones | Líneas |
    |---|---|---|
    | `_add_recording_args` | `--lang` … `--session-id-file` | 110-151 |
    | `_add_device_args` | `--mic-source` … `--no-system` | 152-193 |
    | `_add_compute_args` | `--device` … `--whisper-backend` | 194-222 |
    | `_add_diarization_args` | `--names` … `--diarize-device` | 223-273 |
    | `_add_session_repair_args` | `--re-finalize` … `--recover-discard-all` | 274-317 |
    | `_add_export_args` | `--export-obsidian` … `--export-architecture-all` | 318-382 |
    | `_add_reprocess_args` | `--reprocess-whisperx` … `--restore-audio` | 383-442 |
    | `_add_list_sessions_args` | `--list-sessions` … `--with` | 443-502 |
    | `_add_people_args` | `--list-people` … `--dry-run` | 503-570 |
    | `_add_llm_args` | `--llm-smoke` … `--rebuild` | 571-683 |
    | `_add_config_args` | `--config` … `--no-confirm` | 684-707 |

*   **`parse_args(argv=None)`** arma el parser y devuelve
    `p.parse_args(argv)`. Con `argv=None` lee `sys.argv`, como hoy, así que
    `tests/test_cli_parser.py` la sigue llamando igual.
*   **`jarvis/cli.py` importa `parse_args`,** así que
    `from jarvis.cli import parse_args, resolve_config` sigue funcionando.

#### 2. `jarvis/cli_modes.py` (Crear)

*   **Qué cambia y por qué:** los modos que no graban salen de `main()` tal
    cual, en el mismo orden:
    *   **`run_early_mode(args)`** son las líneas 1472-1543 de `cli.py`: la
        comprobación de `--no-mic` con `--no-system`, `--list-sources`,
        `--setup-macos-audio`, `--list-llm-presets`, `--list-skills` e
        `--init-config`. Corren antes de leer la configuración.
    *   **`run_config_mode(args, cfg)`** son las líneas 1547-1649: unas 22
        ramas `if args.X:`, de `--migrate-sessions` a
        `--reprocess-whisperx`. Cada una llama a su `handle_*` de
        `jarvis/commands/`.
*   **Lo que no cambia.** Cada rama conserva su `sys.exit`, y las ramas no se
    excluyen entre sí, igual que hoy.

#### 3. `jarvis/record_session.py` (Crear)

*   **`RecordingRun`.** Es un dataclass con las 16 variables locales de
    `main()` que usa el cierre: `args`, `cfg`, `session_id`, `session_dir`,
    `capture`, `writer`, `transcriber`, `printer`, `display`, `state`,
    `state_stats`, `dead_stream`, `bookmarks_listener`, `output_switcher`,
    `device_preview` y `ctype_preview`.
*   **`prepare_recording(args, cfg, resolved, file_warnings) -> RecordingRun`.**
    Son las líneas 1651-1950.
    *   Sus cinco funciones internas se quedan dentro, sobre las variables de
        `prepare_recording`: `_status_line`, `_on_dead_stream`, `handler` (la
        de SIGINT, SIGTERM y SIGHUP), `_on_bookmark` y
        `_audio_health_threads`.
    *   `state` y `state_stats` son diccionarios, así que el cierre ve lo que
        cambian.
*   **`run_recording(run)`.** Son las líneas 1951-1953: la espera.
*   **`finish_recording(run)`.** Son las líneas 1955-2306: el cierre.
    Transcribe, finaliza, escribe las métricas, avisa, entrega al servidor,
    resume, archiva el audio y llama a `mark_recording_stop`.
*   **Las funciones auxiliares** de `cli.py` se reparten según quién las
    llama. La lista sale de las llamadas de hoy:
    *   **A `record_session.py`** van las que usa la grabación:
        `_apply_llm_preset`, `_ask_language`, `_ask_proper_nouns`,
        `_skip_live_whisper`, `_apply_whisperx_autotune`, `_apply_args`,
        `_split_names`, `_print_sources`, `_print_device_banner`,
        `_pick_from`, `_interactive_pick_devices` y sus versiones
        `_linux` y `_macos`, `_pick_av_device`, `_probe_and_confirm`,
        `_make_output_switcher`, `_apply_record_only`, `_make_master_chunk`,
        `_notify` y `_maybe_notify`.
    *   **A `cli_modes.py`** van `_run_recovery` y `_run_macos_audio_setup`.
        `cli_modes.py` importa de `record_session.py` las dos que comparten:
        `_apply_args` y `_interactive_pick_devices_macos`.
    *   **En `cli.py` se quedan** `resolve_config`, `parse_args` (importada de
        `cli_args.py`) y `main`.

    Ningún módulo nuevo importa `cli.py`, así que no hay imports circulares.
    Fuera de `cli.py`, nadie usa estas funciones.

#### 4. `jarvis/cli.py` (Modificar)

*   **Qué cambia y por qué:** `main()` queda en unas 30 líneas:
    1.  guarda el estado del terminal (líneas 1462-1468 de hoy);
    2.  `args = parse_args()`;
    3.  `run_early_mode(args)`;
    4.  `cfg, resolved, file_warnings = resolve_config(args)`;
    5.  `run_config_mode(args, cfg)`;
    6.  `run = prepare_recording(…)`;
    7.  `try: run_recording(run)` y `finally: finish_recording(run)`.

    Con el `finally`, un segundo Ctrl+C, que llama a `sys.exit(1)` dentro de
    la espera, sigue cerrando y entregando la sesión.
*   **El punto de entrada `jarvis.cli:main` no cambia.** Lo usan
    `pyproject.toml`, `jarvis/__main__.py:28` y `tools/doctor.py:183`.
*   **Comprobación:** antes y después de partir, la salida de
    `$PY -m jarvis --help`, y la de `vars(parse_args([]))` ordenada, son
    idénticas.

#### 5. `jarvis/obsidian/inputs.py` (Crear)

*   **Qué cambia y por qué:** aquí va lo que usan varios módulos:
    `SessionInputs`, `_load_session_inputs`, `_meeting_filename` y
    `_architecture_filename`.
    *   Importa de `.index` las funciones que leen la sesión.
    *   `index.py` no importa `inputs.py`.
    *   Así no hay imports circulares.

#### 6. `jarvis/obsidian/` (Crear, un módulo por tipo de nota)

| Módulo | Recibe de `export_obsidian.py` |
|---|---|
| `meeting.py` | `_find_existing_meeting`, `_free_meeting_path`, `_render_frontmatter`, `_render_topics_inline`, `_render_decisions`, `_TOPIC_STATE_LABELS`, `_render_topic_state`, `_render_bookmarks`, `_render_action_items`, `_render_participants_section`, `_render_summary_callout`, `_render_context_line`, `_render_meeting_note` |
| `architecture.py` | `_render_architecture_section`, `_dict_items`, `_append_architecture_metadata`, `_render_architecture_note`, `_render_architecture_frontmatter` |
| `person.py` | `_PEOPLE_FREEFORM_HINT`, `_render_person_initial`, `_render_meetings_block_body`, `_upsert_person_note`, `_person_link` |
| `daily.py` | `_render_daily_stats_block_body`, `_render_daily_initial`, `_render_daily_meetings_block_body`, `_upsert_daily_note` |
| `topic.py` | `_canonicalize_topics_list`, `_topic_filename_stem`, `_render_topic_initial`, `_render_topic_meetings_block_body`, `_load_topic_syntheses`, `_load_topic_assignments`, `_upsert_topic_note`, `_set_topic_frontmatter_project`, `_read_topic_frontmatter_project` |
| `project.py` | `_project_membership`, `_upsert_workstream_note`, `_upsert_project_note` |
| `ledger.py` | `_update_decisions_ledger` |
| `index.py` (ya existe) | `_update_index` |

*   **Los imports entre ellos.** Se sacaron de las llamadas de hoy:
    *   `architecture` importa `inputs`;
    *   `meeting` importa `architecture`, `inputs` y `topic`;
    *   `topic` importa `person`;
    *   `daily` importa `person` y `topic`;
    *   `project` importa `topic`.

    Cada uno importa además lo que use de los módulos que ya existen (`index`,
    `managed`, `paths`, `wikilinks` y `tasks_format`). No hay ningún ciclo.
*   **Una función nueva que llegue de `main`** va con su tipo de nota. Si la
    usan dos módulos, va al que el otro ya importa.

#### 7. `jarvis/export_obsidian.py` (Modificar: queda como fachada)

*   **Qué se queda:** las líneas 1790-2402 de hoy, con su docstring y sus
    imports: `ExportResult`, `_export_session_unlocked`,
    `ArchitectureExportResult`, `_export_architecture_unlocked`,
    `_task_format`, `export_session_to_obsidian`,
    `export_architecture_to_obsidian`, `BatchExportResult` y
    `export_sessions_to_obsidian`.
*   **Qué reexporta:** cada nombre que se muda. Lo importa de su módulo nuevo
    y lo pone en `__all__`, porque si no `ruff check --fix` lo borraría por no
    usarse (`export_obsidian.py:2368-2371`). Así no cambian los 21 archivos
    que importan de aquí: 7 en `jarvis/`, 2 en `tools/` y 12 pruebas.
*   **Lo que no cambia.** La prueba que parchea
    `export_obsidian.resolve_paths`, porque solo la fachada llama a
    `resolve_paths` (líneas 1863, 2131 y 2293).
*   **El tamaño.** Pasa de 2.402 a unas 770 líneas.

#### 8. La prueba de salida idéntica (Fuera del repo)

*   **Cuándo.** Al terminar las Fases 1, 2 y 4, después de traer `main` al
    worktree.
*   **Qué se corre:**

    ```text
    cd ~/python/assistant && .venv/bin/python -m jarvis --export-obsidian-all --vault /tmp/jarvis-vault-main
    cd ~/python/assistant-tuning && $PY -m jarvis --export-obsidian-all --vault /tmp/jarvis-vault-tuning
    diff -r /tmp/jarvis-vault-main /tmp/jarvis-vault-tuning
    ```

*   **Qué exporta.** Todas las sesiones de `~/Jarvis_Logs`, no solo 20, a dos
    vaults vacíos. La exportación solo escribe en el vault.
    `export_obsidian.py` no escribe la fecha de exportación, así que no hay
    que quitar ningún campo.
*   **Criterio:** `diff -r` sale vacío. Después se borran los dos vaults.

#### 9. `docs/ARCHITECTURE.md` (Modificar)

*   **Qué cambia y por qué:** el mapa de módulos queda como el código después
    de partirlo.

#### Fuera del repo

*   `~/.agents/skills/organize-vault`: si cita una función de
    `jarvis/export_obsidian.py` que se mudó, su referencia apunta al módulo
    nuevo.

#### Notas de la implementación de la Fase 4 (2026-12-22)

*   **La salida es idéntica.** Las 31 sesiones, exportadas con `main` y con
    la rama a dos vaults vacíos (118 notas), dan un `diff -r` vacío. La rama
    usó `config.toml` más el mapa pendiente, porque la Fase 1 sacó esos
    temas del código. `--help` y `vars(parse_args())` son idénticos.
*   **Una grabación de prueba,** de 8 s y solo con el audio del sistema, con
    una configuración desechable, recorrió `prepare_recording`, la espera y
    `finish_recording` hasta "Jarvis offline". Ninguna prueba automática
    cubre ese camino.
*   **Los tamaños.** La fachada `export_obsidian.py` tiene 825 líneas, no
    770, porque `_export_session_unlocked` tiene 270. `record_session.py`
    tiene 1.383 líneas y entra en la tabla de archivos grandes de
    `docs/ARCHITECTURE.md`.
*   **Los imports entre módulos** salieron de las llamadas, y coinciden con
    los del plan. `organize-vault` no cita ninguna función que se mudó.

### Fase 5 — Validar y mezclar

#### Fuera del repo

1.  **Traer los arreglos de `main`:** `git merge main` en el worktree.
2.  **Pruebas y lint:** `$PY -m pytest -q` y
    `~/python/assistant/.venv/bin/ruff check .`.
3.  **Bench, nombres y voces:**
    *   **El bench.** Tres corridas, como en la Fase 3, con lo que se quedó.
        Se comparan con las tres filas de la línea base (G1 y G2).
    *   **Los nombres.** Para cada carpeta `D` de
        `~/.cache/jarvis-bench/own/session_*`, se corre
        `$PY tools/run_whisperx.py --audio D/others.wav --output-json D/hyp.tuning.json --asr qwen3 --hotwords "$(cat ~/.cache/jarvis-bench/own/names.txt)" --device cuda --compute-type float16 --lang en`.
        Después,
        `$PY tools/names_check.py ~/.cache/jarvis-bench/own/names.txt <las 3 carpetas>`
        tiene que dar 40 nombres o más para `tuning`. `qwen3ctx` da hoy 40.
    *   **Las voces.** `$PY tools/eval_voiceid_loo.py` da 97 de 97 etiquetas
        automáticas correctas.
4.  **El servidor de prueba.**
    *   **Las copias.** `~/jarvis-test/` se crea con:
        *   una copia de `~/.config/jarvis` (`cp -a`) en
            `~/jarvis-test/.config/jarvis`;
        *   una copia del vault (`cp -a`) en `~/jarvis-test/obsidian_vault`;
        *   las cachés `~/.cache/huggingface`, `~/.cache/torch` y
            `~/.cache/jarvis/models` copiadas con enlaces duros (`cp -al`);
        *   los archivos sueltos de `~/.cache/jarvis` copiados con `cp -a`,
            porque se reescriben en el sitio y un enlace duro cambiaría
            también los de producción;
        *   las carpetas vacías `Jarvis_Logs`, `Jarvis_Queue`, `Jarvis_Audio` y
            `Jarvis_Outbox`.
    *   **La configuración de prueba,
        `~/jarvis-test/.config/jarvis/config.toml`.**
        *   Toda ruta pasa a ser absoluta y a empezar por
            `/home/<usuario>/jarvis-test/`: `[paths] log_dir`, `sessions_dir`,
            `temp_dir`, `people_file` y `audio_archive_dir`,
            `[export.obsidian] vault_path` y `[client] outbox_dir`.
        *   `[client] server_url` pasa a `http://127.0.0.1:8767`.
        *   **Comprobación:**
            `grep -nE '(~|/home/<usuario>)/' ~/jarvis-test/.config/jarvis/config.toml | grep -v jarvis-test`
            sale vacío.
    *   **El `.env` del worktree** es una copia del de producción, con estos
        cambios:
        *   `JARVIS_IMAGE_TAG=tuning`;
        *   `JARVIS_PORT=8767`;
        *   `JARVIS_HOME=/home/<usuario>/jarvis-test`;
        *   `JARVIS_SECRETS_FILE=/home/<usuario>/.config/environment.d/jarvis.conf`,
            porque el HOME de prueba no tiene archivo de secretos;
        *   `JARVIS_AUDIO_ARCHIVE=/home/<usuario>/jarvis-test/Jarvis_Audio`;
        *   `COMPOSE_FILE=docker-compose.yml:docker-compose.tailscale.yml`.

        La carpeta es otra, así que compose lo trata como otro proyecto
        (`assistant-tuning`), con su propio contenedor y su propia cola.
    *   **Cada sesión de validación:**
        1.  Se pausa la cola de producción.
        2.  `docker compose build && docker compose up -d` en el worktree.
        3.  Al acabar, `docker compose down` y se reanuda la cola.

        El servidor de prueba nunca queda encendido durante el viaje.
5.  **Reuniones reales.** Hacen falta al menos 3, sin errores:
    *   **Reenviar reuniones ya procesadas.** La carpeta de salida del
        cliente, `~/Jarvis_Outbox`, guarda las sesiones 7 días después de
        procesarlas.
        1.  Se copian 3 a `~/jarvis-test/Jarvis_Outbox/` (`cp -a`).
        2.  En las copias se borra `client_state.json`.
        3.  Se envían con
            `XDG_CONFIG_HOME=/home/<usuario>/jarvis-test/.config $PY -m jarvis.remote.client push`.
    *   **La comparación.** Para cada una, se compara
        `~/Jarvis_Logs/sessions/<id>/<id>.json` con el mismo archivo bajo
        `~/jarvis-test/`.
        *   Los pares (`speaker_id`, `text`) de `segments` tienen que ser
            iguales. También las `matches` de `<id>.voiceid.json`.
        *   Si se quedó un punto de la Fase 3 que cambia la salida, se aceptan
            diferencias pequeñas, que se revisan a mano.
        *   Las etiquetas puestas a mano no se comparan.
        *   El resumen del LLM se revisa a mano.
        *   En `docker compose logs`, no aparece "using Whisper".
    *   **Una grabación con el cliente del worktree.**
        *   La orden es
            `JARVIS_PYTHON=$PY XDG_CONFIG_HOME=/home/<usuario>/jarvis-test/.config ~/python/assistant-tuning/scripts/jarvis-record-linux`.
        *   Lo que se graba es una llamada de prueba (un audio de AMI por los
            altavoces), o una reunión que también graba otra máquina. Si esa
            grabación falla, se pierde.
        *   Se para con Ctrl+C dos veces, para comprobar que el cierre corre
            igual.
6.  **Mezclar.**
    1.  Se para el servidor de prueba.
    2.  `B=/mnt/media/backups/jarvis-backup-<fecha>`, en el disco de copias:
        `mkdir -m 700 $B` y `cp -a ~/obsidian_vault ~/Jarvis_Logs ~/.config/jarvis $B/`.
        Las copias de seguridad nunca van al disco del sistema.
    3.  En `~/python/assistant`,
        `docker compose config > $B/compose-before.yml`.
        La salida lleva los secretos, por eso va a la copia y no a `/tmp`.
    4.  `git -C ~/python/assistant merge --no-ff feat/tuning`.
    5.  El `.env` de producción gana
        `COMPOSE_FILE=docker-compose.yml:docker-compose.tailscale.yml` y
        `JARVIS_AUDIO_ARCHIVE=/mnt/media/Jarvis_Audio`, porque la Fase 1 sacó
        esos dos valores de `docker-compose.yml`.
    6.  `docker compose config > $B/compose-after.yml`.
        Con `diff`, las dos salidas solo pueden diferir en la forma de
        `env_file`. Después se borran los dos archivos.
    7.  `docker compose build && docker compose up -d`.
    8.  Desde el portátil, `jarvis-client status` llega al servidor por
        Tailscale. La siguiente reunión real aparece en Obsidian (CUJ 1).

#### Notas de la implementación de la Fase 5 (2026-12-23)

*   **`main` no tenía commits nuevos,** así que no hubo merge.
*   **El bench final** (3 corridas, `a7005d7`, sin opciones) da la misma
    calidad que la línea base: WER 18,25 %, DER 13,50 %, WDER 10,10 %,
    cWER 19,23 %. La mediana baja de 265 s a 231 s (−12,8 %, dispersión 1 s).
*   **Los nombres:** `tuning` escribe 56 nombres del catálogo, como
    `qwen3ctx`. El 40 del plan era de antes de que creciera el catálogo.
*   **Las voces:** 107 de 111 aciertos, y 89 de 89 etiquetas automáticas
    correctas. `main` da lo mismo con los mismos datos: el 97 del plan era
    de antes de las últimas sesiones etiquetadas.
*   **El servidor de prueba** (`jarvis-server:tuning`, puerto 8767,
    `~/jarvis-test/`) procesó 3 sesiones sin errores y sin pasar a Whisper:
    *   Dos reuniones reales reenviadas. Una llegó hasta Obsidian; la otra
        espera etiquetas, como en producción. Los hablantes coinciden en el
        100 % de las palabras iguales. Las palabras difieren en un 0,33 % y
        un 0,50 %, en los dos sentidos. Las marcas de voz aplicadas y
        sugeridas son las mismas. Los dos resúmenes cubren los mismos puntos.
    *   **Una grabación con el cliente del worktree,** sin sonido en la
        sala: dos sinks nulos temporales, un audio de AMI en cada uno, y una
        fuente remapeada para el micrófono, porque el grabador no acepta un
        monitor como micrófono. Se grabaron las dos pistas.
*   **El segundo Ctrl+C,** un segundo después del primero, cayó durante la
    compresión y salió por "Forced exit", con código 1. `main` hace lo
    mismo, porque el manejador es el mismo. La sesión no se pierde: los WAV
    quedan en la carpeta de salida, y `pack()` los comprime y los envía
    (el agente o `push`; se comprobó con `push`). El `finally` solo cubre un
    Ctrl+C que llega antes de que empiece el cierre. El docstring de
    `finish_recording` decía otra cosa y se corrigió.
*   **En reuniones reales, el modo en paralelo deja a Qwen3 sin memoria.**
    Pasó en las 4 corridas del servidor y se repite en el host: con el
    catálogo de personas como contexto (626 caracteres), Qwen3 parte su lote
    a 8. En AMI no pasaba, porque allí no hay contexto.
    *   **Cambia palabras:** el 0,45 % frente a la corrida en serie, que es
        determinista (dos corridas en serie dan lo mismo).
    *   **No empeora la calidad:** en AMI, con el lote fijo en 8, WER
        18,24 %, DER 13,50 %, WDER 10,14 %, cWER 19,21 % (fila "Phase 5").
    *   **Sigue siendo más rápido:** el runner tarda un 21 % y un 14 % menos
        que producción en las dos reuniones reenviadas.
    *   Por eso el modo en paralelo se queda. El comentario del umbral lo
        dice.
*   **El paso 6 se hizo el 2026-12-23** (merge `5f3b199`). La copia está en
    `~/jarvis-backup-2026-12-23/` y después se movió, comprobada con sumas
    SHA-256, a `/mnt/media/backups/`. El `.env` de producción ya tenía
    `JARVIS_AUDIO_ARCHIVE`, así que solo ganó `COMPOSE_FILE`.
    `docker compose config` dio lo mismo antes y después, también en
    `env_file`. Producción responde por Tailscale, y el agente del cliente se
    reinició con el código nuevo.

### Fase 6 — Publicar

#### Fuera del repo

1.  **La clave de mayo.** La orden `curl` de la Fase 0 sigue dando `401`.
2.  **El modo CPU.**
    *   **Preparación.** En el worktree, `git merge --ff-only main`. Después,
        en el `.env` de prueba: `JARVIS_IMAGE_TAG=cpu-check` y
        `COMPOSE_FILE=docker-compose.yml:docker-compose.cpu.yml`. En la
        configuración de prueba, `[diarize.whisperx] asr = "whisper"`.
    *   **La prueba.** Se construye y se arranca. Desde el panel del puerto
        8767 se importa
        `~/.cache/jarvis-bench/ami-validation-0/IB4003/others.wav`.
    *   **Criterio.**
        *   El trabajo termina sin errores.
        *   Su log dice que corrió en CPU.
        *   Su tiempo no se aleja más de un 20 % del `timings.total` de
            `IB4003/hyp.cpu.json` (3d).
    *   **Limpieza:** `docker compose down` y
        `docker image rm jarvis-server:cpu-check`.
3.  **La instalación limpia.**
    *   **Preparación.**
        *   `git -C ~/python/assistant bundle create /tmp/jarvis.bundle main`.
        *   Se crea un usuario de Linux nuevo, con el HOME vacío y en el grupo
            `docker`.
        *   Como ese usuario, `git clone /tmp/jarvis.bundle jarvis`.
    *   **La prueba.** Siguiendo solo el README, con `JARVIS_IMAGE_TAG=clean`
        y `JARVIS_PORT=8768` en su `.env`:
        1.  `docker compose build --no-cache --pull`;
        2.  arrancar el servidor;
        3.  transcribir `examples/sample/ami-IB4003-2min.flac` desde el panel.

        El servidor arranca sin Tailscale.
    *   **Lo que se mide.** Con `du -sh ~/.cache/huggingface ~/.cache/torch ~/.cache/jarvis`,
        lo que se descargó (G3). También el tiempo. Las dos cifras van al
        README y a `docs/install.md`, en un commit en `main`.
    *   **Limpieza.**
        *   `docker compose down` y `docker image rm jarvis-server:clean`.
        *   Se borra el usuario con su HOME (`userdel -r`).
    *   **Lo que queda fuera.** `scripts/setup.sh`, la instalación nativa
        completa, sigue como hoy. El README solo documenta Docker para el
        servidor.
4.  **Revisar el mapa.** Se repite la búsqueda de variantes de la Fase 1
    sobre todo el historial.
    *   Lo nuevo entra en el mapa y en la lista privada.
    *   Si aparece en los archivos, se aplica otra vez el paso 3 de la Fase 1,
        sobre `main`.
5.  **Reescribir.**
    1.  `git clone --no-local --single-branch --branch main ~/python/assistant /tmp/jarvis-public`.
        Solo se clona `main`, porque es lo único que se publica.
    2.  `git -C /tmp/jarvis-public filter-repo --replace-text ~/.config/jarvis/history-replacements.txt --replace-message ~/.config/jarvis/history-replacements.txt`.
        El autor y el correo de cada commit se quedan como están.
    3.  **Los nombres de archivo:**
        `git -C /tmp/jarvis-public log --all --name-only --format= | sort -u | grep -i -w -F -f <lista>`.
        Si sale alguno, se borra `/tmp/jarvis-public`, y se vuelve al paso 1
        con `--path-rename VIEJO:NUEVO` en la orden de `filter-repo`.
6.  **Comprobar.** Esto se hace antes de cualquier commit nuevo.
    *   `gitleaks git /tmp/jarvis-public` no encuentra nada.
    *   En `/tmp/jarvis-public`,
        `JARVIS_PRIVATE_SCAN=required JARVIS_PRIVATE_SCAN_HISTORY=1 $PY -m pytest -q tests/test_no_private_data.py`
        pasa.
    *   `git -C ~/python/assistant rev-parse main^{tree}` y
        `git -C /tmp/jarvis-public rev-parse HEAD^{tree}` dan el mismo hash.
        Es decir, el árbol es idéntico. Esta comparación no trae objetos
        privados al clon público.
    *   `$PY -m pytest -q` pasa en `/tmp/jarvis-public`.

    Si algo falla, se corrige el mapa, se borra `/tmp/jarvis-public` y se
    vuelve al paso 5.
7.  **Un commit después de la reescritura,** en `/tmp/jarvis-public`:
    *   **Los identificadores de commit.** Lo hace una orden de un solo uso,
        con `.git/filter-repo/commit-map`, que tiene pares de hash viejo y
        nuevo de 40 caracteres.
        *   Revisa `docs/bench/results.tsv`, `docs/adr/**/*.md` y
            `docs/designs/**/*.md`.
        *   Cada palabra hexadecimal de 7 a 40 caracteres que sea el principio
            de un solo hash viejo pasa a ser el principio del hash nuevo, con
            el mismo largo.
        *   Un `-dirty` que vaya detrás se queda como está, porque solo cambia
            la parte hexadecimal.
        *   El diff se revisa a mano.
    *   **Las URL.** `https://github.com/<owner>/jarvis` pasa a ser la URL real
        del repo público.
    *   **`.gitleaksignore`** se borra.
    *   **Comprobación:** en `/tmp/jarvis-public`, `$PY -m pytest -q` y
        `JARVIS_PRIVATE_SCAN=required $PY -m pytest -q tests/test_no_private_data.py`
        pasan otra vez. Este clon no tiene el hook `pre-push`, porque
        `core.hooksPath` no se copia al clonar, así que esta es la última
        comprobación antes de subir.
8.  **Subir.**
    1.  **El nombre del repo.** El privado se llama hoy `<owner>/jarvis`.
        GitHub no deja crear otro con ese nombre mientras exista. Si el
        público tiene que llamarse así:
        1.  El privado se renombra a `<owner>/jarvis-private` (Settings →
            General). GitHub redirige el nombre viejo al renombrado, pero
            solo hasta que otro repo toma ese nombre.
        2.  En cada clon que apunta al nombre viejo (el PC, el portátil y el
            Mac), se corre
            `git remote set-url origin git@github.com:<owner>/jarvis-private.git`,
            y se comprueba con `git remote -v`. Esto va antes del paso 2. Si
            no, un `git push` desde un clon viejo subiría el historial privado
            al repo público.

        Si el público usa otro nombre, no hace falta nada de esto.
    2.  Se crea en GitHub el repo público, vacío, sin README ni licencia.
    3.  `git -C /tmp/jarvis-public remote add origin <url>` y
        `git -C /tmp/jarvis-public push -u origin main`.
    4.  Se activa el aviso privado de fallos de seguridad (Settings →
        Security).

    El repo privado queda privado, como archivo del historial original.
9.  **Pasar cada máquina al repo público:**
    *   **El PC.** Es el servidor y también un cliente.
        1.  `docker compose down` en `~/python/assistant`. Los trabajos
            pendientes se quedan en `~/Jarvis_Queue`.
        2.  Para cada worktree (`assistant-tuning`, `assistant-mejoras` y
            `assistant-cs`), se comprueba que `git status --short` sale vacío
            y se revisa `git log main..<rama>`. Después,
            `git worktree remove`. Las ramas con commits sin mezclar siguen en
            el repo privado.
        3.  `mv ~/python/assistant ~/python/assistant-private`.
        4.  `git clone <url> ~/python/assistant`. Es la misma carpeta, así
            que el proyecto de compose sigue llamándose `assistant`.
        5.  Se mueven `.env` y `.venv` desde `assistant-private`. El `.venv`
            vuelve a su misma ruta, así que sus rutas internas siguen
            valiendo.
        6.  `docker compose build && docker compose up -d`.
        7.  `scripts/install-client-agent.sh`.
        8.  El enlace `~/.local/bin/jarvis-record` ya apunta a
            `~/python/assistant/scripts/jarvis-record-linux`.
        9.  Una grabación de prueba.
        10. Existen `~/python/assistant/tools/workstreams.py` y
            `rebuild_topic_synthesis.py`, que llama `organize-vault`.
    *   **El portátil y el Mac.**
        1.  `git clone <url> ~/python/assistant`.
        2.  `uv venv --python 3.13 .venv && uv pip install --python .venv/bin/python -e .`.
            En el Mac es `-e ".[mac]"`, para el flujo todo local (D6).
        3.  `ln -sfn ~/python/assistant/scripts/jarvis-record-<linux|macos> ~/.local/bin/jarvis-record`.
        4.  `scripts/install-client-agent.sh`.
        5.  Una grabación de prueba que llega al servidor.
    *   **El clon viejo de cada máquina se borra** solo después de su
        grabación de prueba, y después de comprobar que no tiene cambios sin
        commitear ni commits sin subir. En el PC es
        `~/python/assistant-private`, y en el portátil y el Mac es
        `assistant-cs`.

#### Notas de la implementación de la Fase 6 (2026-12-23)

*   **La clave de mayo** sigue rechazada (`401`).
*   **El modo CPU en Docker cumple:** 1.298 s frente a 1.271 s en 3d (+2 %).
    El trabajo terminó sin errores, en CPU (`device=cpu`, int8, 24 hilos).
    *   La transcripción tarda más en la imagen (385 s frente a 306 s),
        probablemente porque la imagen lleva CTranslate2 4.7.1 (`base.lock`)
        y el venv del host 4.9.2. La diarización tarda menos (806 s frente a
        862 s).
    *   La primera corrida dio +32 %, porque la reescritura del historial y
        las pruebas corrían a la vez. Con 24 hilos, un núcleo ocupado frena
        todo. Se repitió con la máquina parada.
*   **La instalación limpia** se hizo con un HOME vacío
    (`~/jarvis-clean`), no con un usuario nuevo, porque crear usuarios pide
    `sudo`. El clon salió de `~/python/jarvis-public`, en lugar de la URL.
    Encontró dos fallos:
    *   **El clip de ejemplo no estaba en git.** La regla `*.flac` de
        `.gitignore` lo dejaba fuera, y el paso "Your first meeting" del
        README fallaba. Ahora hay una excepción para `examples/sample/`.
    *   **La primera importación daba un 500.** El README crea
        `~/Jarvis_Logs`, pero no `sessions`, y la importación medía el disco
        libre de esa carpeta antes de crearla. Ahora la crea, y la prueba de
        importación empieza sin ella.
    *   **Las cifras (G3):** la imagen se construye en 420 s y ocupa 13,5 GB.
        La primera transcripción del clip tarda 167 s con las descargas, y
        baja 6,74 GB de modelos (Hugging Face 6,0 GB, torch 0,36 GB). Van en
        el README y en `docs/install.md`.
    *   **Queda un aviso** en cada trabajo: matplotlib no puede crear
        `~/.config/matplotlib`, porque Docker crea `~/.config` como root
        para montar `~/.config/jarvis`. Usa una carpeta temporal y sigue.
        Pasa también en producción.
*   **El mapa.** La búsqueda de variantes, repetida sobre todo el
    historial, dio 3 candidatas nuevas, todas palabras normales, marcadas
    `n`. Las 88 palabras del catálogo tienen regla en el mapa.
*   **La reescritura** se hizo en `~/python/jarvis-public`, no en `/tmp`,
    porque tiene que durar hasta que el autor apruebe la subida. Tardó
    383 s y dejó 170 commits de 172: `filter-repo` quita los que quedan
    vacíos.
    *   Ningún nombre de archivo del historial coincide con la lista privada
        ni con el catálogo.
    *   `gitleaks` no encuentra nada, tampoco sin `.gitleaksignore`.
    *   El escaneo privado con historial pasa, el árbol es idéntico al de
        `main` y pasan las 502 pruebas.
*   **El commit después de la reescritura** cambia 24 identificadores de
    commit (144 usos) en 11 archivos. Los de otros repos (anarlog,
    onnx-asr) se quedan. `68a4e95` no era de este historial: era el revert
    de 3b antes de enmendar su mensaje, y pasa a `79d0e4a`.
*   **Los commits de `main` posteriores a la reescritura** se copian al clon
    con `git format-patch` y `git am`.
*   **El nombre del repo público es `jarvis-meetings`.** El privado sigue
    llamándose `jarvis`, así que no hace falta renombrarlo ni cambiar el
    remoto de cada máquina. Las órdenes de clonar del README y de `docs/`
    clonan en la carpeta `jarvis`, así que `cd jarvis` y el resto siguen
    valiendo.
*   **El correo del trabajo no se publica.** 29 commits tenían como autor el
    correo del trabajo, que lleva el nombre de la empresa (G5). La
    reescritura lo cambia por la dirección `noreply` de GitHub del autor, con
    `--mailmap`. El correo personal se queda, como decide G5.
*   **El paso 8 se hizo el 2026-12-23:** el repo es público, con el aviso
    privado de fallos activado. Un clon anónimo por HTTPS coincide con el
    local.
*   **El paso 9 en el PC se hizo el mismo día.**
    *   El clon público se hizo antes de parar nada, al lado del viejo. Así,
        el servidor estuvo parado 130 s: mover las carpetas, construir con la
        caché y arrancar.
    *   Se movieron `.env`, `.venv` y también `.claude/`, que tiene los
        permisos de Claude Code para este proyecto.
    *   El `user.email` global de git es el del trabajo. El clon nuevo lleva
        un `user.email` local, el personal, como el privado. También lleva
        `core.hooksPath`, para que el `pre-push` corra el escaneo privado.
    *   La grabación de prueba entró con la cola parada. Llegó en 1 s y se
        borró antes de transcribirla, para no dejar una nota en el vault. El
        agente la quitó del outbox en su siguiente revisión.
    *   **El worktree `assistant-cs` sigue,** porque la sesión de Claude que
        hizo este paso corría dentro. Ahora cuelga de
        `~/python/assistant-private`.
    *   **El `main` privado no se subió a GitHub.** El repo privado tiene
        colaboradores, y sus 96 commits sin subir añadían 444 líneas con
        datos privados que esos colaboradores no veían. Por eso
        `~/python/assistant-private` se guardó entero en el disco de copias
        (un bundle de git con las 14 ramas y el stash, comprobado al
        restaurarlo) y después se borró.
*   **Falta el paso 9 en el portátil y el Mac.** Sus clones apuntan al repo
    privado. Cada clon nuevo necesita su `user.email` local.

### Verification Plan

*   **Build:**
    *   `docker compose --env-file ~/python/assistant/.env config --images`
        da `jarvis-server:latest` sin `JARVIS_IMAGE_TAG`, y
        `jarvis-server:tuning` con esa variable.
    *   `JARVIS_TOKEN=x JARVIS_HOME=/tmp/jarvis-config-check docker compose config --quiet`
        sale con 0.
    *   `JARVIS_TOKEN=x JARVIS_HOME=/tmp/jarvis-config-check docker compose -f docker-compose.yml -f docker-compose.cpu.yml config`
        no tiene `deploy`, y su `NVIDIA_VISIBLE_DEVICES` está vacía.
    *   En la mezcla, `docker compose config` solo cambia en la forma de
        `env_file`.
*   **Unit Tests:** `$PY -m pytest -q`. Tienen que pasar las 483 pruebas de
    hoy más las nuevas.
*   **Static Analysis & Linting:** `ruff check .` da 0 avisos.
*   **Datos privados:**
    *   `tests/test_no_private_data.py` en cada corrida de pruebas.
    *   El hook `pre-push` antes de cada push.
    *   En la Fase 6, sobre el clon reescrito: gitleaks, la prueba con
        `JARVIS_PRIVATE_SCAN_HISTORY=1` y el hash del árbol.
*   **Calidad y velocidad:**
    *   **G1.** Ninguna métrica empeora más de 0,2 puntos frente a las tres
        filas de la línea base. Los nombres dan 40 o más, y las voces 97 de
        97 (Fase 5, paso 3).
    *   **G2.** La mediana de tres corridas, con la cola en pausa, baja al
        menos un 5 %, y esa bajada es mayor que la dispersión de las corridas.
    *   **3d.** La fila de CPU frente a `fad176d-dirty`. No bloquea.
*   **Prueba de salida idéntica:** `diff -r` vacío (Fase 4, entrada 8).
*   **La ayuda de la CLI:** `--help` y `vars(parse_args([]))` iguales antes y
    después de la Fase 4.
*   **Test Coverage Requirement:** no hay un porcentaje. Toda lógica nueva
    lleva su prueba:
    *   la prueba de datos privados, con su autocomprobación;
    *   `hf_hub_cache_dir`, `_required_repos` y `_prefetch_whisper`;
    *   `_diarize_context` y el lote;
    *   `_asr_and_diarize`, `start_external_asr` y `finish_external_asr`.

    `JARVIS_TERMINAL` y el casco se comprueban con `bash -n` y a mano.
*   **E2E/Integration:**
    *   3 reuniones reales en el servidor de prueba, y una grabación con el
        cliente del worktree (Fase 5, paso 5; CUJ 1).
    *   Una reunión de AMI en modo CPU (Fase 6, paso 2).
    *   La instalación limpia con un usuario nuevo, siguiendo solo el README
        (Fase 6, paso 3; CUJ 2).
