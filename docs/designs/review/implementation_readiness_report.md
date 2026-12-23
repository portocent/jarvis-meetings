> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Etapa 9: ¿está listo para implementar?, ronda 1

*   **Documento:** `docs/designs/PLAN-optimizar-y-publicar.md`. Se revisó el plan detallado, de la línea 936 a la 1418. Las líneas 1 a 935 son la parte de diseño que ese plan tiene que implementar.
*   **Fecha:** 2026-12-22.
*   **Revisores:** los tres terminaron, cada uno con su contexto limpio.

    | Revisor | Estándar |
    |---|---|
    | `egm-implementation-readiness` | `implementation-readiness-standard` |
    | `egm-codebase-details` | `implementation-readiness-standard` |
    | `egm-style` | ninguno |

*   **Contexto que recibieron:** el mismo de las etapas 5 y 7. Ninguno leyó `docs/designs/review/`.
*   **Lo que comprobó el orquestador:**
    *   **El `try` de `main()` es una espera.** En `jarvis/cli.py:1950-1953`, el `try` es solo un bucle de espera de dos líneas, y el `finally` empieza en la 1954. Esto da la razón a codebase B4, readiness M12 y style M11.
    *   **Siete scripts dependen de su carpeta.** `tools/compare_models.py:33`, `tools/eval_ami.py:47` y `tools/eval_voiceid_loo.py:28` usan `parent.parent` para encontrar la raíz del repo. Esto da la razón a codebase B6(d) y readiness M6.
    *   **La carpeta de salida del cliente se puede cambiar.** `outbox_dir` se cambia desde la sección `[client]` de la configuración (`jarvis/remote/settings.py:105-106`), aunque no por una variable de entorno. Readiness M14 dice que no se puede cambiar, y eso no es del todo cierto. Su arreglo, una configuración de prueba con `[client] outbox_dir`, sí es válido.

| Revisor | 🔴 Blocker | 🟡 Major | 🟢 Nit |
|---|---|---|---|
| `egm-implementation-readiness` | 6 | 18 | 10 |
| `egm-codebase-details` | 6 | 14 | 11 |
| `egm-style` | 2 | 14 | 14 |

Identificadores: `readiness-1-*`, `codebase-1-*`, `style9-1-*`.

**Dónde coinciden los tres.** El plan detallado no implementa lo que añadió la resolución de la etapa 7. Faltan:

*   el servidor de prueba;
*   las mediciones base;
*   el compose para otra máquina;
*   el audio de ejemplo;
*   la prueba de salida idéntica;
*   3e;
*   `SECURITY.md`;
*   la reescritura del historial y el paso de cada máquina al repo nuevo.

Es el mismo bloqueante que encontró la etapa 8.

**Lo nuevo de esta etapa** son errores sobre el código:

*   el reparto de `main()` alrededor del `try/finally`;
*   el import circular al partir `export_obsidian.py`;
*   los 8 scripts que se rompen al moverlos a `tools/bench/`;
*   la interfaz de 3c, que no es la de Parakeet;
*   la caché de Hugging Face: importar `huggingface_hub` rompe la política sin red;
*   `JARVIS_TERMINAL`, cuyo valor tiene espacios y se parte.

--------------------------------------------------------------------------------

## Informe 1: Implementation readiness (`egm-implementation-readiness`)

**Veredicto: NO LISTO.** Con solo las líneas 936-1418, nadie puede implementar el diseño sin tomar decisiones importantes.

*   **Faltan tareas enteras** que el diseño exige: el servidor de prueba, la línea base con su desglose, el compose para otra máquina, el audio de ejemplo, la prueba de salida idéntica, la reescritura del historial y el paso de cada máquina.
*   **Varias tareas que sí están contradicen** el diseño o el código.

Las rutas del informe son relativas a `/home/<usuario>/python/assistant`.

### Blocker

**B1. La Fase 0 no monta el servidor de prueba (936-955; diseño 377-398, 624-634).**
- **Qué falla.** Falta modificar `docker-compose.yml` con dos líneas:
  - `image: jarvis-server:${JARVIS_IMAGE_TAG:-latest}`
  - `JARVIS_QUEUE_DIR: ${JARVIS_QUEUE_DIR:-${JARVIS_HOME}/Jarvis_Queue}`

  También faltan:
  - el `.env` de prueba (`JARVIS_IMAGE_TAG=tuning`, `JARVIS_PORT=8767`, `JARVIS_HOME=…/jarvis-test`, `JARVIS_AUDIO_ARCHIVE`);
  - crear `~/jarvis-test/`, con una copia de la configuración y del vault, y las cachés copiadas con `cp -al`;
  - comprobar que ninguna ruta de prueba apunta a los datos reales.
- **Por qué importa.** `docker-compose.yml:16` fija `jarvis-server:latest`, así que un `docker compose build` en el worktree le cambia la etiqueta a la imagen de producción. Con `restart: unless-stopped` (línea 17), el siguiente `up` o reinicio de producción corre el código del worktree, y eso rompe G6. La etiqueta `jarvis-server:main-536eb00` de la línea 948 no lo evita, y ningún otro paso la usa.
- **Arreglo.** Añadir a la Fase 0:
  - "`docker-compose.yml` (Modificar)", con esas dos líneas tal cual.
  - Una subsección "Fuera del repo", con el `.env` completo y las órdenes `cp`.
  - Una comprobación concreta: que `vault_path`, `sessions_dir` y `audio_archive_dir` de la configuración de prueba queden dentro de `~/jarvis-test`, y que una búsqueda del HOME real en esa configuración salga vacía.

**B2. La línea base no es la que pide el diseño (950-955; diseño 157-163, 399-405, 587-589, 904-906).**
- **Qué falla.**
  - El plan pide una fila. El diseño pide tres corridas y la mediana, y que cada fila tenga el tiempo de cada fase (con la carga separada del proceso) y los picos de VRAM y RAM.
  - Hoy `tools/eval_bench.py:60-63` solo escribe `runner_s`, y el runner solo da `whisper`, `align`, `diarize` y `total` (`tools/run_whisperx.py:683-688`), sin la carga ni la memoria.
  - Ninguna tarea añade columnas, mide la VRAM ni actualiza `gpu_min_free_gb` (`jarvis/remote/settings.py:34`) y el README con la cifra medida. La línea 1181 da "8 GB" sin haberlo medido.
  - Si se añade la medición antes de medir, la fila sale como `536eb00-dirty`, porque `eval_bench.py:340` usa `git describe --dirty`.
- **Por qué importa.** Sin esto no se puede aplicar G2, que usa la mediana y la dispersión. Y 3e se queda sin su regla para decidir, que es la suma de los picos.
- **Arreglo.** Una tarea de medición que fije:
  - claves nuevas en `timings`: `*_load` y `*_run` para cada fase;
  - `peak_vram_gb` y `peak_rss_gb` para cada fase, con un método fijo que incluya el subproceso del ASR externo;
  - las columnas nuevas de `RESULTS_HEADER`, con sus pruebas en `tests/test_eval_bench.py`;
  - el commit sobre `536eb00` que etiqueta las filas;
  - las tres corridas, y la tarea de actualizar `gpu_min_free_gb` y el README.

**B3. Falta el compose para otra máquina de la Fase 1 (diseño 434-451).**
- **Qué falla.** No hay tarea para ninguno de estos cambios:
  - `env_file` con `required: false`. Hoy `docker-compose.yml:32-33` exige el archivo de secretos del autor.
  - `docker-compose.tailscale.yml` (Crear), con el socket que hoy está en la línea 43.
  - `TZ:-UTC`. Hoy trae el huso horario del autor (línea 25).
  - `JARVIS_AUDIO_ARCHIVE:-${JARVIS_HOME}/Jarvis_Audio` (línea 42).
  - `.env.example` con `/home/<usuario>` y la nota de que la ruta tiene que ser absoluta.
  - `COMPOSE_FILE` en el `.env` del autor.
  - La comprobación de que arranca sin Tailscale.
- **Por qué importa.** El CUJ 2 y el paso 6 de la Fase 5 fallan en otra máquina.
- **Arreglo.** Una entrada por archivo, con el YAML completo, y la comprobación en el plan de verificación.

**B4. Falta el audio de ejemplo (diseño 477-480; G5 190-192; CUJ 2).**
- **Qué falla.**
  - No hay tarea para `examples/sample/<archivo>.flac` ni para `examples/sample/ATTRIBUTION.md`.
  - No dice qué reunión de AMI se usa, qué tramo, ni con qué orden de `ffmpeg` se corta.
  - No dice cómo lo transcribe un usuario nuevo. ¿Con "Importar una grabación" del panel?
- **Por qué importa.** Sin el audio no se pueden hacer el paso 6 de la Fase 5 ni el CUJ 2.
- **Arreglo.** Fijar la reunión, el inicio y el fin del tramo, la orden exacta, el texto de atribución y el paso "First recording" del README.

**B5. Falta la prueba de salida idéntica de la Fase 4 (diseño 307-308, 362, 615-618).**
- **Qué falla.** No hay tarea ni comprobación en el plan de verificación. Tampoco dice:
  - qué 20 sesiones se usan;
  - cómo se exporta a un vault temporal con `main` y con el worktree. ¿Con `--config` y otro `vault_path`, más `--export-obsidian-all`?
  - qué orden `diff -r` se corre.
