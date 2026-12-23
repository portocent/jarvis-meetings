> Historical design record (designs, plans and their reviews), written in Spanish. Paths and commands may be out of date.

# Etapa 6 — Prueba de comprensión

*   **Documento:** `docs/designs/PLAN-optimizar-y-publicar.md`. Se revisaron las dos partes:
    *   el diseño (FeatureRange), líneas 1 a 702;
    *   la implementación detallada (DetailedRange), líneas 703 a 1185.
*   **Fecha:** 2026-12-22.
*   **Revisor:** `egm-comprehension`, en un contexto limpio.
*   **Cómo leyó:** solo el documento, sin contexto, sin código y sin estándar. La prueba es si el documento se entiende por sí solo.

--------------------------------------------------------------------------------

### What this proposes (Qué propone)

El documento propone mejorar Jarvis en una rama y un worktree aparte (`feat/tuning`), sin romper la grabación diaria, que sigue corriendo desde `main`. El trabajo tiene tres partes:

- **Publicable:** quitar los nombres de colegas, la empresa, el correo, la IP, las rutas personales y una clave vieja. Añadir `LICENSE`, un escáner propio y gitleaks.
- **Ordenado:** una sola fuente de dependencias, `tools/` clasificado, ruff sin avisos, y un README corto en inglés con el detalle repartido en `docs/`.
- **Optimizado, solo con cambios medidos:** el tamaño de descarga, los embeddings de pyannote en fp16, una medición de Qwen3 en ONNX y un modo CPU.

Al final se parten `cli.py` y `export_obsidian.py`. Luego se valida: pruebas, bench de AMI contra la línea base `536eb00`, chequeo de nombres y 3 reuniones reales con el servidor del worktree. Si todo pasa, se mezcla en `main` con un merge commit. Por último, se reescribe el historial con `git filter-repo` en un clon aparte, se comprueba y se publica en un repo público nuevo. El repo privado queda como archivo.

### How the existing system works, per this document (Cómo funciona hoy, según el documento)

- **Grabación:** un portátil graba en modo cliente, lanzado por el calendario o por un atajo. Manda el audio a un servidor en Docker que tiene una sola GPU y una cola en el puerto 8766.
- **Proceso en el servidor:** transcribe con Qwen3-ASR (Whisper turbo de reserva si Qwen3 falla). Alinea cada palabra con wav2vec2 a través de whisperx, asigna hablantes con pyannote, resume con un LLM y exporta notas a Obsidian. Parte de ese trabajo lo hacen scripts de `tools/` que Jarvis llama. Parakeet corre por un camino aparte con onnx-asr.
- **Medición:** un bench sobre 4 reuniones de AMI (WER, cWER, DER, WDER) más un chequeo de nombres en 3 sesiones propias. El resumen, la exportación y el español no tienen medida.
- **Pruebas:** hay 483, y ninguna cubre una reunión real de principio a fin.

--------------------------------------------------------------------------------

### Hallazgos

No hay Blockers: pude parafrasear todas las secciones. Hay 13 Major y 12 Nit.

#### Major

**M1. No queda claro sobre qué se mide la velocidad (G2).**
- Alcance: líneas 52-59, 132-134, 297-302, 424-425, 662-664, 719-722, 1166-1170.
- Las secciones se contradicen:
  - G2 (132-134) toma como referencia el desglose por fase de "la reunión de referencia (39 min, ~96 s)".
  - La Fase 0 (299-302), la Alternativa K (662-664) y el Detailed (719-722) dicen que G2 se mide sobre las 4 reuniones de AMI, y que la de 39 minutos solo confirma.
- "El 5 % del tiempo total" (134, 1170) no dice de qué total. En 424-425 ese 5 % se calcula sobre los ~96 s de la reunión propia.
- "La fila de 306 s" (297) aparece sin presentarla. Hay que adivinar que es el tiempo del bench de AMI.
- No se dice si el bench da un desglose por fase, que es lo que G2 pide apuntar.
- Resultado: el lector no sabe qué número tiene que bajar un 5 % para que un cambio se quede.

