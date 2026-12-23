> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Plan de mejora: ideas de voxtype

**Versión 2 — orden y decisiones del autor.** Fecha: 2026-12-23.
**Referencia:** voxtype 1.3.2, el paquete `voxtype-bin` que trae Omarchy ([voxtype.io](https://voxtype.io), [peteonrails/voxtype](https://github.com/peteonrails/voxtype), `docs/MEETING_MODE.md`). Las ideas de anarlog siguen en [PLAN-mejoras-anarlog.md](PLAN-mejoras-anarlog.md).

## 1. Qué es voxtype

Sobre todo es **dictado**: mantienes una tecla, hablas y escribe el texto en la ventana activa. Jarvis no dicta, y no tiene por qué: para eso está voxtype.

Además tiene un **modo reunión** (`voxtype meeting`), todo en la misma máquina:
*   **Transcripción por trozos de 30 s mientras dura la llamada.** Los motores son whisper.cpp, Parakeet, Cohere Transcribe, Qwen3-ASR 0.6B y 1.7B en GGUF, y otros.
*   **Hablantes de dos maneras.** `simple` separa por la fuente del audio («You» y «Remote»). `ml`, marcado como experimental, agrupa huellas ECAPA-TDNN dentro de cada reunión. Las voces no se recuerdan de una reunión a otra.
*   **Detección de la llamada:** Zoom, Teams, o Meet y Teams en el navegador. Lee PipeWire y las ventanas de Hyprland.
*   **Más funciones:** títulos desde un enlace iCal, anuncio de grabación metido en el micrófono de la llamada, pausa, notas y resaltados por línea, corregir o mover líneas, escuchar desde una línea, preguntar a una reunión, compartir, tareas a Todoist o a recordatorios de Omarchy, búsqueda e importar grabaciones.

## 2. voxtype medido con el bench

AMI validación: 4 reuniones, 108 minutos, el mismo `others.wav` mezclado y la misma puntuación que Jarvis.

| Sistema | WER | DER | WDER | cWER | Tiempo, las 4 |
|---|---|---|---|---|---|
| Jarvis (`4593434`, igual que la Fase 5) | **18,25 %** | **13,50 %** | **10,10 %** | **19,23 %** | 230 s (runner) |
| voxtype + Parakeet Ultra Q8 + `ml` | 19,49 % | 34,29 % | 18,12 % | 20,60 % | 207 s (importar entero) |
| voxtype + Cohere Transcribe Q8 + `ml` | Se corta en ES2011c | | | | |

En las 3 reuniones que Cohere terminó (ES2011a, IB4001, IB4003):

| Sistema | WER | DER | WDER | cWER |
|---|---|---|---|---|
| Jarvis | **18,13 %** | **13,21 %** | 10,46 % | **19,22 %** |
| voxtype + Parakeet Ultra | 18,87 % | 25,65 % | **8,52 %** | 20,10 % |
| voxtype + Cohere Transcribe | 23,19 % | 40,31 % | 32,74 % | 22,07 % |

**Cómo se midió.**
*   El binario `voxtype-onnx-avx2`, el único de este equipo que trae `ml-diarization`, con `meeting import <others.wav> --diarization ml`.
*   Los modelos GGUF corren por Vulkan en la RTX 4070.
*   El entorno estaba aislado: carpetas `XDG_*` propias y sin bus de sesión, así que no podía tocar el voxtype del autor ni su daemon.
*   Todo se dejó por defecto salvo tres cosas: sin resumen, sin avisos y sin guardar el audio.
*   La cola de producción estaba parada.
*   voxtype no da tiempos por palabra, así que cada palabra lleva los tiempos de su segmento. Los segmentos se pasaron a `hyp.voxtype-*.json` y se puntuaron con `eval_bench score`.
*   La fila de Parakeet está en `docs/bench/results.tsv`. La de Cohere no, porque no terminó las 4 reuniones.

**Lo que dice.**
*   **Transcripción: Parakeet Ultra se acerca a Qwen3, pero no lo pasa.**
    *   En conjunto da 19,5 % frente a 18,2 %.
    *   Gana en las dos reuniones IB: 18,7 % frente a 19,2 % y 15,8 % frente a 16,6 %.
    *   Pierde en las dos ES: 27,4 % frente a 20,1 % y 21,3 % frente a 18,6 %.
    *   No se adopta. Parakeet v3 dentro de Jarvis dio 20,3 % (fila del 2026-12-21).
*   **Hablantes: su `ml` junta voces.**
    *   En ES2011c pone 14 de los 26 minutos en un solo hablante, y su DER sale del 60 %.
    *   Con su modo por defecto, `simple`, un audio mezclado ni siquiera se separa.
*   **Cohere Transcribe, dentro de voxtype, sale peor y se corta.**
    *   En ES2011c, un trozo de 30 s pasa de 512 tokens, y pasó las dos veces.
    *   Dentro de Jarvis se cargaría con `transformers`: 2.000 millones de parámetros, licencia Apache-2.0. Pero esta medida no anima a probarlo.
*   **Lo que enseña de Jarvis: IB4001.**
    *   Jarvis encuentra allí 6 grupos para 4 personas, y su WDER es del 16,1 % frente al 6,6 % de voxtype.
    *   La primera lectura (una persona partida en tres) era equivocada: medido después (V7), dos de los grupos pequeños son «ecos» de dos personas que ya tienen su grupo grande, hechos sobre todo de voz solapada.
    *   El bench cuenta como error todo lo que cae en los grupos sobrantes. Es la idea V7.

## 3. Mejoras propuestas

Coste: S = horas, M = un día, L = varios días.

| # | Mejora | De dónde | En Jarvis | Cómo se mide | Coste |
|---|---|---|---|---|---|
| V1 | **Preguntar solo en llamadas** | `voxtype meeting suggest`: Zoom, Teams, o Meet y Teams en el navegador, con PipeWire y las ventanas de Hyprland | `mic_watch` pregunta solo si el programa es de llamadas o si hay una ventana de reunión abierta. El título de esa ventana va como título provisional (`JARVIS_TITLE`). En el Mac, CoreAudio da el programa desde macOS 14.4 | Una semana del registro del agente, antes y después: avisos, y cuántos acabaron en grabación | S |
| V2 | **Título desde un calendario iCal**, para quien no tiene el widget del autor | `voxtype meeting calendar`, con el enlace iCal privado | `ICS_URL` en el archivo de secretos, porque el enlace es un secreto. Al empezar a grabar, la cita en curso (±10 min) da el título | Sesiones que llegan con título sin preguntar | M |
| V3 | **Compartir el resumen** | `voxtype meeting share`: portapapeles, correo (`mailto:`) o archivo, con vista previa. La transcripción solo si se pide | Botones «Copiar» y «Correo» en la página de la sesión: título, fecha, asistentes, resumen, decisiones y tareas. Sin transcripción salvo que se marque | Funcional, con prueba | S |
| V4 | **Escuchar desde una línea** | `voxtype meeting play` | El panel ya sirve el audio (`/session/<sid>/audio/...`). Un clic en la hora de una línea salta allí | Funcional | S |
| V5 | **Corregir líneas en el panel** | `voxtype meeting reassign`, `edit` y `delete-line` | Mover una línea a otro hablante, corregir el texto u ocultarla. Se guarda aparte, como `<sesión>.notes.md`, cambia la huella y rehace el resumen y la nota | Funcional, con prueba | M |
| V6 | **Pausar y seguir** | `voxtype meeting pause` y `resume` | Jarvis no puede pausar. Grabaría por tramos y los uniría al cerrar. Para descansos o partes privadas | Funcional | M |
| V7 | **Unir grupos pequeños de la misma voz** | El bench (IB4001), no voxtype | Justo después de diarizar, un grupo con menos del 10 % de la voz se une al grupo mayor más parecido si sus huellas de voz-id se parecen al menos 0,60 | Bench con la regla de trinquete: DER y WDER en AMI validación y VoxConverse dev, más el LOO de voces. Riesgo: unir a dos personas | M |
| V8 | **Preguntar a una reunión desde el panel** | `voxtype meeting ask` | Un cuadro en la página de la sesión, con el LLM del resumen. Para quien no usa Claude Code (el autor tiene `/vault-ask`) | Funcional | M |
| V9 | **Avisar de que se graba** | `announce_recording`, que mete una frase en el micrófono de la llamada, y `meeting notice` | Mínimo: un recordatorio la primera vez que se graba. El anuncio por audio necesita un micrófono virtual (L) | Decisión del autor; depende de la ley de cada país | S o L |
| V10 | **Tareas a Todoist o a recordatorios de Omarchy** | `voxtype meeting actions` | Hoy las tareas van a Obsidian. Sería un botón por tarea | Funcional | S–M |

**Ya están en el plan de anarlog y voxtype las confirma:** la transcripción en vivo (3.4), que en voxtype va por trozos de 30 s, y los nombres desde la app de la reunión (3.5).

**Descartado:**
*   **El dictado:** para eso está voxtype.
*   **Cancelar el eco:** es una decisión fija de Jarvis.
*   **Parakeet Ultra y Cohere Transcribe como ASR:** medidos peor que Qwen3 (sección 2).

## 4. Orden propuesto

1.  **V1 y V4,** que son pequeñas: menos avisos de sobra y escuchar cualquier línea.
2.  **V3,** compartir el resumen.
3.  **V5,** corregir líneas.
4.  **V7,** que se mide en el bench.
5.  **Después V2, V6 y V8,** según se usen. **V9 y V10** las decide el autor.

## 5. Decisiones del autor (2026-12-23)

1.  **Orden:** el de la sección 4.
2.  **V9:** no se hace.
3.  **V10:** Todoist. El autor usa Jarvis en Linux y en el Mac, y Todoist es el único de los tres que llega a los dos y al móvil.
    *   Los recordatorios de Omarchy solo existen en el escritorio Linux.
    *   Los de Apple, solo en el Mac y el iPhone.
    *   Las tareas siguen yendo a Obsidian, que es la fuente. Todoist recibe una copia al pulsar el botón.
    *   El token de Todoist va en el archivo de secretos del servidor.
4.  **V2:** más adelante, y mejor con el calendario conectado directamente (Google Calendar o Microsoft Graph con OAuth) que con un enlace iCal. Es lo mismo que pide el 3.3 del plan de anarlog, porque el iCal de Outlook no trae asistentes.
5.  **V2 y V10 al roadmap** (2026-12-23): el autor aún no tiene Todoist, y el calendario va después. Quedan en `docs/ROADMAP.md` §10 con estas decisiones.

## 6. Estado

| # | Estado |
|---|---|
| V8 | Hecho. Cuadro «Preguntar a esta reunión» en la página de la sesión (cuando hay transcripción). Una llamada al modelo del resumen con la transcripción entera y las notas, como el resumen; la respuesta va en el idioma de la pregunta y cita el minuto de cada punto, y cada minuto reproduce las dos pistas desde ahí (reutiliza V4). Las preguntas y respuestas quedan en `<id>.asks.json` (las 20 últimas), los fallos del modelo también, con su motivo. Medido con el modelo real en 3 reuniones y 9 preguntas, sin guardar nada: con la regla de citar solo en las instrucciones de sistema no citaba nunca; repetida tras la pregunta cita siempre, y de 51 minutos citados 45 existen y 6 se desvían 1–3 s. Una pregunta fuera de tema responde que no se habló. Responde en 1–2 s |
| V6 | Hecho. `jarvis-record pause` (o `jarvis-record-macos pause`) pausa y reanuda: manda `SIGUSR2` al pid del fichero de estado, nunca por patrón. Al pausar se paran los dos ffmpeg, así que en la pausa no se graba nada; al seguir se abren tramos nuevos (`<id>.partN.*.wav`) que se unen al cerrar, rellenando con silencio la pista más corta de cada tramo para que sigan alineadas. Un marcador `⏸️ paused N min` señala el sitio y `paused_s` guarda el total. Aviso al pausar, al seguir y cada 10 min en pausa. Si el grabador muere tras una pausa, `pack` (cliente) y la recuperación unen los tramos. En pausa se toca la fecha de los WAV cada minuto, para que el agente no la tome por una grabación acabada (envía lo que lleva 10 min quieto). Límite: se pierden los 1–3 s antes de cada pausa, porque `dynaudnorm` los retiene y ffmpeg los tira al parar (igual que hoy al final de cada grabación). Probado con el grabador real sobre audio sintético: pausa por señal, marcador en pausa, reanudación por FIFO, Ctrl+C; dos pistas de igual longitud y marcadores en el punto de unión |
| V7 | Hecho y medido. Las huellas medias de pyannote no sirven: los dos ecos de IB4001 se parecen entre sí (0,89) y no a sus dueños. Las de voz-id, calculadas como en producción (sobre los segmentos de la transcripción), sí. Afinado en AMI validación con 0,60 (meseta 0,55–0,60): DER 13,50 → 11,96 %, WDER 10,10 → 8,53 %. Prueba final en AMI test (13 reuniones): DER 15,65 → 14,39 %, WDER 10,94 → 9,73 %, WER igual, 8 de 9 uniones correctas. Después se miró en las 27 sesiones etiquetadas del autor que aún tienen audio: 4 uniones, una de dos personas distintas (0,63). Las dos uniones equivocadas (0,62 en AMI, 0,63 real) quedan bajo 0,65 y todas las de 0,65 o más son correctas, así que el umbral queda en **0,65**: validación DER 12,22 %, WDER 8,81 %; test DER 14,60 %, WDER 9,95 %. Se eligió después de ver el test, así que esas cifras ya no son una prueba limpia; el motivo es que unir a dos personas cuesta más que dejar un grupo de más. VoxConverse (añadido al bench con `--dataset voxconverse`; solo DER, porque no trae transcripción): en dev (216 archivos) no une nada a 0,65 y el DER queda en 5,00 %; a 0,55–0,60 haría 2 uniones, las 2 erróneas, lo que confirma subir de 0,60 a 0,65. Prueba final en test (232 archivos), mirada una vez y sin tocar el umbral: una unión, de dos personas distintas a 0,667 en un debate de televisión, DER 8,41 → 8,43 %. Así que sí hay uniones erróneas por encima de 0,65, aunque raras: 1 en 448 archivos de VoxConverse y ninguna en AMI ni en las 27 sesiones del autor. Va en `WhisperXDiarizer.run_on_wav`, así que la tienen grabar, reprocesar y recuperar; `merge_min_similarity = 0` la apaga. Pendiente: el modelo de voz se carga dos veces (unión y reconocimiento) |
| V5 | Hecho. «Corregir líneas» en la página de la sesión: cambiar quién habla, corregir el texto u ocultar una línea, y «Deshacer». Se guarda en `<sid>.edits.json` (índice y hora de la línea); el JSON no cambia. Se aplica al regenerar la transcripción con los nombres (botón «Aplicar», que rehace el resumen y la nota). Retranscribir lo aparta a `.bak`, como los nombres. La regeneración sin correcciones da archivos idénticos a los de antes en 25 sesiones reales. Pendiente: las huellas de voz no aprenden de las líneas corregidas; la página pesa ~0,8 KB por línea (700 KB en una reunión larga) |
| V3 | Hecho. Cuadro «Compartir» en la página de la sesión: una vista previa con formato (título, fecha, asistentes sin los hablantes sin nombre, resumen con su Markdown, decisiones y tareas en listas), editable ahí mismo. «Copiar» la copia como texto con formato, también por http; «Correo» la copia y abre un borrador con el asunto, porque un enlace `mailto:` no lleva HTML: se pega con Ctrl+V. La transcripción solo si se marca. Probado en Chromium sin ventana, también con el tema oscuro: lo copiado es texto oscuro, legible en un correo blanco |
| V4 | Hecho. En la nota de una reunión, en **Vault**, cada hora de la transcripción es un enlace. Al pulsarlo, las dos pistas suenan desde ahí y se pausan y se mueven juntas. Solo sale si el servidor aún tiene el audio. Probado en Chromium sin ventana |
| V1 | Hecho en Linux (Hyprland). El agente ya no pregunta por voxtype, grabadores, ni un navegador sin ventana de reunión, y lo deja en su registro («🔇 … not asking»). Con ventana de reunión, su título pasa a `JARVIS_TITLE`. `[client] meeting_windows` añade plataformas. En el Mac no hay títulos de ventana: pregunta como antes. Pendiente: saber el programa en el Mac (CoreAudio, macOS 14.4) |