- **Por qué importa.** Es lo único que cumple la regla 1 en el cambio de estructura que más riesgo tiene para la grabación diaria.
- **Arreglo.** Una entrada con las sesiones (o la regla para elegirlas), las órdenes para los dos lados y el criterio: el `diff` tiene que salir vacío.

**B6. La Fase 6 no hace lo que pide el diseño (1375-1384 frente a 652-705), y es el riesgo principal de la tarea (867-870).**
- **Faltan pasos:**
  - Comprobar la clave.
  - Buscar las variantes de cada nombre. El plan dice "la misma comparación por erratas de names_check", pero esa comparación no existe: `names_check.py:60-61` usa `SequenceMatcher ≥ 0.6`, no "una letra de distancia".
  - Crear el clon nuevo y correr `git filter-repo --replace-text F --replace-message F`.
  - Revisar los nombres de archivo con `--path-rename`.
  - Reescribir solo `main`.
  - Comprobar que el árbol final es idéntico y correr las pruebas sobre el resultado. Si algo falla, volver al paso 3.
- **El formato se contradice.** La línea 962 dice `literal==>reemplazo`, y el diseño (660) dice `regex:\bNombre\b==>Inventado`. Con reemplazos literales, un nombre corto cambia trozos de otras palabras, y la Fase 1 y la Fase 6 dejan de coincidir.
- **El orden se contradice.** El plan cambia `results.tsv` y `docs/adr/*.md` en el clon reescrito (1377-1379), pero no dice si lo hace antes o después de comprobar que el árbol es idéntico. Si lo hace antes, el `git diff` nunca sale vacío.
- **El mapa de commits se queda corto.** Deja fuera `docs/designs/` (diseño 679-680) y el sufijo `-dirty` (681). Tampoco resuelve que `results.tsv` guarda los hashes con 7 caracteres y `commit-map` con 40.
- **Arreglo.** Reescribir la Fase 6 como pasos numerados, con las órdenes completas:
  - el formato `regex:`, con límites de palabra y las reglas más largas primero;
  - el orden: primero comprobar el árbol, después hacer el commit con los identificadores traducidos;
  - un método definido para buscar variantes, con su umbral.

### Major

**M1. La revocación de la clave (1381 frente a diseño 373-375).**
- **Qué falla.** El plan revoca la clave en la Fase 6. El diseño la revoca ya, en la Fase 0, porque la clave ya está en GitHub, y pide comprobar que `whoami-v2` responde 401.
- **Arreglo.** Pasar la revocación a la Fase 0, con la orden `curl` de la comprobación, y repetir la comprobación en la Fase 6.

**M2. `tools/private_scan.py` (980-998) se aparta del diseño (452-468).**
- **Mayúsculas.** El plan distingue mayúsculas y el diseño no. Con el plan no se detecta un slug en minúsculas como el de `tools/eval_voiceid_enrollment.py:40`, y `\b` no corta en `_`.
- **Fuentes.** Faltan los workstreams y hubs del vault, y la parte izquierda de `history-replacements.txt`.
- **Interfaz.** El diseño dice `--tree` y `--history`; el plan, "por defecto" y `--history`. La línea 1396 lo usa sin ninguna opción. No hay opciones para indicar dónde están las listas, y la prueba de 1006-1007 las necesita.
- **Listas que faltan.** No se define el código de salida. El hook tiene que fallar, y la prueba, saltarse.
- **Hook `pre-push`.** No hay tarea: ni el archivo ni cómo instalarlo.
- **IP.** "El prefijo de la IP" (975) no sirve, porque los docs tienen tres IP distintas (`docs/CLIENTE-SERVIDOR.md:39`, `docs/adr/ADR-001-cliente-servidor.md:24-26`).
- **Arreglo.** Fijar:
  - las opciones: `--tree|--history`, `--people`, `--denylist`, `--replacements` y `--require-lists`;
  - la búsqueda sin distinguir mayúsculas, con límites de letra o número;
  - los códigos de salida 0, 1 y 2;
  - la tarea del hook.

**M3. El mapa de reemplazos está incompleto, y no se puede aplicar tal como está (961-978).**
- **Lo que no cubre.** El diseño (414-417) pide también:
  - los workstreams, hubs y proyectos;
  - los títulos de reuniones y los trozos de transcripción;
  - los nombres de máquina;
  - el usuario de GitHub;
  - el identificador de la app de macOS (`docs/CLIENTE-SERVIDOR.md:126`), que la lista del correo no ve.
- **La orden no existe.** "Una orden de un solo uso" (977) no está definida. Tiene que reemplazar exactamente igual que filter-repo; si no, la comprobación del árbol de la Fase 6 falla.
- **Los marcadores.** No fija los marcadores de IP, correo y máquina. Además, `/home/user` (972) no coincide con `/home/<usuario>` (diseño 444).
- **Arreglo.** Una tabla con cada categoría y su marcador exacto, y la orden o el script exacto, aplicado sobre `git ls-files` y sin binarios.

**M4. La lista de archivos de la Fase 1 está incompleta (1015-1066).**
- **Archivos que faltan.** El diseño (430-433) incluye:
  - `docs/designs/PLAN-optimizar-y-publicar.md` y `docs/designs/review/*.md`;
  - `docs/adr/review/zoom_out_report.md`;
  - `docs/adr/arquitectura-cliente-servidor.html` y `.json`.
- **El plan se cambiaría a sí mismo.** Escribe la ruta real del autor (971), y su errata de ejemplo es un nombre que aparece en `tests/test_correct.py:29`. Aplicar el mapa a este archivo reescribe sus propias instrucciones.
- **Arreglo.** Sacar la lista de lo que encuentre el escáner, y escribir los ejemplos del plan con el elenco inventado y `/home/<usuario>`.

**M5. Las dependencias (1103-1120) contradicen el código y el diseño.**
- **El extra `dev` ya existe.** `pyproject.toml:46-49` ya lo tiene, con las mismas versiones que `requirements-dev.txt:10-11`. Llamarlo "un extra nuevo" no cambia nada.
- **El extra `server` no se borra.** Faltan borrarlo (líneas 34-45) y borrar su comentario (24-26).
- **`requires-python` no se sube.** Falta pasarlo a `">=3.13"`; hoy es `>=3.10` (línea 10).
- **Faltan tres archivos obsoletos.** No se borran `requirements/cuda.in`, `requirements/cuda.lock` ni `requirements/whisperx.in`, ni se editan sus menciones en `scripts/setup.sh:146-151` y `docker/Dockerfile.test-cpu:16` (diseño 492).

**M6. Mover a `tools/bench/` rompe otros 8 scripts (1142-1153).**
- **Calculan la raíz del repo con `parent.parent`.** Son `compare_llm.py:40,57`, `compare_models.py:33`, `eval_ami.py:47`, `eval_transcription.py:58`, `eval_voiceid_enrollment.py:54`, `eval_voiceid_loo.py:28` y `eval_voiceid_selection.py:43`. Si se ejecutan como script, `import jarvis` falla.
- **Una prueba depende de la ruta.** `tests/test_eval_bench.py:70` hace `sys.path.insert(0, "tools")` para cargar `silver_reference`.
- **Textos con la ruta vieja.** Los docstrings de `eval_bench.py:26-35` y `config.example.toml:29,118,365` citan la ruta vieja.
- **Arreglo.** Listar cada línea que pasa a `parents[2]`, y cada ruta nueva.

**M7. 3a no tiene la tarea del código (1223-1231; diseño 539-549).**
- **Falta el cambio.** No hay tarea para cambiar a `HF_HUB_CACHE` en `run_whisperx.py:155-159` y `176-185` y en `jarvis/voiceid.py:435`, con su prueba.
- **Se mide de menos.** Con un `HF_HOME` vacío queda fuera `TORCH_HOME`, donde se descarga el wav2vec2 en inglés. El diseño pide un HOME vacío.
- **Una decisión abierta.** "Si aparece algo de más…" deja la decisión a quien implementa.
- **Falta una línea del README.** La que dice que turbo se descarga la primera vez que hace falta como reserva.

**M8. 3b está incompleto (1233-1256).**
- **Falta el primer experimento.** El diseño prueba antes un lote mayor en los embeddings, y el plan no tiene ni el parámetro, ni los valores, ni la fila.
- **No se puede probar contra `main()`.** La prueba "usa autocast en CUDA" no se puede escribir contra `main()`, que importa whisperx (`run_whisperx.py:463`). Hay que sacar una función aparte, por ejemplo `_diarize_context(device, precision)`, y probar esa.
- **Falta cómo decidir.** No dice cuántas corridas se hacen, ni si se usa la mediana para decidir G2.