**M2. No se sabe qué entornos hay ni a cuál se refiere cada tamaño.**
- Alcance: 34-37, 46-50, 135-138, 195-197, 555-562, 695-696, 1159.
- 34 dice que "el entorno local" ocupa 7,6 GB, de los que 6,3 son PyTorch y CUDA. Pero 562 dice que "el cliente ya no lleva torch". Entonces ese entorno local no es el cliente, y el documento no dice cuál es.
- La imagen del servidor (13,5 GB) es otra cifra distinta.
- G3 (137) mide "entorno más modelos" sin aclarar si es la imagen Docker (lo que instala una persona nueva en el CUJ 2) o un `.venv`.
- Tampoco se dice dónde corren el bench y las pruebas (`.venv/bin/python`, 1159) frente al servidor en Docker.
- Falta un párrafo que nombre cada entorno (cliente, `.venv` del host, imagen Docker, venvs aparte) y para qué sirve.

**M3. Qué pasa con Parakeet, y en qué consiste el "camino de Parakeet" que copia 3c.**
- Alcance: 36-37, 208-209, 360-361, 400-402, 1025-1037.
- 36-37 dice que Parakeet se quitó de la imagen. Pero 208-209 dice que Jarvis "ya usa" onnx-asr con Parakeet, y 360-361 deja `asr_parakeet.py` entre los scripts "que usa Jarvis".
- No se sabe si Parakeet sigue soportado ni dónde corre.
- 3c se apoya en ese camino sin describirlo:
  - `EXTERNAL_ASR` (1033) aparece sin decir qué es ni en qué archivo vive.
  - "Toma prestadas las librerías de CUDA como lo hace Parakeet" (1036-1037) no dice cómo.

**M4. Cuándo se arma el mapa de reemplazos y cómo se aplica.**
- Alcance: 465-472, 728-745, 310, 321, 855-856.
- La Fase 6 (465-472) dice que el mapa "se arma" ahí, junto con la búsqueda de variantes. El Detailed, en cambio, lo crea en la Fase 1 (728-731) y lo aplica ya a los archivos actuales.
- No se sabe si la búsqueda de variantes (minúsculas, erratas, apodos) ocurre antes de la Fase 1. Si no, la Fase 1 limpia con un mapa incompleto.
- "Una orden de un solo uso" (744-745) no dice qué orden. `--replace-text` trabaja sobre el historial, no sobre los archivos.
- El mapa cambia la ruta personal por `/home/user` (738-739). Pero 310 y 321 piden `~`, y 855-856 pide `$HOME`/XDG. Eso contradice "los archivos y el historial quedan iguales" (731).

**M5. Lo que se dice que cubre la comprobación no encaja con cómo funciona el guardián.**
- Alcance: 153-155, 482-484, 504-509, 603-606, 670-673, 740-743, 752-756.
- D2 (507-509) y la Alternativa F (603-606) dicen que el riesgo de "un nombre escrito de una forma que no está en los reemplazos" lo cubren la búsqueda de variantes y la "doble comprobación" (gitleaks y el guardián).
- Pero el guardián solo busca nombres del catálogo, como palabra entera y distinguiendo mayúsculas (752-756). Por diseño no ve una forma que no esté en el catálogo. Y gitleaks busca secretos, no nombres.
- En la práctica, ese riesgo solo lo cubre la búsqueda de variantes, y el texto da a entender otra cosa.
- G5 (153-155) prohíbe rutas personales, pero la lista privada (740-743) solo tiene empresa, correo, IP y clave. Nada comprueba las rutas.

**M6. Este mismo diseño no aparece en el plan, y contiene justo lo que el plan quiere quitar.**
- Alcance: 381-383, 782-833, 982-986, 1144-1146. Contenido afectado en 91, 310, 468, 470, 486, 737-739.
- 381-383 dice que "este diseño" se queda en español con una línea de aviso. El archivo vive en `docs/designs/`, y ningún paso lo cubre:
  - el aviso del paso 12 (982-986) solo se pone en `docs/adr/`;
  - no está en la lista de archivos con datos personales (782-833);
  - no está en la traducción de identificadores de commit (1144-1146), aunque cita `536eb00`, `b9d56b2` y `f428047`.
- El texto contiene la ruta personal (91, 310, 468, 739) y el nombre del repo privado (486). También contiene dos grafías del nombre de un colega (470, 737), presentadas como una errata real.
- No se sabe si este archivo se publica, se limpia o se queda fuera.

