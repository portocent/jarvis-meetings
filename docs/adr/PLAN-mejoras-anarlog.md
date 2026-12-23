> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Plan de mejora: Jarvis mejor que anarlog

**Versión 2 — borrador para validar.** Fecha: 2026-12-21.
**Cuándo:** empieza el 2026-12-21 en la rama `docs/plan-mejoras-anarlog`. Nada de esta rama entra en `feat/client-server` antes de la congelación del 2026-12-23.
**Referencia:** [fastrepl/anarlog](https://github.com/fastrepl/anarlog) en el commit [`23bc869`](https://github.com/fastrepl/anarlog/tree/23bc8691af9f145c2e854f931a58cf03a139f086). Todos los enlaces `anarlog:` de abajo apuntan a ese commit.

## 1. Objetivo

anarlog (antes Hyprnote) es una app de escritorio en Rust que toma notas de reuniones sin bot: graba el audio del equipo, transcribe, separa hablantes y resume con un LLM. Hace lo mismo que Jarvis, con otro reparto: anarlog lo hace todo en el portátil; Jarvis graba en el portátil y procesa en la GPU de casa.

**Objetivo:** que Jarvis tenga lo mejor de los dos y acabe **midiendo mejor que anarlog**. No tomamos su código (Rust): tomamos sus ideas de diseño y su método de medida, y lo medimos a él con nuestro banco.

### 1.1 Qué significa "mejor que anarlog"

Nos comparamos con lo que anarlog hace **en local**. No con su nube (Soniox, Deepgram, pyannoteAI), porque Jarvis no va a usar la nube.

**Calidad, medida con los mismos datos (fase 0):**

| Métrica | Jarvis gana si… | Rival de anarlog | Cómo se mide a anarlog |
|---|---|---|---|
| WER (palabras mal transcritas) | Igual o menor que el mejor modelo local de anarlog | `large-v3-turbo` cuantizado a 8 bits (whisper.cpp) y Parakeet TDT 0.6B v3 | Mismo fichero `ggml-large-v3-turbo-q8_0.bin` con whisper.cpp. Parakeet con los mismos pesos en NeMo (anarlog lo usa en CoreML INT8, así que no es idéntico). |
| DER (tiempo con el hablante equivocado) | Menor, en AMI test y VoxConverse test, con su misma tolerancia de 0,25 s | Su diarizador `pyannote-local` | Su propio binario: `cargo run --release -p pyannote-local --features eval --bin diarization-eval` |
| WDER (palabras con el hablante equivocado) | Menor que el Jarvis actual | anarlog no publica WDER | No se compara |
| Reconocer voces | Más etiquetas automáticas correctas, sin más errores | Su regla: margen + uno por persona + eliminación | Simulando su regla sobre las huellas de Jarvis (`tools/eval_voiceid_loo.py`) |

No he encontrado cifras de DER ni de WER de anarlog en su repo (su `results.tsv` no está publicado), así que hay que medirlo.

**Funciones:** Jarvis tiene cada función de anarlog que importa para tu uso, o una decisión escrita de por qué no.

| Función de anarlog | Jarvis hoy | Plan |
|---|---|---|
| Graba sin bot el audio del equipo | Sí | — |
| Transcripción y diarización locales | Sí, en la GPU de casa | Fase 2 |
| Hablante por palabra | Sí | Medirlo (fase 0) |
| Huellas de voz | Sí, sin margen | 1.3 |
| Tus notas guían el resumen | Bookmarks, nadie los usa | 1.1 |
| Plantillas de resumen por tipo de reunión o carpeta | Un solo prompt | 1.5 |
| Importar una grabación cualquiera | Solo lo que sube el cliente Jarvis | 1.4 |
| Corregir la transcripción con un LLM | No | 3.1 |
| Detectar que empieza una reunión | No (§3.11) | 3.2 |
| Nombrar hablantes con lo que muestra la app de la reunión (participantes y quién habla) | No. voiceid nombra el 83 % de los hablantes con 1 min o más; 96 de 212 sesiones necesitaron etiquetas a mano | 3.5 |
| Avisar cuando la reunión termina (el micrófono se libera) | No | Descartado tras medir (2026-12-22): de 27 sesiones con audio, ninguna siguió grabando más de 1 min después de la última palabra |
| Guardar el audio comprimido | Sí: archivo en Opus a 32 kb/s (`audio_archive_dir`) | — |
| Evaluar las plantillas de resumen (`crates/template-eval`) | No | Fuera: solo comprueba la forma de la salida (títulos, una línea, número de palabras), no si el resumen es fiel |
| Asistentes del calendario | No | 3.3 |
| Transcripción en vivo | No: el cliente solo graba | 3.4, si la quieres |
| Preguntar sobre reuniones (chat, CLI, MCP) | Skill `vault` sobre Obsidian | Cubierto |
| Resumen del día | Agente `morning-brief` sobre el vault | Cubierto |
| App móvil y de reloj | Panel web desde el iPhone | 1.4 cubre lo esencial |
| Nube, sincronización, compartir | No | Fuera: todo en casa, Syncthing se queda |
| Cancelación de eco | No | Fuera: decisión del 2026-12-07 |

### 1.2 Lo que Jarvis ya tiene y hay que conservar

- **Una GPU de sobremesa.** Modelos grandes sin cargar el portátil ni su batería.
- **Una cola que nunca pierde grabaciones**, y un panel para relanzar cualquier paso.
- **El vault de Obsidian:** hubs de proyecto, workstreams, registro de decisiones.
- **Evaluaciones propias de voiceid** sobre tus sesiones etiquetadas.

## 2. Restricciones que este plan respeta

- **Hablante por palabra.** No se aceptará ningún cambio que lo pierda. WhisperX no diariza: cruza tres modelos (Whisper da el texto, wav2vec2 da el tiempo de cada palabra, pyannote dice quién habla). Lo que hay que conservar es el cruce (`tools/run_whisperx.py:564`), no Whisper.
- **Todo se procesa en casa.** Nada de transcripción ni diarización en la nube.
- **Python.** No se reescribe nada en Rust.
- **Decisiones del 2026-12-07 siguen en pie:** Syncthing en ambos sentidos, sin cancelación de eco, sin purga automática de la papelera.
- **El contrato JSON de `tools/run_whisperx.py` no cambia.** El resto de Jarvis no debe enterarse de qué modelo transcribió.
- **Ningún modelo se adopta sin medirlo** con el banco de la fase 0.

## 3. Fases

### Fase 0 — Banco de medida (bloquea las fases 2 y 3)

Hoy no se puede medir el hablante por palabra: `tools/eval_ami.py` da WER sobre frases sueltas de AMI, sin reuniones completas ni hablantes, y `tools/eval_transcription.py` solo da WER con una transcripción hecha a mano, y no existe ninguna.

Tres métricas:
- **WER:** palabras mal transcritas.
- **DER:** tiempo con el hablante equivocado.
- **WDER:** palabras con el hablante equivocado. Es la que mide lo que te importa: el hablante por palabra.

**Datos públicos, sin transcribir nada a mano:**

| Conjunto | Qué trae | Qué mide | Licencia |
|---|---|---|---|
| `diarizers-community/ami` y `diarizers-community/voxconverse` (los que usa anarlog en `anarlog:crates/pyannote-local/eval/fetch_datasets.py`) | Reunión completa + quién habla y cuándo. **Sin texto.** | Solo DER | CC BY 4.0 |
| `edinburghcstr/ami` (el que ya usa `tools/eval_ami.py`) | Cada frase con su texto, hablante, inicio y fin, grabada con el casco de quien habla. 16 reuniones de prueba y 18 de validación. | WER, DER y WDER, si se reconstruye la reunión (abajo) | CC BY 4.0 |

**Reconstruir la reunión desde `edinburghcstr/ami`.** Cada frase se coloca en su instante dentro de una pista por persona. Eso da:
- la reunión completa, con texto y hablante de referencia en cada frase;
- una sola pista `others` con todas las personas, que pasa por la cadena real de Jarvis (`tools/run_whisperx.py` y `_segments_from_payload`). No se simula el `mic`: no se diariza, y con todas las voces en `others` la diarización lo tiene más difícil.

Límite: entre frases de una misma pista queda silencio puro, sin ruido ni voces de fondo, así que las cifras saldrán algo optimistas. Sirven para comparar modelos entre sí, no como cifra absoluta. Algunas reuniones quedan partidas entre dos ficheros del conjunto (IB4010 en validación); la pista y la referencia salen de las mismas frases, así que la medida sigue siendo coherente.

**Lo que los datos públicos no cubren:**

| Hueco | Cómo se cubre |
|---|---|
| Nombres de tus compañeros | `tools/eval_transcription.py` ya mide variantes de nombres sobre tus sesiones, sin referencia |
| Español e inglés mezclados | AMI y VoxConverse son en inglés. Opcional: 1 trozo de 10 min de una reunión tuya, corrigiendo un borrador de Jarvis en vez de transcribir desde cero |
| Tu canal (Acme Meet, casco Jabra) | No se cubre. Se acepta |
| Reconocimiento de voces | `tools/eval_voiceid_loo.py` ya usa tus sesiones etiquetadas |

CallHome tiene español, pero queda fuera: acceso restringido y licencia solo para investigación.

| # | Tarea | Detalle |
|---|---|---|
| 0.1 | Reconstruir AMI | ✅ `tools/eval_bench.py prepare`. Escribe la pista `others.wav` y la referencia (texto + hablante por frase) en `~/.cache/jarvis-bench/`. |
| 0.2 | Tres métricas en una orden | ✅ `tools/eval_bench.py run`: WER, DER (`pyannote.metrics`, misma definición que anarlog) y WDER; cada medida es una fila de `docs/bench/results.tsv`. WER ya existe (`word_error_rate` en `tools/eval_transcription.py`). Faltan DER y WDER. |
| 0.3 | Guardar las palabras | ✅ Hecho (§9.1 del roadmap). Cada segmento guarda `words[]` (`{word, start, end}`) en el JSON de la sesión, y los dos cargadores lo leen, así que rediarizar no lo pierde. Una reunión de 49 min pasa de 0,20 a unos 0,53 MB. |
| 0.4 | Regla de trinquete | Copiada de `anarlog:crates/pyannote-local/eval/PROGRAM.md`. Para ajustar: AMI validación + VoxConverse dev. Para la prueba final: AMI test + VoxConverse test (+ tu trozo, si lo haces). Un cambio cada vez; se queda solo si mejora una métrica sin empeorar las otras; la prueba final no se mira hasta el final; cada medida va a `results.tsv` (commit, cambio, WER, DER, WDER, velocidad). |

| 0.5 | Medir a anarlog | ✅ En parte. Su diarizador (`diarization-eval`, compilado de su repo) y su Whisper local (`large-v3-turbo`, en fp16 con faster-whisper, no su q8 de whisper.cpp). Falta Parakeet TDT v3, que llega con la fase 2. |

**Hecho cuando:** una orden imprime WER, DER y WDER del Jarvis actual sobre AMI validación, y `results.tsv` tiene una fila con las cifras de anarlog. Esa es la marca a batir.

**Marcador (2026-12-21, AMI validación, 4 reuniones, 108 min, 17.789 palabras):**

| Sistema | WER | WER en palabras con contenido | DER | WDER | Velocidad |
|---|---|---|---|---|---|
| **Jarvis: Qwen3-ASR 1.7B + wav2vec2 + `community-1` (por defecto desde el 2026-12-21)** | **18,3 %** | **19,3 %** | **13,5 %** | 10,0 % | 22,9× |
| Jarvis antes: `large-v3` + wav2vec2 + `community-1` | 23,4 % | — | **13,5 %** | 10,2 % | 24,6× (GPU, todo el proceso) |
| anarlog: diarizador `pyannote-local` (sobre las palabras de Jarvis) | — | — | 15,4 % | 10,5 % | 7,9× (CPU, solo diarizar) |
| anarlog: Whisper `large-v3-turbo` (con la diarización de Jarvis) | 23,2 % | 20,6 % | 13,5 % | 10,4 % | 29,4× |
| anarlog: Parakeet TDT 0.6B v3 (su ASR del Mac) + alineado y diarización de Jarvis | 20,3 % | 20,8 % | 13,5 % | **9,9 %** | 26,8× (cargando el modelo en cada reunión) |

- Mi evaluador reproduce el DER de anarlog al cuarto decimal sobre los mismos ficheros: los dos miden igual.
- Diarización: gana Jarvis (DER 1,9 puntos menos; WDER 0,3 menos).
- Transcripción: empate. 0,2 puntos de WER son unas 30 palabras; `turbo` es un 20 % más rápido. `large-v3` no es mejor que `turbo` en estos datos.
- **Matiz (2026-12-21): de dónde sale la ventaja de Parakeet.** Toda viene de palabras que Whisper omite: 630 menos, entre ellas 197 repeticiones («the the»), «yeah», «like», «you know» y palabras gramaticales. Parakeet cambia algo más palabras por otras (+78) y se inventa algunas más (+45). Unos 0,5 puntos eran un sesgo del bench: Whisper escribe cifras y la normalización las borra. **Contando solo las palabras con contenido, empatan: turbo 20,6 %, Parakeet 20,9 %.** Parakeet transcribe más literal y atribuye algo mejor quién dijo cada palabra (WDER 9,9 % frente a 10,4 %), pero no entiende mejor lo que se dijo. En tus sesiones el proceso completo tarda alrededor de un 40 % más (88 s frente a 62 s en una de 38 min).
- **Referencia de plata con Gemini: no sirve** (`tools/silver_reference.py`, validada en AMI). Contra la transcripción humana, gemini-pro-latest saca 16,8 %, gemini-transcribe-1 16,9 % y gemini-3.5-transcribe 18,8 %: apenas mejor que Parakeet (19,9 % con los mismos trozos). Además invierte el orden: contra cualquiera de los tres, turbo parece mejor que Parakeet, porque Gemini también limpia el habla como Whisper. No se usó con tus reuniones.
- Fase 2.1 (2026-12-21): Parakeet en lugar de Whisper baja el WER de 23,2 % a **20,3 %** (12 % relativo) y el WDER de 10,4 % a 9,9 %, con el hablante por palabra intacto. El ASR solo tarda ~70 s para 108 min en la GPU. Falta medirlo en español antes de adoptarlo: AMI es inglés.
- **Qwen3-ASR 1.7B (2026-12-21), el primero que entiende mejor y no solo transcribe más literal.** WER 18,3 % (21 % menos errores que turbo). En palabras con contenido, 19,3 % frente a 20,6 % (turbo) y 20,8 % (Parakeet), y gana en las 4 reuniones. En tus sesiones recupera frases enteras que Whisper se salta. Qwen3 acepta contexto en texto libre y Jarvis le pasa el catálogo de personas. En tus 3 sesiones escribe 40 nombres de personas presentes, frente a 33 de turbo y 30 de Qwen3 sin contexto (`tools/names_check.py`): «Sarita» con la grafía del catálogo, Gonzalo, Benny, Cody. «Kelli» sigue saliendo «Carrie»/«Kelly» en los tres. Coste: tarda un 60 % más en tus sesiones (97 s frente a 62 s en una de 39 min) y usa unos 7 GB de VRAM con contexto; si se queda sin memoria, parte el lote a la mitad. La imagen del servidor pasa de 14 a 24 GB (su venv trae su propio torch). Vuelve a Whisper solo si falta el venv, falla o el idioma no es de sus 11 (es y en lo son). Falta medirlo en español.
- **Tamaño (2026-12-21).** Qwen3-ASR pasó al venv principal: pide `transformers 4.57.6`, la misma que WhisperX, así que su segundo torch (6,8 GB) sobraba. Parakeet salió de la imagen. La imagen del servidor bajó de 24,3 a **13,5 GB**, sin cambiar la calidad (WER 18,25 %, palabras con contenido 19,23 %, WDER 10,1 %) ni la velocidad (24,7 s de Qwen3 por reunión en los dos casos). El venv principal crece 0,28 GB. Rust no compensa: Python solo carga librerías unos 5 s de los ~96 s de una reunión de 39 min; el resto es GPU.
- El bench mide ahora también el WER en palabras con contenido (columna `cWER` de `results.tsv`): sin cifras, palabras gramaticales ni muletillas. `eval_bench.py score --hyp-name X` vuelve a puntuar una salida guardada sin transcribir.
- Hallazgo de paso: con `batch_size=16`, una reunión de 33 min agotó la memoria de la GPU y el reintento fallaba siempre. Corregido en `tools/run_whisperx.py` (commit `493c27f`). Ese fallo también está en `feat/client-server`.

**Prueba final (2026-12-22, AMI test, 13 de sus 16 reuniones, 415 min, 4 shards).** Es la primera vez que se mira el conjunto de prueba. Las otras 3 reuniones (EN2002c, ES2004c, IS1009d) cruzan de un shard al siguiente, y el bench las salta. Se puntúa todo junto con `eval_bench.py score --split test --shard -1`.

| Sistema | WER | cWER | DER | WDER | WDER en las palabras que aciertan todos | Velocidad |
|---|---|---|---|---|---|---|
| **Jarvis por defecto: Qwen3-ASR 1.7B + wav2vec2 + `community-1`** | **21,1 %** | **20,9 %** | **15,7 %** | 10,9 % | **7,41 %** | 24,2× (GPU, todo el proceso) |
| anarlog: Whisper `large-v3-turbo` (con la diarización de Jarvis) | 25,0 % | 21,7 % | 15,7 % | 10,6 % | 7,50 % | 33,6× |
| anarlog: Parakeet TDT 0.6B v3 (con la alineación y diarización de Jarvis) | 22,8 % | 22,0 % | 15,7 % | 10,4 % | 7,54 % | 26,1× |
| anarlog: diarizador `pyannote-local` (sobre las palabras de Jarvis) | — | — | 17,2 % | 11,1 % | — | 8,0× (CPU, solo diarizar) |

- **WER: gana Jarvis.** 21,1 % frente a 22,8 % del mejor modelo local de anarlog (Parakeet): un 8 % menos de errores. En palabras con contenido, 20,9 % frente a 21,7 % (turbo).
- **DER: gana Jarvis.** 15,7 % frente a 17,2 %, 1,6 puntos menos, como en validación (1,9).
- **WDER: empate.** El WDER crudo de Jarvis es el más alto de los tres ASR, pero es un efecto de selección. El WDER solo cuenta las palabras que cada sistema acierta, y Qwen3 acierta unas 2.600 más que turbo, justo en las interrupciones y los solapes, donde el hablante es más difícil. En las 43.856 palabras que aciertan los tres, Jarvis es el que menos se equivoca (7,41 % frente a 7,50 % y 7,54 %), pero son unas 40 palabras de diferencia. Con el diarizador de anarlog sobre las mismas palabras, el WDER sube de 10,9 % a 11,1 %.
- **Velocidad.** Jarvis procesa una reunión unas 24 veces más rápido de lo que dura, contando todo (ASR, alineación y diarización). El diarizador de anarlog, solo, va a 8× en CPU.
- **Lo que no se midió:** VoxConverse test (43 h de audio). Tampoco el español.

**Veredicto:** Jarvis gana a anarlog en WER y DER sobre los mismos datos, y empata en el hablante por palabra. Cada función de §1.1 está hecha o tiene una decisión escrita. Quedan abiertas 3.3 (aplazada: hace falta OAuth), 3.4 (solo si la quieres, pregunta 5) y 3.5 (pregunta 7).

### Fase 1 — Cambios pequeños, sin modelos nuevos

| # | Cambio | Qué hace anarlog | Qué hay en Jarvis | Tamaño |
|---|---|---|---|---|
| 1.1 | **Tus notas guían el resumen** | `anarlog:crates/template-app/assets/enhance.system.md.jinja`: notas de antes de la reunión (agenda) y de durante; lo que añadiste durante la reunión manda; un `### título` es "consérvalo pase lo que pase" | Los bookmarks llegan al `.md` (`jarvis/storage.py:598`), pero el prompt del resumen (`jarvis/pipelines/summarize.py:156`) no dice qué hacer con ellos. **Y 0 de 229 sesiones tienen bookmarks.** ✅ Hecho (2026-12-21): campo «Mis notas» en la página de la sesión, guardado como `<sesión>.notes.md`; va delante de la transcripción con las reglas de anarlog (`###` = no perder, tachado = descartado) y cambia la huella, así que editar las notas rehace el resumen | M |
| 1.2 | `community-1` también en la ruta pyannote | — | ✅ Hecho. `jarvis/config.py:171` usaba `speaker-diarization-3.1`, que ni siquiera estaba en la caché; ahora las dos rutas usan `community-1` | S |
| 1.3 | **Margen y unicidad al reconocer voces** | `anarlog:crates/voiceprint/src/matching.rs`: el mejor candidato solo vale si supera al segundo por un margen (0,08); una persona por hablante | ❌ Descartado tras medir (2026-12-21). Con el umbral de Jarvis (0,80), `tools/eval_voiceid_loo.py` da 97/97 etiquetas automáticas correctas, todas con más de 0,15 de margen: el margen no cambia nada. Las 11 sesiones con nombre repetido son todas Benny partido en dos por pyannote (3 confirmadas por ti, 8 sin revisar, 0 corregidas): la unicidad quitaría etiquetas correctas. | — |
| 1.4 | **Importar un audio desde el panel** | Importa una grabación local como reunión (`anarlog:crates/session-ingest`) | El servidor solo recibe lo que sube el cliente Jarvis (`jarvis/remote/server.py:337`). ✅ Hecho (2026-12-21): «Importar una grabación» al pie del panel; cualquier audio o vídeo que lea ffmpeg entra como `others.wav` y se encola su transcripción | M |
| 1.5 | **Instrucciones de resumen por workstream** | Plantillas de resumen, e instrucciones por carpeta | Un solo prompt para todo (`jarvis/skills/summarize.md`). ✅ Hecho (2026-12-21): una sección `## Summary instructions` (o `## Instrucciones de resumen`) en la cabecera del hub (`Jarvis/Workstreams/<hub>.md`) se añade al prompt de sus reuniones y entra en la huella. Vale cuando el workstream se conoce antes del resumen (asignado, o heredado por título); la primera reunión de una serie nueva aún no la recibe | M |

**1.1 en detalle.** Con 0 bookmarks en 229 sesiones, cambiar solo el prompt no tendría efecto. Propuesta: un campo "Mis notas" en el panel web de cada sesión (se puede rellenar durante o después de la reunión), guardado como `<sesión>.notes.md`. El resumen lo recibe junto con los bookmarks, con las reglas del prompt de anarlog. Cambiar el prompt no re-resume las sesiones viejas: la huella de idempotencia es la de la transcripción, así que hace falta `--re-summarize`.

**1.3 en detalle.** Las 11 sesiones pueden ser de dos tipos. Para saber cuál domina, hay que escuchar en el panel un clip de cada uno de los dos hablantes de esas sesiones (unos minutos):
- pyannote partió a una persona en dos hablantes: dar el mismo nombre a los dos **es correcto**;
- dos personas distintas recibieron el mismo nombre: **es un error**.

El margen de anarlog no se copia tal cual: su modelo de huella de voz es otro y sus puntuaciones no se comparan con las de Jarvis. Se calibra con `tools/eval_voiceid_loo.py`. Si el mejor no supera al segundo por el margen, la coincidencia baja de "aplicada" a "sugerida".

**1.4 en detalle.** Cubre lo que anarlog resuelve con su app móvil: una reunión presencial grabada con el móvil (Notas de voz) se sube desde el panel, abierto en el iPhone, y entra en la misma cola. La pista única va como `others` y el `mic` queda vacío, para que se diarice entera. Hay que validar el formato y el tamaño en la entrada.

**1.5 en detalle.** Una reunión de seguimiento no se resume igual que una revisión de arquitectura. Cada workstream podría tener un fichero de instrucciones que se añade al prompt. Problema: hoy el workstream se elige después del resumen y a partir de él (`jarvis/pipelines/workstream.py:103`), salvo cuando la reunión lo hereda. Habría que elegirlo antes, solo con el título y los participantes.

### Fase 2 — Modelos (siempre con el banco de la fase 0)

| # | Cambio | Detalle |
|---|---|---|
| 2.1 | **Cambiar solo el paso de transcripción** | En `tools/run_whisperx.py:442-449` (`load_model` + `transcribe`). Alineación, diarización y `assign_word_speakers` siguen igual. Candidatos: `large-v3` (base), Parakeet TDT 0.6B v3, Qwen3-ASR 1.7B, Granite Speech 4.1 2B (lista de §9.2). 🧪 Parakeet medido (2026-12-21): WER 20,3 % frente a 23,2 % de turbo. `tools/asr_parakeet.py` + `run_whisperx.py --asr-segments` + `eval_bench.py run --parakeet`. ✅ Integrado como opción (2026-12-21). Primero lo puse por defecto; tras ver que en palabras con contenido empata con Whisper y es más lento, decidiste volver a Whisper: `asr = "whisper"` es el valor por defecto y `asr = "parakeet"` lo activa. Vuelve a Whisper solo si falta el venv de Parakeet, falla o el idioma no es de los suyos. Necesita su propio venv (onnxruntime-gpu 1.23.2, que usa CUDA 12, la de torch; la 1.32 pide CUDA 13 y caía a CPU sin avisar). Desde el 2026-12-21 no está en la imagen del servidor. Por el camino de producción da otra vez 20,33 %. ✅ **Qwen3-ASR 1.7B por defecto (2026-12-21)**: `asr = "qwen3"`; `asr = "whisper"` vuelve a Whisper. `tools/asr_qwen3.py` (Silero VAD, trozos de ≤ 20 s, lotes de 16). Vive en el venv principal (`requirements/base.lock`): pide la misma `transformers` que WhisperX y comparte su torch. Cifras en el marcador. |
| 2.2 | Alineador | Qwen3-ForcedAligner-0.6B frente a wav2vec2 (§9.3). Se juzga por WDER: un tiempo de palabra mal calculado asigna la palabra al hablante equivocado en una interrupción. 🧪 Medido (2026-12-22, AMI validación, con Qwen3-ASR): `tools/align_qwen3.py` + `run_whisperx.py --aligner qwen3`. La primera pasada dio WDER 14,1 %: el alineador da duración cero a un 6 % de las palabras, y una palabra sin duración no se solapa con ningún turno de pyannote, así que se quedaba sin hablante. Con un paso de 80 ms (la resolución del alineador) para esas palabras: WER 18,24 %, cWER 19,21 %, WDER **10,13 %**, frente a 18,25 %, 19,23 % y 10,10 % con wav2vec2. Sus tiempos difieren de los de wav2vec2 en 50 ms de mediana. ❌ Empate: no sustituye a wav2vec2. Queda como opción del runner, sin exponer en la configuración. |
| 2.3 | Quitar el idioma único | WhisperX obliga a un idioma (`--lang en`) porque wav2vec2 necesita un modelo por idioma. Si el modelo elegido da los tiempos de palabra él mismo, ese límite desaparece. ❌ Descartado tras medir (2026-12-22): el alineador de 2.2 lo permitiría (un modelo para los 11 idiomas de Qwen3-ASR), pero 231 de tus 232 sesiones son en inglés, y todas desde octubre. Se reabre si empiezas a grabar reuniones en español o mezcladas. |

Para cada candidato hay que anotar:

| Pregunta | Por qué |
|---|---|
| WER, DER, WDER | La regla de la fase 0 |
| ¿Acierta los nombres propios? | `hotwords` funciona hoy ("osmar" → "Ottmar"). Parakeet no tiene `initial_prompt`. Qwen3-ASR recibe el catálogo de personas como contexto y acierta más nombres (medido, ver marcador). |
| ¿Mezcla español e inglés en una frase? | Sin verificar en ninguno |
| ¿Cabe en 12 GB de VRAM junto a pyannote? | RTX 4070 |
| Velocidad (RTFx) | Hoy ≈ 32× con WhisperX en CUDA |
| Licencia | Uso propio, pero que quede anotada |

**Se adopta solo si** WER y WDER no empeoran y los nombres propios no retroceden.

El Whisper de anarlog (`large-v3-turbo` cuantizado a 8 bits) no es candidato: es más rápido y algo peor que el `large-v3` actual. Sí es rival: se mide en 0.5.

### Fase 3 — Funciones nuevas

| # | Función | Qué hace anarlog | Plan para Jarvis | Depende de | Tamaño |
|---|---|---|---|---|---|
| 3.1 | **Corregir la transcripción con un LLM, limitado** | `anarlog:crates/template-app/assets/transcript-patch.system.md.jinja`: el LLM devuelve un JSON Patch que solo puede reemplazar el texto de una palabra; nunca añade, borra ni reordena | Mismo contrato con el `LLMClient` actual. Se rechaza el parche entero si una operación no es `replace` sobre `/words/<i>/text`. Por diseño no puede romper tiempos ni hablantes. Objetivo de §9.3: WER igual o mejor, no peor. 🧪 Medido (2026-12-21, `eval_bench.py correct`, AMI validación, base turbo 23,18 %), subiendo de modelo hasta que dejó de mejorar: gemini-3.5-flash-lite **23,31 % (peor**, 64 palabras cambiadas, 6 trozos rechazados); gemini-3.8-flash **23,12 %** (35 cambios, 0 rechazados); gemini-pro-latest **23,12 %** (46 cambios): no mejora más. Ganancia pequeña (~11 palabras de 17.789). AMI no mide nombres propios, que es donde el glosario de Jarvis (personas, workstreams, temas) puede ganar. Código listo (`jarvis/pipelines/correct.py`). ❌ No se activa (decisión tuya, 2026-12-21): 0,26 % relativo no compensa una pasada más de LLM por reunión | 0.3 | M |
| 3.2 | **Aviso de reunión por micrófono en uso (Linux)** | `anarlog:crates/detect/src/mic/linux.rs`: se suscribe a los eventos `source-output` de PulseAudio y sabe qué programa abre el micrófono | `pactl subscribe` + `pactl -f json list source-outputs` (ya usado en `jarvis/capture.py:273`). Si el navegador abre el micrófono y Jarvis no graba: `notify-send` "¿Grabar?". **Nunca graba solo**: tú decides. Reabre §3.11 sin detectar ventanas. El Mac, después. ✅ Hecho (2026-12-21): `python -m jarvis.mic_watch`. Consulta los flujos cada 2 s (más simple que `pactl subscribe` y aguanta un reinicio de PipeWire); pregunta una vez por llamada si el micrófono sigue abierto 3 s y Jarvis no graba; el botón «Grabar» lanza `jarvis-record`. **2026-12-23:** lo arranca el agente del cliente (`[client] ask_to_record`, encendido por defecto), así que basta con instalar el cliente. También en el Mac, con CoreAudio (no dice qué programa) y un diálogo de `osascript`. «Grabar» no lanza nada si Jarvis ya graba. | — | S |
| 3.3 | **Asistentes del calendario para reconocer voces** | `anarlog:crates/voiceprint/src/matching.rs` (`complete_by_elimination`): si hay N hablantes y N asistentes y solo falta uno, el último se asigna por eliminación. `event-contact.system.md.jinja` saca los asistentes de la cita. | Más reuniones con todos reconocidos = más reuniones que se saltan el etiquetado. Necesita acceso al calendario (§5.20, OAuth). ⏸️ Medido y aplazado (2026-12-21): tu `.ics` de Outlook publicado no trae asistentes (0 de 357 citas), así que hace falta OAuth con Microsoft Graph en la cuenta de empresa. Probé la eliminación con las «Core people» de cada hub como lista de asistentes: 7 aciertos y 12 fallos en tu historial, porque el hablante que sobra suele ser un fragmento que acabas marcando «Unknown». Por eso no se activa sin una lista de asistentes real. | 1.3 | L |
| 3.5 | **Nombrar hablantes con la app de la reunión** | `anarlog:crates/transcript/src/meeting_speakers.rs` y `crates/chrome-native-host`: una extensión del navegador lee en la página de Meet, Teams, Zoom o Webex la lista de participantes y quién habla en cada momento. Al terminar, cada hablante de la diarización recibe el nombre con el que más se solapa | Una extensión del navegador que, mientras Jarvis graba, guarda `(instante, nombre de quien habla)` en un JSON junto a la sesión. El servidor cruza esos instantes con los turnos de pyannote y propone el nombre como «sugerido», sin pisar a voiceid. Sirve sobre todo con gente nueva, que aún no tiene huella. Medido (2026-12-22): voiceid nombra solo el 83 % de los hablantes con 1 min o más (631 de 760), y 96 de 212 sesiones necesitaron etiquetas a mano. Antes de empezar hay que saber si tu plataforma de reuniones marca en la página quién habla | Saber qué marca la página | L |
| 3.4 | **Transcripción en vivo en el Mac (borrador)** | Lo principal de su app: ves la transcripción mientras hablas, con Parakeet en el Mac (`anarlog:crates/transcribe-soniqo/src/model.rs`) | Lo mejor de los dos: un borrador en vivo en el Mac y la versión buena en la GPU de casa, que es la que se guarda. Hoy no usas el modo en vivo ni en Linux (`--mode single`), así que solo si lo quieres. | Fase 2 (saber qué modelo) | L |

## 4. Fuera de alcance

| Idea de anarlog | Por qué no |
|---|---|
| Reescribir en Rust / GPUI | Les sirve para una app de escritorio ligera. El trabajo pesado de Jarvis vive en PyTorch, en Docker. |
| Transcripción o diarización en la nube (Soniox, Deepgram, pyannoteAI) | Todo se procesa en casa |
| CLI / servidor MCP para consultar reuniones | La skill `vault` sobre Obsidian ya lo cubre |
| CloudSync cifrado | Syncthing se queda (2026-12-07) |
| Cancelación de eco (`crates/aec`) | Decisión del 2026-12-07. Usar cascos. |
| Hooks antes y después de grabar | El servidor ya tiene `on_job_finished` |
| Unir dentro del agrupamiento los hablantes que coinciden con la misma persona (`apply_known_speakers`) | Exige tocar las tripas de pyannote. Jarvis ya les da el mismo nombre. Se reabre solo si la fase 0 muestra que pyannote parte mucho a las personas. |
| Búsqueda con Tantivy, apps móvil y reloj | Fuera del uso actual |

## 5. Orden

| Orden | Tarea | Tamaño | Depende de |
|---|---|---|---|
| 1 | 1.2 `community-1` en la ruta pyannote | S | — |
| 2 | 0.3 Guardar las palabras | S | — |
| 3 | 0.1 + 0.2 + 0.4 Banco de medida | M | 0.3 |
| 4 | 0.5 Medir a anarlog (la marca a batir) | M | Banco |
| 5 | 1.3 Margen y unicidad en voiceid | S | Escuchar las 11 sesiones |
| 6 | 1.1 Notas en el panel + prompt | M | — |
| 7 | 1.4 Importar un audio desde el panel | M | — |
| 8 | 3.2 Aviso por micrófono | S | — |
| 9 | 2.1 – 2.3 Modelos | L | Banco, 0.5 |
| 10 | 1.5 Instrucciones por workstream | M | — |
| 11 | 3.1 Corrección con JSON Patch | M | 0.3, banco |
| 12 | 3.3 Calendario | L | 1.3 |
| 13 | 3.4 Borrador en vivo en el Mac | L | 2.1 |
| 14 | 3.5 Nombres desde la app de la reunión | L | Pregunta 7 |

**Fin del plan:** se repite 0.5 y se compara con la fila de anarlog en `results.tsv`. Jarvis es mejor si gana o empata en cada métrica de §1.1 y cada función de la tabla está hecha o descartada por escrito.

## 6. Preguntas para validar

1. ¿Escribirías notas en el panel durante o después de las reuniones? Si no, 1.1 no aporta y se quita.
2. ¿Quieres medir la mezcla de español e inglés? Es lo único que pide trabajo a mano: corregir un borrador de 10 min de una reunión tuya.
3. ¿Qué calendario usas para las reuniones (Google, otro)? Decide si 3.3 es viable.
4. Para 3.2: ¿un aviso cada vez que el navegador abre el micrófono, o solo en ciertas webs (Acme Meet)?
5. ¿Quieres ver la transcripción en vivo durante la reunión (3.4)? Es lo principal de anarlog, pero hoy no usas el modo en vivo.
6. ¿Grabas reuniones presenciales con el móvil? Si no, 1.4 baja de prioridad.
7. ¿En qué plataforma son tus reuniones, y marca en pantalla quién está hablando? Decide si 3.5 es viable.