**M9. 3c no se puede implementar sin decidir cosas (1258-1273).**
- **La interfaz no es la de Parakeet.** "La misma interfaz que asr_parakeet.py, con `--lang`" es falso: `asr_parakeet.py:15,33-37` no tiene `--lang`.
- **Dos decisiones en el runner.** `run_external_asr` (`run_whisperx.py:377-388`) presta las librerías de CUDA solo a `parakeet`, y a los demás les pasa `--lang` y `--context-file`. Hay que decidir las dos cosas para `qwen3-onnx`. El contexto afecta a G1, porque es lo que ayuda a reconocer los nombres.
- **Las opciones de `--asr` están cerradas.** Lo están en `run_whisperx.py:311` y en `eval_bench.py:499`.
- **La etiqueta tiene que empezar por `qwen3-onnx`.** La etiqueta de `EXTERNAL_ASR` tiene que llevar ese prefijo; si no, `eval_bench.py:379` aborta.
- **Detalles sin fijar:**
  - los idiomas;
  - la variante del modelo, fp32 o int8 (la cuantización cambia la calidad, diseño 736);
  - cómo se corta el audio (Qwen3 usa Silero y trozos de 20 s, `asr_qwen3.py:63-65`);
  - la versión de `onnx-asr`;
  - la orden para crear el venv.

**M10. Modo CPU (1275-1287).**
- **El contenedor puede ver la GPU.** `docker-compose.cpu.yml` no vacía `NVIDIA_VISIBLE_DEVICES` (diseño 574-576), y la imagen lo fija a `all` (`docker/Dockerfile.server:18`). El paso 5 de la Fase 5 corre en el PC, que tiene GPU. Si el runtime por defecto es nvidia, `device="auto"` (`jarvis/config.py:840-848`) elige CUDA.
- **No dice cómo llega la configuración.** Falta cómo llegan `asr="whisper"` y `device="cpu"` al contenedor, y en qué sección. `asr` está en `[diarize.whisperx]`, y `device` aparece en tres secciones.
- **Puede romper una prueba.** `tests/test_config_example_defaults.py:76-78` toma la primera asignación comentada de cada sección. Un `# device = "cpu"` antes del valor por defecto, o un `# [sección]` dentro del bloque, rompe la prueba.
- **Arreglo.** Poner `environment: {NVIDIA_VISIBLE_DEVICES: ""}`, fijar las secciones y poner el bloque al final del archivo, sin cabeceras `# [..]`.

**M11. 3e no está (diseño 583-589).**
- Faltan la tarea, el archivo (`tools/run_whisperx.py`), el mecanismo (hilo o proceso), la regla de VRAM y la prueba.

**M12. Partir `cli.py` (1297-1327): la descripción no coincide con el código.**
- **El bucle de 356 líneas no existe.** El `try` es una espera de dos líneas (`cli.py:1951-1953`); las ~354 líneas son el `finally:` (1954-2308). `run_recording` y `finish_recording` no tienen un límite definido entre las dos, y hay que conservar que el cierre corra en un `finally`.
- **`main()` hace más de "tres cosas".** Tiene unas 25 ramas `if args.X: handle_X()`, que no se excluyen entre sí y van en un orden fijo (1472-1649). Además están `--list-sources`, `--setup-macos-audio`, `--init-config` y la restauración del terminal (1462-1468).
- **Falta qué lleva `state`.** No lista sus campos. Estas funciones internas comparten `state`, `state_stats` y `dead_stream` (1712-1949):
  - `_status_line`;
  - `handler` (para SIGINT, SIGTERM y SIGHUP);
  - `_on_dead_stream`;
  - `_on_bookmark`;
  - `_audio_health_threads`.
- **Cambia una firma.** `parse_args(argv)` cambia la firma actual, `parse_args()` (`cli.py:102`), que usa `tests/test_cli_parser.py:9`.
- **Cita algo que no existe.** Las "2 líneas que parchean jarvis.cli" (1325) no están.
- **Falta una comprobación.** No hay ninguna de que la ayuda no cambie.
- **Arreglo.** Fijar dónde termina cada parte, los campos del dataclass y adónde va cada rama. Usar `argv=None`, y comprobar que `python -m jarvis --help` y `vars(parse_args([]))` salen iguales antes y después.

**M13. Partir `export_obsidian.py` (1329-1354).**
- **Import circular.** `SessionInputs` se queda en la fachada, pero las funciones que se mudan lo reciben (`export_obsidian.py:202`). Hay que fijar en qué módulo va, por ejemplo `jarvis/obsidian/inputs.py`, o importarlo bajo `TYPE_CHECKING`.
- **Faltan dos constantes y el orden de imports.** No dice adónde van `_TOPIC_STATE_LABELS` (434) ni `_PEOPLE_FREEFORM_HINT` (884), ni quién importa a quién entre los módulos nuevos.
- **`_update_index` va al sitio equivocado.** El plan lo lleva a `ledger.py`, y el diseño (611) lo manda a `index.py`.
- **La cuenta de archivos.** Importan de `export_obsidian` 21 archivos, no 18. Entre ellos están `tools/workstreams.py` y `tools/rebuild_topic_synthesis.py`, que usa organize-vault.

**M14. La Fase 5 (1367-1373) se queda en la mezcla (diseño 620-650).**
- **Reenvío.** No dice cómo se reenvían reuniones ya grabadas: `jarvis-client` solo manda lo que hay en el outbox (`jarvis/remote/client.py:6-9`). Tampoco dice qué se compara con el vault real.
- **Grabación desde el worktree.**
  - `JARVIS_SERVER_URL` existe (`settings.py:111`).
  - El outbox es `~/Jarvis_Outbox`, sin forma de cambiarlo (`settings.py:46`). El agente de producción mandaría la grabación de prueba a producción.
  - Hay que fijar un `--config` de prueba con `[client] outbox_dir` dentro de `~/jarvis-test`.
- **Instalación limpia.** Falta el procedimiento: usuario nuevo, grupo docker, otra etiqueta, otro puerto y `--no-cache`.
- **Mezcla.** Faltan parar el servidor de prueba, hacer la copia en `~/jarvis-backup-<fecha>/` y reconstruir producción.

**M15. El plan de verificación (1386-1412) se queda corto frente a G1, G2 y la Fase 5.**
- **Voces.** Falta comprobar que `eval_voiceid_loo.py` da 97/97.
- **Nombres.** No dice qué NAMES_FILE ni qué carpetas usar, ni cómo generar los `hyp.*.json` con contexto (`names_check.py:10,42`).
- **Bench.** Falta `--asr qwen3`. Por defecto usa `whisper`, y se compararía con una línea base de Qwen3.
- **G2.** Se queda en "5 %". Faltan la mediana de 3 corridas con la cola en pausa y la regla de la dispersión.
- **Modo CPU.** Faltan la referencia `10813fb-dirty`, el margen del 20 % y que el log muestre CPU.
- **Otras comprobaciones.** Faltan la salida idéntica, el arranque sin Tailscale y que `--help` salga igual.

**M16. Idioma, README y docs (1176-1219).**
- **La línea de aviso no llega a todo.** "Historical design record" no llega a `docs/designs/` ni a `docs/designs/review/` (diseño 526-528).
- **Comentarios en español.** `requirements/base.in` tiene comentarios en español, y D3 los quiere en inglés.
- **La regla de CONTRIBUTING.** La de 1128 no recoge la excepción de los documentos de diseño.
- **Secciones del README sin sitio.** La tabla 2.10 no dice adónde van "Quality metrics" (`README.md:736`), "Structure" (79), "Client-server mode" (175), "Features", "TL;DR" y la sección de pruebas.
- **Lo que el README tiene que decir.** El punto 2.9 deja fuera:
  - el NVIDIA Container Toolkit;
  - Docker Compose 2.24 o más nuevo;
  - que sin Tailscale solo escucha en 127.0.0.1;
  - que `JARVIS_BIND=0.0.0.0` no se soporta;
  - la atribución de AMI;
  - la descarga de turbo.

**M17. Falta el paso de cada máquina (diseño 694-705).** El plan solo dice "borrar los worktrees viejos" (1383). Faltan:
- clonar el repo nuevo y copiar el `.env`;
- volver a apuntar `~/.local/bin/jarvis-record` y correr `scripts/install-client-agent.sh`;
- una grabación de prueba en cada máquina;
- comprobar las rutas que usa organize-vault;
- la condición para borrar el clon viejo.

**M18. Faltan `SECURITY.md` y las licencias de los modelos (diseño 896-897, 252-255, 471-476, 884).**
- No hay tarea para crear `SECURITY.md`, ni para comprobar las licencias en la Fase 1.
- Tampoco dice qué se hace si la licencia de un modelo no lo permite.

### Nit