**M7. El "audio de ejemplo" del CUJ 2 no tiene origen ni forma de usarse.**
- Alcance: 158-159, 233-239, 951, 1178-1179.
- G5 y el CUJ 2 piden transcribir "el audio de ejemplo publicable", pero ningún paso lo crea, lo elige o lo descarga.
- No se dice si es una reunión de AMI o un archivo del repo.
- Tampoco se dice cómo se manda al servidor sin el cliente. El README nuevo trae "First recording" (951), que es grabar, no transcribir un archivo.

**M8. La validación no prueba el código de grabación que cambia en la Fase 4.**
- Alcance: 160-167, 223-225, 429-436, 446-454, 1072-1092.
- La Fase 4 lleva la preparación, el bucle y el cierre de la grabación a `record_session.py` (1074-1081). Ese es el código que corre en el portátil.
- Pero G6 y el CUJ 1 (223-225) dicen que durante la validación solo el servidor corre desde el worktree.
- No se dice si el portátil usa el código del worktree, ni cómo le llega.
- Si no lo usa, la parte más arriesgada del refactor se mezcla en `main` sin haberse probado con reuniones reales, que es lo que G6 quiere evitar.

**M9. La vuelta atrás está descrita a medias.**
- Alcance: 113-115, 169-171, 293-295, 450-452, 674-675.
- No se explica cómo `docker compose up -d` elige la etiqueta `main-536eb00` en vez de `tuning`: ¿se cambia el compose, una variable o el directorio?
- "El servidor pasa a correr desde el worktree" (114, 450) no dice qué cambia: directorio, volúmenes, configuración o estado de la cola.
- Si `main` recibe arreglos mientras dura el trabajo (170-171), la imagen `main-536eb00` ya no los tiene. No se dice si se reconstruye.
- Tampoco se dice cómo se traen esos arreglos al worktree (merge o rebase).
- Es la red de seguridad de la grabación diaria, así que hacen falta pasos concretos.

**M10. G4 y el CUJ 4 piden más de lo que hace el plan.**
- Alcance: 66-69, 143-145, 248-254, 427-444, 1083-1092.
- El problema cita diez archivos de más de 800 líneas. G4 dice "ningún archivo mezcla varias responsabilidades", pero el plan solo parte dos.
- El CUJ 4 (cambiar cómo se asignan los nombres a los hablantes sin leer archivos de 2.000 líneas) no dice qué módulo decide eso. Si es `label_speakers.py` (1.552 líneas) o `voiceid.py` (1.284), que no se tocan, el CUJ no se cumple tal como está escrito.
- No se dice qué queda en `cli.py` después de la Fase 4. Las cuentas dan unas 900 líneas, por encima de la guía de 800.
- Falta decir si los otros ocho archivos quedan fuera de esta tarea.

**M11. Seis tipos de nota contra siete módulos: aparece "architecture" sin explicar.**
- Alcance: 437-441, 1096-1106, 1110-1114.
- El diseño habla de "seis tipos de nota" y nombra seis módulos (440-441).
- El Detailed añade `architecture.py` (1101), y la fachada conserva `export_architecture_to_obsidian` (1114).
- En ningún lugar se dice qué es una nota de arquitectura.

**M12. La "única fuente de dependencias" son tres archivos, y no se dice qué sustituye a los que se borran.**
- Alcance: 72-74, 140-141, 348-355, 870-884.
- No se explica cómo se relacionan el extra `server` y `base.in`, ni cuál de los dos usa la imagen Docker.
- El problema cuenta cuatro listas en la raíz, de las que dos no se usan (73-74). Pero el Detailed borra cinco (881-882).
- De `requirements.txt` y `requirements-whisperx.txt` no se dice quién los usa hoy ni adónde va su contenido. Solo `requirements-dev.txt` tiene destino.

**M13. El umbral del chequeo de nombres no tiene referencia.**
- Alcance: 99-100, 130-131, 165, 449, 1171-1172.
- Es una condición para mezclar. Aun así, "al menos 40" no dice de cuántos nombres, ni cuántos encuentra hoy la línea base.
- "Qwen3 con contexto" no se define. Solo en 697-698 se puede deducir que Qwen3 recibe el catálogo de personas.
- Las demás métricas de G1 tienen línea base y margen. Esta no, así que no se sabe si 40 es el valor de hoy o un mínimo más bajo.

