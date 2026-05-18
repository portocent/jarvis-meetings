# Dependencias de Jarvis

Este directorio contiene las dependencias de Python con un esquema de
**inputs + lockfiles** para garantizar reproducibilidad cross-OS.

## Estructura

| Archivo | Tipo | Propósito |
|---|---|---|
| `base.in` | input | Deps high-level del venv único de Jarvis (incluye WhisperX). Editable. |
| `base.lock` | generado | Versiones EXACTAS resueltas (incluye transitivas). Commiteado. |
| `cuda.in` | input | **OPCIONAL/deprecated en flujo default.** Override de cublas/cudnn >12.9. `setup.sh` ya NO lo instala (torch <2.9 trae CU12 bundled). |
| `cuda.lock` | generado | — (solo si se usa manualmente). |
| `whisperx.in` | **DEPRECATED** | Stub. WhisperX se mergeó a `base.in` (2026-05-17). |
| `whisperx.lock` | — | Eliminado (2026-05-17). |

## Flujo normal (instalación)

Si solo querés instalar el proyecto, **no edites estos archivos**: corré
desde la raíz del repo:

```bash
./scripts/setup.sh
```

Eso lee los `.lock` y crea los venvs determinísticamente. Si los venvs ya
existen, hace `uv pip sync` (idempotente: instala faltantes, remueve sobrantes).

## Actualizar dependencias (mantenimiento)

Cuando querés actualizar una dep o agregar una nueva:

1. Editá `requirements/base.in` (única fuente activa; `cuda.in` solo en casos edge).
2. Regenerá el lockfile:

   ```bash
   uv pip compile --python-version 3.13 requirements/base.in -o requirements/base.lock
   ```

3. Aplicá al venv: `./scripts/setup.sh` (re-sincroniza con el nuevo lock).
4. Validá: `.venv/bin/python tools/doctor.py` debería seguir verde.
5. Commiteá `base.in` Y `base.lock` juntos.

## ¿Por qué este esquema?

Los lockfiles capturan versiones EXACTAS de todas las deps transitivas
(no solo las que pusiste en el `.in`). Eso garantiza que tu PC, el de un
colega, y el CI van a tener **exactamente** la misma resolución de
versiones.

Sin lockfiles, `uv pip install -r requirements.txt` resuelve cada vez la
"última versión compatible", lo que puede traer breaking changes
silenciosos (el bug torch 2.12+CUDA 13 que sufrimos en 2026-05 es
exactamente ese caso).