- **N1 — 1245-1249 sobra.** `eval_bench.py run … -- --diarize-precision fp16` ya pasa la opción al runner (`eval_bench.py:30, 366-369`) y la guarda en `runner_args` (388).
- **N2 — `JARVIS_TERMINAL` (1072-1078).** No dice el formato: si es una cadena o palabras separadas, ni cómo se pone entre comillas un título con espacios (`scripts/jarvis-record-linux:248`).
- **N3 — `zip` (1136-1139).** Listar los 9 avisos y el `strict` que se elige en cada sitio, por ejemplo `correct.py:117`, `asr_qwen3.py:89`, `eval_bench.py:468` y `silver_reference.py:125,147`.
- **N4 — gitleaks en el CI (1094-1099).** Decir si hace falta un `.gitleaksignore` para `b9d56b2` y `f428047` mientras la clave siga en el historial.
- **N5 — `docs/ARCHITECTURE.md` (1202).** G4 pide describir los ocho archivos de más de 800 líneas que no se parten, y el plan no los nombra.
- **N6 — 1373.** "La memoria del proyecto" no dice qué se actualiza ni dónde.
- **N7 — 1293.** Fija la CPU antes de medir. Escribir "la CPU y los hilos donde se midió".
- **N8 — 1208-1213.** Los enlaces desde `docs/adr/` a los docs que se mueven se rompen. Hay que aceptarlo por escrito, o arreglar solo los enlaces.
- **N9 — Cifras viejas.** `.github/workflows/tests.yml:3` dice "223 tests", y el README dice 197.
- **N10 — 948.** Ningún paso de vuelta atrás usa la etiqueta `main-536eb00`.

### Lo que no pudo verificar

- **No ejecutó nada.** No corrió ruff ni pytest, así que no comprobó los 9 avisos ni las 483 pruebas. Tampoco ejecutó git.
- **Archivos fuera del repo.** No leyó el catálogo de personas, así que no comprobó los 16 archivos con nombres ni que ningún nombre real aparezca en la lógica (por ejemplo en `jarvis/transcribe.py`).
- **Documentos que no leyó a fondo:** `docs/HANDOFF-MAC.md`, `docs/PC-ARRANQUE-DESATENDIDO.md`, y el `.html` y el `.json` de `docs/adr/`.
- **Cosas externas sin comprobar:**
  - que `onnx_asr.load_model("speech-llm", …)` sea el identificador correcto, y qué archivos tiene el repo de OpenVoiceOS;
  - cómo revisa gitleaks-action el push de una rama nueva;
  - el runtime por defecto de Docker en el PC;
  - las licencias de los modelos.
- **Lo que no abrió:** `docs/designs/review/` ni la copia de anarlog, que no afecta a la sección revisada.

**Riesgo inmediato:** mientras no exista B1, un `docker compose build` en el worktree sobrescribe la imagen de producción.

--------------------------------------------------------------------------------

## Informe 2: Codebase details (`egm-codebase-details`)

**Veredicto: NO PASA.** La sección 936-1418 no está lista para implementarse, por tres motivos:

- le faltan entradas de archivo que el diseño exige;
- varias de sus afirmaciones sobre el código actual son falsas;
- deja decisiones abiertas que rompen la grabación diaria o la propia validación del plan.

El revisor leyó completos la persona, el estándar, la parte de diseño (1-935), el plan (936-1418) y los archivos de código que se citan abajo.

### Blocker

**B1. Faltan todos los cambios de `docker-compose.yml`, y el build del worktree pisa la imagen de producción.**
- **Plan:** 942-955 (la Fase 0 solo toca `results.tsv`), 957-1099 (la Fase 1 no nombra `docker-compose.yml`) y 1389-1390 (el build).
- **Código:**
  - `docker-compose.yml:16` fija `image: jarvis-server:latest`.
  - `:28` fija `JARVIS_QUEUE_DIR`.
  - `:25` pone por defecto el huso horario del autor.
  - `:32-33` tiene `env_file` sin `required: false`.
  - `:42` pone por defecto la carpeta de audio del autor.
  - `:43` monta el socket de Tailscale.
  - No existe `docker-compose.tailscale.yml`.
- **Qué está mal:** el diseño pide estos cambios en la Fase 0 (379-383) y en la Fase 1 (434-451). El plan no los lista, así que quedan fuera de la lista de archivos que se pueden tocar.
- **Por qué importa:**
  - El paso 3 de la Fase 5 no puede construir `jarvis-server:tuning` sin la variable de la etiqueta.
  - `docker compose build` en el worktree (línea 1389) vuelve a poner la etiqueta `jarvis-server:latest`, que es la de la imagen de producción. El siguiente `up` de producción correría el código del worktree, y eso rompe G6.
  - `docker compose ... config` (línea 1390) falla si no hay `.env` (`JARVIS_TOKEN` usa `:?`, línea 27) ni archivo de secretos.
- **Arreglo:**
  - Fase 0: `docker-compose.yml (Modificar)`, con las dos líneas exactas del diseño.
  - Fase 1:
    - `docker-compose.yml (Modificar)`, con los 5 cambios;
    - `docker-compose.tailscale.yml (Crear)`;
    - `.env.example (Modificar)`, con `JARVIS_HOME=/home/<usuario>`, una nota de que la ruta tiene que ser absoluta, y `TZ=UTC`.
  - Verificación: correr `config` con un `.env` de prueba.

**B2. Faltan la medición de la Fase 0 y el punto 3e.**
- **Plan:** 950-955 (una sola fila), 1221-1293 (no hay sección 3e) y 1400-1403.
- **Diseño:**
  - 399-405: tres corridas, el tiempo de cada fase separando la carga del proceso, y el pico de VRAM y de RAM.
  - 157-163: G2 usa la mediana de 3 corridas.
  - 583-589: 3e.
- **Código:**
  - `tools/eval_bench.py:60-63` (`RESULTS_HEADER`) y `:344-348` (la fila) no tienen columnas por fase ni de VRAM.
  - `tools/run_whisperx.py:683-688` solo da `whisper`, `align`, `diarize` y `total`, sin separar la carga.
  - `run_whisperx.py:389` corre Qwen3 en otro proceso, así que un `torch.cuda.max_memory_allocated` en el runner no ve su pico.
- **Por qué importa:**
  - Con una sola fila no se puede evaluar G2.
  - 3e no puede decidir si las dos fases caben en la GPU.
  - El README y `gpu_min_free_gb` dependen de esa cifra (diseño 904-906).
- **Arreglo:**
  - `eval_bench.py (Modificar)`: tres corridas y las columnas nuevas.
  - `run_whisperx.py (Modificar)`: separar la carga del proceso y medir el pico de cada fase.
  - `asr_qwen3.py (Modificar)`: escribir su propio pico en su línea `qwen3:`.
  - Una sección 3e con el mecanismo concreto: arrancar el ASR externo con `Popen`, diarizar en el runner mientras tanto, esperar y alinear. Usar `gpu_free_gb()` (`jarvis/remote/worker.py:30`) para decidir, y escribir su prueba.

**B3. La tabla de módulos de `jarvis/obsidian/` crea un import circular.**
- **Plan:** 1329-1339 y 1343-1347.
- **Código:**
  - `export_obsidian.py:224`: `_architecture_filename` llama a `_meeting_filename`.
  - `:852`: `_render_architecture_note` llama a `_meeting_filename`.
  - `:809`: `_render_meeting_note` llama a `_render_architecture_section`.
  - `SessionInputs` (`:111`) se queda en la fachada, pero las funciones que se mudan lo usan en sus anotaciones de tipo (`:202, 217, 270, 758, 823, 864`).
- **Por qué importa:**
  - `meeting.py` importaría a `architecture.py` y al revés, y eso da ImportError al cargar.
  - Si importan `SessionInputs` desde `export_obsidian`, el ciclo es con la fachada.
  - Si no lo importan, ruff da el error F821.
- **Arreglo:**
  - Mover `_meeting_filename` y `_architecture_filename` a `jarvis/obsidian/index.py`. Ese archivo ya tiene una lógica gemela (`index.py:148-154`, `190-192`, "Mirror of the title rendered into the meeting filename").
  - Importar `SessionInputs` dentro de `if TYPE_CHECKING:`, como hace `obsidian/paths.py:8-11`.
  - Escribir en el plan quién importa a quién: meeting → architecture, topic e index; daily → person y topic; project → topic.

**B4. El reparto de `main()` describe mal el `try/finally`, y se pueden perder grabaciones.**
- **Plan:** 1305-1314.
- **Código:**
  - En `cli.py:1951-1953`, el cuerpo del `try` son 2 líneas.
  - `1954-2306` es el `finally`. Ahí van `finalize` (2195), las métricas, `_maybe_notify` (2229), el `hand_off` al servidor (2242-2245), el resumen, el archivo de audio y `mark_recording_stop` (2305).
  - Con el segundo Ctrl+C, el handler (`1839-1844`) llama a `sys.exit(1)` dentro del bucle, y el `finally` cierra la sesión igualmente.
  - La recuperación (`1577-1585`) es un subcomando que sale antes de grabar. No forma parte de preparar la grabación.
- **Por qué importa:**
  - "El bucle de 356 líneas dentro del try" y "finish_recording es el cierre" describen las mismas líneas, así que quien implemente tiene que inventar dónde termina cada parte.
  - Si `finish_recording` no corre dentro de un `finally`, una salida forzada pierde la sesión y no la entrega al servidor.
- **Arreglo:**
  - `prepare_recording` = 1651-1950, `run_recording` = 1952-1953 y `finish_recording` = 1955-2306.
  - `main` hace `try: run_recording(state) finally: finish_recording(state)`.
  - Listar lo que pasa a `state`: las funciones internas `_status_line` (1720), `_on_dead_stream` (1802), `handler` (1839), `_on_bookmark` (1897) y `_audio_health_threads` (1911), y los diccionarios `state_stats` y `state`.