#### Nit

- **N1. Decisiones fijadas sin contexto (182-187).**
  - "Todo vive dentro de la app."
  - "Syncthing sincroniza en los dos sentidos": ¿qué sincroniza, y entre qué máquinas?
  - "No hay cancelación de eco."
  - "No se vacía la papelera sola": ¿qué papelera?
  - Pasa lo mismo con "scripts de calendario" (95) y "el agente de cliente" (223).
- **N2. Proyectos externos sin definir ni enlazar.**
  - anarlog (537-549; solo hay una pista indirecta en 684).
  - OpenVoiceOS (208, 401) y Scriba (210).
  - Omarchy, Hyprland, Ghostty y uwsm-app (95, 314-316, 841-845).
  - CTranslate2 (531, 643): tampoco se sabe qué papel tiene si el ASR por defecto es Qwen3.
- **N3. Términos del proyecto sin definir.**
  - "workstreams" (440, 697, 1105).
  - "el skill `organize-vault`" (363-364, 1130): qué es un skill y quién lo corre.
  - "el runner" (1002, 1032, 1053), y cómo lo llama `jarvis/diarize_whisperx.py` (1010).
  - "grabar solo para el servidor" (434, 1087).
  - `jarvis-cli` (1091), `ami-validation-0` (1167) y "la memoria del proyecto" (1140).
- **N4. El freeze del 2026-12-23 y el viaje (573-574)** solo aparecen en la Alternativa C. No se dice si el plan tiene fechas por eso.
- **N5. La regla de G2 se contradice.** 263-266 dice que G2 aplica solo "si busca velocidad". Pero 246 y 389-390 exigen G1 y G2 a todo cambio de la Fase 3. 3a y 3d no buscan velocidad, así que con la regla literal nunca se quedarían.
- **N6. Cuánto abarca el fp16 en 3b.** El diseño habla solo de los embeddings (397). El Detailed envuelve en `autocast` toda la llamada al pipeline de pyannote (1005-1006).
- **N7. Cifras que no cuadran.**
  - Nombres de colegas "en 16 archivos" (88-89), pero la lista del Detailed tiene unos 41 archivos (789-832).
  - La parte de grabación de `main()` son "unas 770 líneas" (1074), pero 420 + 356 ya suman 776 antes de contar el cierre (1076-1079).
  - 49 dice que ONNX Runtime necesita cuDNN y cuBLAS, y la tabla (199-205) añade cuFFT y cuRAND.
- **N8. Rutas y opciones que no siguen el plan.** La Fase 6 cita `tools/names_check.py` (471), que la Fase 2 ya movió a `tools/bench/` (911-913). Y `eval_bench.py --device cpu` (411) no dice si esa opción existe hoy; el Detailed no la añade.
- **N9. Preguntas abiertas.** La de PyTorch (194) ya está en buena parte contestada por 3c y la Alternativa B (400-404, 563-565). La de licencias (215-217) no dice qué pasa si una licencia no deja que un tercero descargue el modelo, y el CUJ 2 depende de eso.
- **N10. Reglas del mapa (732-737).** "Un solo nombre inventado, y nunca se repite" choca con "si comparten nombre de pila, sus inventados también". Falta aclarar si "nombre" es el de pila o el completo.
- **N11. Detalles del guardián.** La prueba se salta "si los archivos no están" (336), o "si no existe ninguna de las dos listas" (771-772). No se dice qué pasa si solo existe una. Y "el número de la regla" (760-761) no está definido para los nombres del catálogo.
- **N12. Criterios sin número.** "Un tiempo aceptable" (409) y "un tiempo parecido al que da el README" (455-456).

--------------------------------------------------------------------------------

**Lo que no comprobó el revisor:** no contrastó nada con el código, así que no comprobó que las cifras sean correctas (líneas, archivos, avisos, tamaños). Según él, el riesgo más urgente es M6: este documento contiene datos que el propio plan quiere quitar, y ningún paso lo limpia.