**B5. La Fase 1 deja fallando a su propio guardián.**
- **Plan:** 1015-1066, 1066 (`config.toml.proposed` no se toca), 1000-1007 y 1396.
- **Evidencia:**
  - `config.toml.proposed:14-22` trae nombres de personas y de la empresa en `proper_nouns`.
  - Este mismo documento escribe la ruta personal completa en la línea 971.
  - Las líneas 662 y 970 ponen como ejemplo nombres que también están en `tests/conftest.py`, `tests/remote/test_server.py` y `tools/names_check.py:7`. Son archivos que el propio plan marca como archivos con nombres reales.
  - En la lista no están `docs/designs/**`, ni `docs/adr/arquitectura-cliente-servidor.html` ni el `.json` (el diseño los incluye en 431-433).
- **Por qué importa:**
  - Al cerrar la Fase 1, `test_no_private_data.py` falla en la máquina del autor, y el hook pre-push bloquea el push.
  - En la Fase 6 también falla la comprobación de que el árbol es idéntico, porque el reemplazo cambia este documento.
  - La fase nunca queda estable.
- **Arreglo:** añadir esos archivos a la lista, borrar `config.toml.proposed` en la Fase 1 y poner marcadores en los ejemplos de este plan.

**B6. Afirmaciones falsas sobre el código actual.**
- **(a) 1106-1107, "un extra nuevo `dev`".** Ya existe en `pyproject.toml:46-49`, con las mismas versiones que `requirements-dev.txt:10-11`. Basta con borrar `requirements-dev.txt`.
- **(b) 1261-1262, "la misma interfaz que `asr_parakeet.py` (`--lang`)".** `asr_parakeet.py:15` y `33-37` no tienen `--lang`. El que lo tiene es `asr_qwen3.py:46-52`, que además acepta `--context-file`.
- **(c) 1325-1327, "2 líneas parchean `jarvis.cli`".** No hay ninguna.
  - `tests/test_cli_parser.py:9` solo importa `parse_args` y `resolve_config`.
  - Las 2 líneas con `patch` son `test_transcription_instrumentation.py:532` y `:565`, y parchean `jarvis.diarize_whisperx.subprocess`.
- **(d) 1148-1150, "solo `eval_bench.py` sube tres carpetas".** Hay otros 7 scripts que se mueven, usan `.parent.parent` e importan `jarvis`.
  - Son `compare_llm.py:40` y `:57`, `compare_models.py:33`, `eval_ami.py:47`, `eval_transcription.py:58`, `eval_voiceid_enrollment.py:54`, `eval_voiceid_loo.py:28` y `eval_voiceid_selection.py:43`.
  - `compare_llm.py:40` se vuelve a lanzar con `tools/.venv/bin/python`, que no existe.
  - Hoy funcionan gracias a la instalación editable (`.venv/.../__editable__.jarvis-0.5.0.pth`), y por eso las pruebas no lo detectan.
  - También hay que cambiar `tests/test_eval_bench.py:70`, que hace `sys.path.insert(0, "tools")`.
  - Arreglo: listar los 8 scripts, cada uno con `parents[2]`.

### Major

**M1. `tools/private_scan.py` (980-998) contradice el diseño (452-468) y deja huecos.**
- **Contradicciones:**
  - Distingue mayúsculas y el diseño dice que no. Por eso no ve el slug de una persona en `tools/eval_voiceid_enrollment.py:40` (`Person.slug`, `people.py:114`).
  - Deja fuera los workstreams y hubs, y la parte izquierda del archivo de reemplazos.
- **Lo que falta en la lista privada (973-976):**
  - las rutas personales;
  - el usuario de GitHub (`docs/CLIENTE-SERVIDOR.md:80,103` y `HANDOFF-MAC.md:54,119`);
  - el identificador de la app de macOS (`CLIENTE-SERVIDOR.md:126`);
  - los nombres de máquina;
  - las IP: usa un "prefijo de IP", pero hay cuatro IP distintas (`CLIENTE-SERVIDOR.md:39` y `ADR-001:24-26`).
- **Comportamiento sin definir:**
  - No dice qué hace si faltan las listas: saltarse en pytest o fallar en pre-push. `load_people()` devuelve `{}` sin avisar (`people.py:224-226`).
  - No tiene opciones para recibir las listas ni la raíz del repo, así que la prueba de 1006 no puede plantar una palabra para comprobar que la encuentra.
  - No dice cómo se instala el hook pre-push.
  - No incluye la comprobación de 966-967: que ningún nombre inventado esté en el catálogo.
- **Qué reutilizar:** `Person.names()` (`people.py:125`) y `default_people_path()` (`people.py:83`).

**M2. El formato del mapa y la orden para aplicarlo.**
- La línea 962 usa `literal==>`, pero el diseño (660) usa `regex:\bNombre\b==>`.
- Las líneas 977-978 dicen "una orden de un solo uso" sin darla.
- Hay que fijar el formato con `regex:`, y una orden concreta que reemplace igual sobre `git ls-files`.

**M3. La Fase 2 borra menos de lo que dice el diseño.**
- **Plan:** 1112-1120. **Diseño:** 488, 492 y 499.
- No se borran `requirements/cuda.in`, `cuda.lock` ni `whisperx.in`, que `requirements/README.md:12-14` marca como obsoletos.
- Tampoco se quitan sus menciones en `scripts/setup.sh:146-151` y `docker/Dockerfile.test-cpu:16`.
- No se borra el extra `server` (`pyproject.toml:34-45`).
- No se sube `requires-python` (`pyproject.toml:10`).

**M4. 3a no incluye el arreglo de la caché, y hay una trampa.**
- **Plan:** 1223-1231. **Diseño:** 539-543.
- El plan no toca `run_whisperx.py:155-159` y `:176-185`, ni `voiceid.py:430-438`.
- **La trampa:** `huggingface_hub/constants.py:165` lee `HF_HUB_OFFLINE` en el momento en que se importa.
  - `run_whisperx.py:424` llama a `_hf_cache_dir_for` antes de que `:439` y `:445` fijen `HF_HUB_OFFLINE=1`.
  - Si ahí se importa `huggingface_hub`, la política de no salir a la red se rompe sin avisar. El propio repo documenta este problema en `voiceid.py:556-560`.
- **Arreglo:**
  - En el runner, leer las variables de entorno sin importar la librería: `HF_HUB_CACHE`; si no está, `HF_HOME/hub`; si tampoco, `~/.cache/huggingface/hub`.
  - En `voiceid.py` sí sirve `HF_HUB_CACHE`.

**M5. 3b.**
- Falta el primer paso: probar un lote mayor (diseño 551).
- El cambio de `eval_bench.py` (1245-1249) sobra:
  - ya pasa al runner lo que va después de `--` (`eval_bench.py:479-483` y `369`);
  - ya lo guarda en `runner_args` (`388`).
- Falta dónde se engancha la prueba. La diarización está dentro de `main()` (`run_whisperx.py:646`), y las pruebas solo llaman a funciones auxiliares (`test_transcription_instrumentation.py:41`, `618`). Hay que nombrar la función que se saca de `main()`.

**M6. 3c.**
- **El runner no lo trata como necesita.** `run_external_asr` solo presta las librerías de CUDA a parakeet (`run_whisperx.py:377-380`), y solo la otra rama pasa `--lang` y el contexto (`381-388`). `qwen3-onnx` necesita las dos cosas, y el plan no dice cómo cambiar esa condición.
- **Las opciones de `--asr` están fijas.** Lo están en `run_whisperx.py:311` y en `eval_bench.py:499`.
- **La etiqueta.** Tiene que empezar por `qwen3-onnx`; si no, `eval_bench.py:379-380` aborta.
- **La salida de errores.** El script tiene que escribir en stderr con el prefijo `qwen3-onnx:` (`run_whisperx.py:391-393`).
- **La versión.** `onnx-asr` va sin versión fija; parakeet la fija en 0.13.0 (`asr_parakeet.py:13`).
- **Qué reutilizar.** La descarga a una carpeta propia de `asr_parakeet.py:42-48`.

**M7. 3d.**
- **La GPU sigue visible.** Falta vaciar `NVIDIA_VISIBLE_DEVICES` (diseño 574-575), y `Dockerfile.server:18` lo pone en `all`.
- **El "bloque CPU" choca con lo que ya existe:**
  - `tests/test_config_example_defaults.py:78` toma el primer valor de cada clave, y `:126-131` exige que el TOML sea válido.
  - `config.example.toml:350` ya tiene `[diarize.whisperx]` activo, así que repetir esa cabecera da un TOML no válido.
- **Arreglo.** Poner líneas comentadas dentro de cada tabla, después de los valores por defecto (`config.example.toml:36`, `375`, `403`). Decir también si se tocan `pyannote` y `voiceid`.

**M8. Fase 4, `cli.py`.**
- **Lo que hace `main()` y no tiene sitio:**
  - `--list-sources` (1477), `--setup-macos-audio` (1482) e `--init-config` (1535);
  - la comprobación de `--no-mic` y `--no-system` (1472), y la copia del estado del terminal (1462-1468);
  - unos 20 `handle_*` (1547-1649), que hoy terminan el programa ellos mismos (hay 29 `sys.exit(0)` en `jarvis/commands/`).

  Con todo eso, `main()` no puede quedar en 60 líneas.
- **`parse_args`:**
  - Las 5 áreas no cubren unas 30 opciones: `--recover-*`, `--list-sessions` y sus filtros, las de voz, `--config`, `--force`, `--no-confirm` y otras.
  - Las opciones están mezcladas (`cli.py:622-637`, `663-675`), así que con 5 funciones seguidas no se cumple "el mismo orden de hoy".
  - Hay que fijar `parse_args(argv=None)`, porque `test_cli_parser.py` la llama sin argumentos.

**M9. Fase 4, `export_obsidian.py`.**
- **`_update_index` va al sitio equivocado.** El plan lo pone en `ledger.py`, y el diseño (611) dice `index.py`.
- **La fachada no queda en 600 líneas.** Lo que se queda (`1-201` y `1790-2402`) ya son 814 líneas, sin contar las reexportaciones. Pasa de la guía de 800.
- **Hay que actualizar `__all__`.** Lo que se mude tiene que ir ahí. `:2368-2371` explica por qué: si no, `ruff --fix` lo borra.
- **La cuenta de archivos.** No son 18 los que importan: son 21 (7 en `jarvis/`, 12 pruebas y 2 en `tools/`).

**M10. Falta la prueba de salida idéntica.**
- El diseño la pide en 615-618, y el plan no tiene la orden, ni la lista de sesiones, ni el vault.
- Se puede reutilizar `--export-obsidian-all --vault` (`cli.py:341`, `349`).
- `export_obsidian.py` no escribe la fecha de exportación (no usa `datetime`), así que no hay que quitar ningún campo antes del `diff -r`.

**M11. Partes del diseño sin paso en el plan.**
- El audio de ejemplo y `examples/sample/ATTRIBUTION.md` (477-480).
- `SECURITY.md` (896-897).
- La línea de aviso de idioma y la traducción de identificadores en `docs/designs/` (526-528 y 679).
- La revocación de la clave: el diseño la hace ya en la Fase 0 (373-375), y el plan la deja para la Fase 6 (1381).
- La instalación del hook pre-push.

**M12. El orden de la Fase 6.**
- La traducción de identificadores (1377-1379) cambia el árbol antes de comprobar que es idéntico (diseño 682-688). Hay que comparar antes de traducir, o dejar esos archivos fuera de la comparación.
- `commit-map` da los SHA completos, y `results.tsv` guarda los cortos, de 7 caracteres (`eval_bench.py:340`). Hay que buscar por prefijo.

**M13. Órdenes de verificación inexactas.**
- Hace falta `eval_bench.py run --label ... --asr qwen3` (`486-499`). Por defecto usa `whisper`, y se compararía con una línea base de Qwen3.
- `names_check.py` necesita un archivo de nombres y las carpetas (`:10`), y el plan no los da.
- Falta `eval_voiceid_loo.py`, que da el 97/97 de G1.

**M14. `JARVIS_TERMINAL` en `jarvis-record-linux`.**
- **Plan:** 1072-1078. **Código:** `jarvis-record-linux:247-250`.
- El `--title` lleva espacios. Guardado en una sola variable y expandido sin comillas, se parte en 3 argumentos.
- **Arreglo:** guardar el valor por defecto como array de bash, y leer la variable de entorno con `read -ra`.

### Nit

- **N1. Los 9 avisos de ruff.**
  - `silver_reference.py` tiene probablemente 2 avisos B023: la lambda de `:135` usa `audio` de `:122` y `model` de `:130`. Ni `strict=` ni `--fix` los arreglan.
  - En los 5 `zip`, las listas tienen el mismo largo por cómo se construyen, así que basta con `strict=True` en todos.
- **N2. Quién usa `jarvis.cli`.** Lo usan `jarvis/__main__.py:28` (no `jarvis-cli` directamente) y `tools/doctor.py:183`.
- **N3. Cifras fijadas antes de medir.** "8 GB" (1181) e "i7-13700K" (1293). El diseño (904-906) dice que se usa lo medido. Hoy `settings.py:32-34` da un pico de unos 7,6 GB para Qwen3, y `gpu_min_free_gb` en 6,0.
- **N4. Secciones del README sin sitio.** Features, TL;DR, Structure, Client-server mode y Quality metrics (`README.md:736-807`).
- **N5. Rutas de los scripts movidos.** También aparecen en `config.example.toml:29,118,365` y en los textos de uso de los propios scripts.
- **N6. El modo por defecto.** El diseño usa `--tree` (452-464); el plan revisa por defecto.
- **N7. El orden alfabético.** Al mapa le falta la regla de conservarlo (`index.py:438` ordena por nombre).
- **N8. La regla de `CONTRIBUTING.md`.** Pedir que se corra `private_scan` no sirve a quien no tiene las listas.
- **N9. El número de serie de los auriculares.** Está en `jarvis-record-linux:114-115`, y el mapa no lo cubre.
- **N10. Una condición que nunca se da.** Solo la fachada llama a `resolve_paths` (`export_obsidian.py:1863`, `2131`, `2293`), así que la condición de 1350-1352 no pasa nunca.
- **N11. La plantilla de `configfile.py`.** `configfile.py`, que escribe la plantilla de `--init-config`, tiene su propia plantilla (alrededor de la línea 666), y no recibiría el bloque CPU.

### Lo que no pudo verificar

- **No ejecutó ruff ni pytest.** El reparto de los 9 avisos es una deducción. De las 483 pruebas solo contó 432 funciones `test_`, más las parametrizaciones.
- **Archivos fuera del repo que no leyó:**
  - `people.toml`, así que es probable, pero no está comprobado, que los nombres de B5 estén en el catálogo;
  - `~/.config/omarchy/*`;
  - el skill `organize-vault`;
  - los venvs de parakeet y de qwen3-onnx.
- **Cosas externas sin comprobar:**
  - el tipo de modelo `"speech-llm"` de onnx-asr y el modelo de OpenVoiceOS;
  - si gitleaks-action v2 necesita `GITHUB_TOKEN` en `pull_request`;
  - qué efecto tiene `autocast` en pyannote;
  - si la versión de Compose instalada admite `!reset`;
  - las licencias.
- **No ejecutó git.** No comprobó `b9d56b2`, `f428047` ni los 138 commits. Sí vio que `main` está en `536eb00`.
- **Una línea que no usó.** Una búsqueda devolvió de pasada una línea de `docs/designs/review/`.

No revisó la parte operativa de las Fases 5 y 6 (pasar cada máquina al repo nuevo) ni la parte de anarlog, que no entra en 936-1418.

**Según el revisor, el riesgo principal** es B1 junto con B4: tal como está escrito, el plan puede cambiar la imagen de producción y perder sesiones al cerrar una grabación.

--------------------------------------------------------------------------------

## Informe 3: Style (`egm-style`)

**Veredicto: REQUIERE CAMBIOS.** Hay 2 Blocker, 14 Major y 14 Nit en las líneas 936-1418. El revisor usó las líneas 1-935 solo para comprobar que el plan coincide con el diseño.

### Blocker

**B1. A la Fase 1 (957-1099) le faltan los cambios para instalar el servidor en otra máquina, así que no se pueden cumplir el CUJ 2 ni G5.**
- **Qué falta.** El diseño (434-451, 477-480, 896-897) pide cambios que el plan no tiene en ninguna parte:
  - `docker-compose.yml`: `env_file` con `required: false`, `TZ` con `UTC` por defecto, la carpeta de audio en `${JARVIS_HOME}/Jarvis_Audio`, y el socket de Tailscale fuera del archivo.
  - `docker-compose.tailscale.yml` (Crear).
  - El contenido de `.env.example`: `JARVIS_HOME` con una ruta absoluta, y `COMPOSE_FILE`.
  - `examples/sample/`, con `ATTRIBUTION.md`.
  - `SECURITY.md`.
  - Lo que el README tiene que pedir: el NVIDIA Container Toolkit, Compose 2.24, que sin Tailscale solo escucha en 127.0.0.1, y que `JARVIS_BIND=0.0.0.0` no se soporta.
- **Evidencia:** `docker-compose.yml` todavía fija estos valores en las líneas 25 (TZ), 32-33 (`env_file` obligatorio), 42 (audio) y 43 (socket).
- **Por qué importa:** la prueba de instalación limpia de la línea 1411 falla, y no hay audio de ejemplo para transcribir.
- **Arreglo:** añadir en la Fase 1 una entrada "(Modificar)" o "(Crear)" para cada uno de esos archivos.

**B2. A la Fase 0 (942-955) le faltan las piezas que necesitan el servidor de prueba y G2.**
- **(a) La etiqueta de la imagen y la carpeta de la cola.**
  - El diseño (379-383) hace que `docker-compose.yml` lea las dos de variables: `${JARVIS_IMAGE_TAG:-latest}` y `JARVIS_QUEUE_DIR`. El plan no lo incluye.
  - Hoy la línea 16 del compose fija `image: jarvis-server:latest`. Un `docker compose build` en el worktree (línea 1389) cambia la etiqueta de producción.
  - La copia de la etiqueta de la línea 948 no evita eso. Además da por hecho, sin comprobarlo, que la imagen que corre se construyó desde `536eb00`.
  - El paso 3 de la Fase 5 (624) construye `jarvis-server:tuning`, y eso necesita la variable.
- **(b) El número de filas del bench.** La línea 952 pide "una fila nueva". G2 (157-162) y la Fase 0 (399-402) piden tres corridas y la mediana. Con una sola fila no se puede aplicar la condición de G2 sobre la dispersión, que es la diferencia entre la corrida más rápida y la más lenta.
- **Por qué importa:** G6 promete que producción no cambia, y sin esto G2 no se puede evaluar.
- **Arreglo:**
  - Añadir "`docker-compose.yml` (Modificar)" en la Fase 0, con las dos variables.
  - Cambiar la línea 952 por "tres filas `536eb00`, con la cola en pausa".
  - Comprobar de qué commit es la imagen antes de etiquetarla.

### Major

**M1. Líneas 971-972: aparece el nombre de usuario real en `/home/...`.**
- **Qué está mal.** El resto del documento usa `/home/<usuario>` (96, 385, 444, 658).
- **Por qué importa:**
  - Es un dato personal según G5, y está en un documento que el diseño (430-433) deja en el repo público.
  - El propio mapa de la Fase 6 lo convertiría en "`/home/user` por `/home/user`", una frase sin sentido.
  - La lista privada del plan (974-975) no incluye rutas, así que el guardián tampoco lo detecta.
- **Arreglo:** escribir `/home/<usuario>`.

**M2. El mapa de reemplazos (961-978) contradice la Fase 6 del diseño.**
- **El formato.** El plan dice `literal==>reemplazo` (962). El diseño dice `regex:\bNombre\b==>Inventado` (659-660), justo para no cambiar trozos de otras palabras.
- **Cuándo se crea.** El diseño lo arma en la Fase 6, después de buscar las variantes (minúsculas, erratas y apodos; 661-664). El plan lo crea en la Fase 1 y no menciona esa búsqueda.
- **Cómo se aplica.** La línea 977 dice "una orden de un solo uso", sin nombrarla. Si la Fase 1 y la Fase 6 aplican el mapa con herramientas distintas, no se cumple que "los archivos y el historial quedan iguales" (964). Y la comprobación de que el árbol es idéntico (685-687) falla o esconde diferencias.
- **Arreglo:**
  - Fijar el formato con `regex:` y límites de palabra.
  - Nombrar la orden exacta de la Fase 1, que tiene que reemplazar igual que `--replace-text`.
  - Poner la búsqueda de variantes en la Fase 6 del plan.

**M3. El guardián `tools/private_scan.py` (980-1007) contradice el diseño (452-468).**
- **Mayúsculas.** El plan busca los nombres distinguiendo mayúsculas (987-989). El diseño dice "sin distinguir mayúsculas" (455), y la Fase 6 se preocupa justo por las minúsculas.
- **Fuentes.** El plan deja fuera los workstreams y hubs del vault, y la parte izquierda del archivo de reemplazos (456-462).
- **La lista privada (974-975).** Deja fuera las rutas, las IP completas, los nombres de máquina, el usuario de GitHub y el identificador de la app de macOS (416-417, 459-460).
- **Los modos.** El diseño define `--tree` (453, 464). El plan lo deja como comportamiento por defecto, sin opción.
- **El hook `pre-push`.** Falta, y también falta que falle si no están las listas (465-467). La línea 996 solo dice que sale con 1 si encuentra algo.
- **"La línea" (993).** Si quiere decir el contenido de la línea, imprime la palabra encontrada. Eso va contra el motivo del punto: que la salida se pueda pegar en un issue.
- **"Ninguna de las dos listas" (1004).** No queda claro qué pasa si solo falta una.
- **Arreglo:**
  - Alinear el plan con el diseño en cada punto.
  - Escribir "el número de línea".
  - Añadir "`.git/hooks/pre-push` o un script de instalación (Crear)".
  - Definir qué pasa cuando solo está una de las dos listas.

**M4. Línea 1381: el plan revoca la clave en la Fase 6.**
- **Qué está mal.** El diseño la revoca ya, en la Fase 0 (373-375), y en la Fase 6 solo comprueba que sigue rechazada (654).
- **Por qué importa.** Si se espera, la clave sigue activa durante todo el trabajo.
- **Arreglo.** Pasar la revocación y la comprobación del 401 a "Fase 0 / Fuera del repo". En la Fase 6, dejar solo la comprobación.

**M5. Las dependencias de la Fase 2 (1103-1129) contradicen la tabla del diseño (484-494).**
- **El extra `dev`.** El plan dice "Un extra nuevo, `dev`" (1106) y "lo de `requirements-dev.txt` pasa al extra `dev`" (1116). El diseño dice que `dev` ya existe y que pytest y ruff "ya están" (488, 494).
- **Lo que falta:**
  - Borrar el extra `server`.
  - Poner `requires-python >=3.13` (499).
  - Borrar `requirements/cuda.in`, `cuda.lock` y `whisperx.in`, y quitar sus menciones en `scripts/setup.sh` y `docker/Dockerfile.test-cpu` (492).
- **La fuente del cliente.** La línea 1110 dice "única fuente de dependencias del cliente". Pero el diseño (491) mantiene `requirements/client.in` para instalar el cliente.
- **Arreglo.** Corregir el texto y añadir las entradas que faltan. Decidir si `client.in` se queda, y decirlo igual en el diseño y en el plan.

**M6. Línea 1128: la regla de CONTRIBUTING dice "docs and comments in English".**
- **Qué está mal.** Contradice D3 (324-326) y el texto de la regla en el diseño (529-531), según el cual los documentos de diseño pueden ir en español.
- **Arreglo.** Copiar la regla del diseño: "README, user docs, code and comments in English; design records may be in Spanish".

**M7. Falta `docs/designs/` en tres sitios.**
- **En la lista del mapa (1051-1065).** Faltan `docs/designs/*.md`, `docs/designs/review/*`, y `docs/adr/arquitectura-cliente-servidor.html` y `.json` (diseño, 430-433).
- **En la línea de aviso de idioma (1215-1219).** Falta `docs/designs/`, que el diseño incluye (526-528).
- **En la traducción de identificadores de commit (1377-1379).** Falta `docs/designs/` (679-680), y también la regla de quitar y volver a poner `-dirty` (680-681).
- **Arreglo:** añadir lo que falta en los tres sitios.

**M8. La Fase 3 (1221-1293) deja fuera partes del diseño.**
- **3a.** El arreglo de la caché (540-543) no tiene entrada. `tools/run_whisperx.py` construye `Path.home()/".cache"/"huggingface"` a mano en las líneas 157 y 179, y `jarvis/voiceid.py` también.
- **3b.** Falta el paso del lote mayor, que el diseño prueba antes de la media precisión (551).
- **3e.** Falta entero (583-589), aunque es el mayor ahorro posible: unos 37 s de 96. También falta la medición por fase de la Fase 0, de la que depende 3e (402-404): la carga frente al proceso, y el pico de VRAM y de RAM.
- **`docker-compose.cpu.yml` (1277).** Falta vaciar `NVIDIA_VISIBLE_DEVICES` (575). Sin eso, no está garantizado el criterio de la Fase 5 "el log muestra que corrió en CPU".
- **Cómo se mide 3a.** El plan dice "con un `HF_HOME` vacío" (1227-1228 y 1412). El diseño dice "un HOME vacío" (544-546), para contar también la caché de torch, donde se descarga wav2vec2 (`TORCH_HOME`, línea 30 del compose). Con solo `HF_HOME` vacío, la medida sale menor de lo real.
- **Arreglo:** añadir una entrada para cada punto, y cambiar a "HOME vacío".

**M9. Líneas 1261-1262: la interfaz de 3c es falsa, y faltan cambios en el runner.**
- **La interfaz:**
  - `tools/asr_parakeet.py` acepta `wav out --device` (líneas 34-36) y no tiene `--lang`.
  - El runner pasa `--lang` y `--context-file` a todo ASR que no sea parakeet (`run_whisperx.py:377-388`).
  - Un script "con la interfaz de Parakeet" fallaría al recibir esas opciones.
- **Lo que falta en el plan:**
  - Añadir `qwen3-onnx` a las opciones de `--asr` (`choices`, línea 311).
  - Cambiar la condición `args.asr == "parakeet"`, que es la que presta las librerías de CUDA (377).
- **Arreglo:** escribir la interfaz real (`IN.wav OUT.json --device --lang [--context-file]`) y listar los dos cambios de `run_whisperx.py`.

**M10. Línea 1181: "GPU NVIDIA con 8 GB de VRAM libres" es una cifra adelantada.**
- **Qué está mal.** El diseño (904-906) dice que el README usa la cifra que mida la Fase 0, y que hoy solo se conoce el pico de Qwen3, unos 7,6 GB. Es un caso CALIBRATE.
- **Arreglo:** escribir "la VRAM que mida la Fase 0".

**M11. Fase 4, `cli.py` (1297-1327): las cifras no coinciden con el código.**
- **Cómo es `main()` hoy** (`jarvis/cli.py:1452-2306`):
  - De la línea 1472 a la 1660 despacha unos 28 modos que terminan antes de grabar.
  - Preparar la grabación va de la 1662 a la 1950: unas 290 líneas, no 420.
  - El `try` de la línea 1951 contiene un bucle de 2 líneas (1952-1953). El `finally` (1954-2306) es el cierre: transcribir, exportar, resumir, archivar y avisar.
- **Qué significa para el plan:**
  - `run_recording`, descrito como "el bucle de 356 líneas" (1311), en realidad describe el cierre.
  - `finish_recording` (1312) repite ese mismo cierre.
  - "Hace tres cosas" (1319-1321) deja fuera unos 25 modos: `--list-sources`, `--setup-macos-audio`, `--init-config`, sesiones, personas, voces, `--re-finalize`, `--summarize`, `--run-skill`, `--label-speakers`, `--llm-smoke` y otros.
  - Los grupos de `cli_args.py` (1300-1301) no tienen sitio para esas opciones.
- **Arreglo:**
  - Citar rangos de líneas.
  - Asignar el `finally` a `finish_recording`.
  - Decir adónde va cada modo y en qué grupo de argumentos.

**M12. Fase 4, `export_obsidian.py` (1329-1354).**
- **El tamaño de la fachada.** "Unas 600" (1353) no es cierto. Lo que se queda son las líneas 1-198 y 1786-2402: unas 815 líneas, sin contar las reexportaciones de los 41 nombres que se mudan. Eso pasa de la guía de 800 líneas de G4. Es un caso CALIBRATE.
- **`_update_index`.** El plan lo lleva a `ledger.py` (1339). El diseño lo lleva a `index.py` (611), y `jarvis/obsidian/index.py` ya existe.
- **Los archivos que importan el módulo.** El plan dice "los otros 18 archivos y las pruebas" (1348), y el diseño, "unos 20 contando las pruebas" (613-614). Una búsqueda da 21: 9 de código y 12 de pruebas.
- **Arreglo:** dar la cifra medida, llevar `_update_index` a `index.py` y escribir "21 archivos (9 de código, 12 de pruebas)".

**M13. El plan de verificación (1386-1412) resume mal los criterios.**
- **G2.** Las líneas 1400-1403 dejan solo "ahorrar al menos el 5 %" frente a "la fila", en singular. Se pierden las tres corridas, la mediana, la condición de la dispersión y la cola en pausa (157-162).
- **Comprobaciones que faltan:**
  - las voces: `eval_voiceid_loo.py` da 97/97 (155-156);
  - la salida idéntica, con `diff -r` (615-618);
  - el árbol idéntico después de filter-repo (685-687);
  - los criterios del modo CPU: el 20 % y el log (635-638);
  - la instalación con un usuario de Linux nuevo (639-645).
- **Arreglo:** remitir a G1, a G2 y a los pasos de la Fase 5, en vez de resumirlos, y añadir las comprobaciones que faltan.

**M14. Las operaciones de las Fases 5 y 6 (1367-1384) están incompletas.**
- **Fase 5.** Falta la copia a `~/jarvis-backup-<fecha>/` antes de mezclar (646-648), que es lo que protege de perder datos. También faltan parar el servidor de prueba y reconstruir producción.
- **Fase 6.** Faltan:
  - el paso de cada máquina: clonar, copiar el `.env`, volver a enlazar `jarvis-record`, reinstalar el agente y hacer una grabación de prueba (694-705);
  - `--replace-message`;
  - la revisión de nombres de archivo con `--path-rename`.
- **El borrado de los worktrees (1383-1384).** El plan los borra sin esperar a la grabación de prueba, que es lo que la tabla de riesgos (883) da como protección.
- **Arreglo:** listar esas operaciones en el apartado "Fuera del repo" de cada fase.

### Nit

- **N1 — Línea 1076, "en tu máquina".** Está en segunda persona, en un documento que dice "el autor". Escribir "en la máquina del autor".
- **N2 — Línea 1373, "la memoria del proyecto".** Un lector nuevo no sabe qué es. Definirla o quitar la frase (DROP).
- **N3 — Línea 1379, "Se traducen con commit-map".** Se confunde con la traducción al inglés de la Fase 2. Escribir "Se sustituyen".
- **N4 — Línea 1163, "Los docs de `docs/adr/` no se tocan".** Contradice las líneas 1060-1064, 1215 y 1377, que sí los tocan. Escribir "sus referencias a rutas viejas no se cambian".
- **N5 — Línea 1217.** "Historical design record" no describe los informes de `review/`. Usar un texto que sirva para los dos tipos de documento.
- **N6 — Líneas 1012-1013, "no tiene licencia válida" (CALIBRATE).** Escribir "GitHub no detecta la licencia, y falta el texto MIT que la licencia exige incluir".
- **N7 — Líneas 1019-1021 (CALIBRATE).** "Está comprobado" no dice cómo se comprobó. "Las pruebas lo confirman" habla en presente de algo que todavía no se ha corrido. Nombrar el método y escribir "las pruebas tienen que seguir pasando".
- **N8 — Líneas 1118-1119.** Las dos frases dicen lo mismo. Dejar solo "Sus 31 claves ya están en `config.example.toml`".
- **N9 — Líneas 1136-1140, el aviso de ruff.** `tools/run_whisperx.py` no tiene ninguna llamada a `zip()`; su aviso está en los imports de `run_external_asr` (356-360). Dar el código de la regla en cada archivo.
- **N10 — Líneas 1114-1117.** `uv.lock` es un archivo de bloqueo, no una "lista suelta".
- **N11 — Línea 1097.** `fetch-depth: 0` es una opción de `actions/checkout`, no de la action de gitleaks. Decirlo así.
- **N12 — Línea 1302, `parse_args(argv)`.** Hoy la función es `parse_args()` (`cli.py:102`), y las pruebas la llaman sin argumentos (`tests/test_cli_parser.py:16`). Escribir `parse_args(argv=None)`.
- **N13 — Líneas 1325-1327, las "2 líneas" que parchean `jarvis.cli` (CALIBRATE).** No aparecen en `tests/`. Lo único que cita `jarvis.cli` es el import de `test_cli_parser.py:9`. Citar las dos líneas o quitar el punto.
- **N14 — Datos sin su motivo o su contexto.**
  - **Línea 1269.** Falta el motivo de `onnxruntime-gpu` 1.23.2. `PLAN-mejoras-anarlog.md:158` lo da: esa versión usa CUDA 12, y la 1.32 caía a CPU.
  - **Línea 1293.** "24 hilos" no cuadra con "los núcleos" del diseño (570-571). Dar los dos datos.
  - **Líneas 954-955 (CALIBRATE).** "La fila de 306 s tiene ruido" no cita la prueba. La prueba es que Qwen3 tardó 24,7 s en los dos casos (`PLAN-mejoras-anarlog.md:128`).
  - **Línea 1286.** "El runner ya usa int8 en CPU" no es exacto: `int8` es el valor por defecto para cualquier dispositivo (`run_whisperx.py:285`). Mejor fijar `compute_type` en el bloque de CPU.
  - **Líneas 1238-1239.** El autocast envuelve todo el pipeline de pyannote, y el diseño solo habla de los embeddings. Decir cuál de las dos cosas se hace.
  - **Línea 970.** El ejemplo de errata puede ser un nombre real. Usar uno inventado, como en la línea 662.
  - **Líneas 965-969.** Las reglas mezclan "nombre" y "persona" ("nunca se repite" frente a personas que comparten nombre de pila). Decir que el mapa va por nombre.
  - **Línea 1406.** La lista de "toda lógica nueva" olvida el valor por defecto de `JARVIS_TERMINAL` y `asr_qwen3_onnx.py`.
  - **Líneas 1168-1169.** El CUJ 4 no habla de `tools/`.
  - **Encabezados.** El de la 944 dice "(operaciones)", y el de la 959 no.
  - **Línea 1075.** `--title=…` deja la orden a medias.
  - **Líneas 1414-1418.** El pie que menciona "EGM" no se explica, y el documento va a ser público.

### Lo que no revisó

- **No ejecutó nada:** ni pytest, ni ruff, ni git. Por eso no verificó:
  - las 483 pruebas, las 2.670 líneas del README, las ~900 líneas de diarización y las 31 claves de `config.toml.proposed`;
  - que la lista de archivos con datos personales (1015-1065) esté completa, porque el catálogo está fuera del repo.
- **No leyó** `pyproject.toml`, `eval_bench.py`, `jarvis/voiceid.py`, `config.toml.proposed` ni los scripts de `tools/` que se mueven. Por eso no sabe:
  - si `eval_bench.py` encuentra el runner por una ruta relativa, y si eso se rompe al moverlo;
  - si los `eval_voiceid_*` se importan entre sí;
  - si `eval_bench.py` acepta `--device cpu`.
- **No verificó afirmaciones sobre herramientas externas:** el nombre de modelo `"speech-llm"` de `onnx_asr`, la licencia de gitleaks-action para cuentas personales, ni que `!reset` y `required: false` necesiten Compose 2.24.
- **Deja para otro revisor un tema técnico:** el riesgo de import circular con `SessionInputs`, que se queda en la fachada mientras los módulos nuevos lo reciben como parámetro.
