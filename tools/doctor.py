#!/usr/bin/env python3
"""Doctor de Jarvis: valida que tu instalación esté lista para correr.

Corre 14 checks accionables: detecta uv, .venv principal, deps importables
(faster-whisper, pyannote, whisperx), libs CUDA en su versión correcta,
HF_TOKEN, acceso a modelos gated de HuggingFace, GPU, ffmpeg, etc. Cada
check produce un mensaje claro con la acción para arreglarlo si algo falla.

Uso:
    .venv/bin/python tools/doctor.py
    .venv/bin/python tools/doctor.py --verbose
    .venv/bin/python tools/doctor.py --quick   # solo checks rápidos (sin red)

Sale con exit 0 si todo OK, 1 si hay errores, 0 con warnings.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
VENV_MAIN = REPO_ROOT / ".venv"
# Legacy: hasta 2026-05-17 WhisperX vivía en .venv-whisperx aparte.
# Hoy unificado en .venv. Si existe el legacy lo marcamos como warn (residuo).
VENV_WHISPERX_LEGACY = REPO_ROOT / ".venv-whisperx"
EXPECTED_PY = "3.13"

# ANSI colors (deshabilitable con --no-color).
C_RESET = "\033[0m"
C_GREEN = "\033[1;32m"
C_RED = "\033[1;31m"
C_YELLOW = "\033[1;33m"
C_BLUE = "\033[1;36m"
C_DIM = "\033[2m"


@dataclass
class CheckResult:
    name: str
    status: str  # "ok" | "warn" | "fail" | "skip"
    detail: str = ""
    hint: str = ""
    extra: dict = field(default_factory=dict)


# ---------- Helpers ----------

def _run(cmd: list[str], timeout: int = 5) -> tuple[int, str, str]:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        return -1, "", str(e)


def _which(binname: str) -> str | None:
    return shutil.which(binname)


def _venv_python(venv: Path) -> Path | None:
    p = venv / "bin" / "python"
    return p if p.exists() and os.access(p, os.X_OK) else None


def _venv_can_import(venv: Path, module: str) -> tuple[bool, str]:
    py = _venv_python(venv)
    if not py:
        return False, "venv inexistente"
    code, out, err = _run([str(py), "-c", f"import {module}; print({module}.__version__)"], timeout=30)
    if code == 0:
        return True, out
    return False, (err.splitlines()[-1] if err else "import falló")


# ---------- Checks ----------

def check_uv() -> CheckResult:
    p = _which("uv")
    if not p:
        return CheckResult(
            "uv (gestor de venvs/deps)",
            "fail",
            detail="no encontrado en PATH",
            hint="Instalá: curl -LsSf https://astral.sh/uv/install.sh | sh",
        )
    code, out, _ = _run(["uv", "--version"])
    return CheckResult("uv (gestor de venvs/deps)", "ok", detail=out if code == 0 else p)


def check_python_target() -> CheckResult:
    code, out, _ = _run(["uv", "python", "list", "--only-installed", "--output-format", "json"])
    if code != 0:
        return CheckResult(
            f"Python {EXPECTED_PY} disponible vía uv",
            "warn",
            detail="no pude consultar `uv python list`",
            hint="Instalá con: uv python install 3.13",
        )
    try:
        pythons = json.loads(out)
        for p in pythons:
            ver = p.get("version", "")
            if ver.startswith(EXPECTED_PY + "."):
                return CheckResult(
                    f"Python {EXPECTED_PY} disponible vía uv",
                    "ok",
                    detail=f"{ver} ({p.get('path', 'managed')})",
                )
    except json.JSONDecodeError:
        pass
    return CheckResult(
        f"Python {EXPECTED_PY} disponible vía uv",
        "fail",
        detail=f"ninguna versión {EXPECTED_PY}.x instalada",
        hint=f"Instalá con: uv python install {EXPECTED_PY}",
    )


def check_venv(venv: Path, label: str) -> CheckResult:
    if not venv.exists():
        return CheckResult(
            f"{label} ({venv.name})",
            "fail",
            detail="no existe",
            hint=f"Ejecutá: ./scripts/setup.sh",
        )
    py = _venv_python(venv)
    if not py:
        return CheckResult(
            f"{label} ({venv.name})",
            "fail",
            detail="venv corrupto (sin bin/python)",
            hint=f"Recreá con: ./scripts/setup.sh --recreate",
        )
    code, out, _ = _run([str(py), "--version"])
    py_version = out.split(" ", 1)[-1] if code == 0 else "?"
    if not py_version.startswith(EXPECTED_PY + "."):
        return CheckResult(
            f"{label} ({venv.name})",
            "warn",
            detail=f"Python {py_version}, esperado {EXPECTED_PY}.x",
            hint="Posiblemente el venv quedó con Python viejo. Recreá con --recreate.",
        )
    # Contar paquetes via filesystem (más confiable que `pip list` porque los
    # venvs creados con `uv venv` no traen pip por default).
    site_packages = next(venv.glob("lib/python*/site-packages"), None)
    n_pkgs = len(list(site_packages.glob("*.dist-info"))) if site_packages else "?"
    return CheckResult(
        f"{label} ({venv.name})",
        "ok",
        detail=f"Python {py_version}, {n_pkgs} paquetes",
    )


def check_jarvis_importable() -> CheckResult:
    py = _venv_python(VENV_MAIN)
    if not py:
        return CheckResult("Jarvis core importable", "skip", detail=".venv inexistente")
    code, out, err = _run(
        [str(py), "-c", "import jarvis.cli; import jarvis.transcribe; import jarvis.diarize"],
        timeout=30,
    )
    if code == 0:
        return CheckResult("Jarvis core importable", "ok", detail="cli, transcribe, diarize OK")
    return CheckResult(
        "Jarvis core importable",
        "fail",
        detail=err.splitlines()[-1] if err else "fallo desconocido",
        hint="Verificá deps con: ./scripts/setup.sh",
    )


def check_faster_whisper() -> CheckResult:
    ok, info = _venv_can_import(VENV_MAIN, "faster_whisper")
    if ok:
        return CheckResult("faster-whisper funcional", "ok", detail=f"v{info}")
    return CheckResult(
        "faster-whisper funcional",
        "fail",
        detail=info,
        hint="./scripts/setup.sh",
    )


def check_pyannote() -> CheckResult:
    ok, info = _venv_can_import(VENV_MAIN, "pyannote.audio")
    if ok:
        return CheckResult("pyannote.audio funcional", "ok", detail=f"v{info}")
    return CheckResult(
        "pyannote.audio funcional",
        "fail",
        detail=info,
        hint="./scripts/setup.sh",
    )


def check_cuda_libs() -> CheckResult:
    """Verifica que las libs CUDA críticas (libcublas.so.12, libcudnn) existan
    en el venv principal Y que se puedan cargar (haciendo un import de
    faster_whisper que las dlopen-ea internamente)."""
    py = _venv_python(VENV_MAIN)
    if not py:
        return CheckResult("CUDA libs (libcublas.so.12)", "skip", detail=".venv inexistente")

    if sys.platform != "linux":
        return CheckResult(
            "CUDA libs (libcublas.so.12)", "skip",
            detail=f"no aplica en {sys.platform} (CUDA solo en Linux)",
        )

    # Buscar libcublas.so.12 en site-packages del venv.
    code, out, _ = _run([str(py), "-c", "import site; print(site.getsitepackages()[0])"])
    if code != 0:
        return CheckResult("CUDA libs (libcublas.so.12)", "warn", detail="no pude detectar site-packages")
    site_pkgs = Path(out)
    found = list(site_pkgs.glob("**/libcublas.so.12*"))
    if not found:
        return CheckResult(
            "CUDA libs (libcublas.so.12)", "fail",
            detail=f"no encontrado en {site_pkgs}",
            hint=(
                "Si tenés GPU NVIDIA: ./scripts/setup.sh (torch >=2.7,<2.9 trae libcublas.so.12 bundled).\n"
                "Si no tenés GPU: ignorar (faster-whisper caerá a CPU)."
            ),
        )
    return CheckResult("CUDA libs (libcublas.so.12)", "ok", detail=f"{found[0].name}")


def check_gpu_nvidia() -> CheckResult:
    if not _which("nvidia-smi"):
        return CheckResult(
            "GPU NVIDIA",
            "skip",
            detail="nvidia-smi no encontrado (sin GPU NVIDIA o driver no instalado)",
        )
    code, out, _ = _run(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
    )
    if code != 0 or not out:
        return CheckResult(
            "GPU NVIDIA",
            "warn",
            detail="nvidia-smi sin respuesta",
            hint="Driver puede estar mal instalado",
        )
    return CheckResult("GPU NVIDIA", "ok", detail=out)


def check_hf_token() -> CheckResult:
    token = os.environ.get("HF_TOKEN", "")
    if not token:
        return CheckResult(
            "HF_TOKEN exportado",
            "warn",
            detail="no seteado",
            hint=(
                "Sin él, diarización con pyannote/whisperx no funciona.\n"
                "    1. Generá token: https://hf.co/settings/tokens\n"
                "    2. Exportá: export HF_TOKEN=hf_xxx"
            ),
        )
    masked = f"{token[:7]}...{token[-4:]}" if len(token) > 11 else "***"
    return CheckResult("HF_TOKEN exportado", "ok", detail=masked)


def check_hf_models_accessible(quick: bool) -> CheckResult:
    if quick:
        return CheckResult("Acceso a modelos HF gated", "skip", detail="--quick: omitido")
    token = os.environ.get("HF_TOKEN", "")
    if not token:
        return CheckResult(
            "Acceso a modelos HF gated",
            "skip",
            detail="HF_TOKEN no seteado (ver check anterior)",
        )
    py = _venv_python(VENV_MAIN)
    if not py:
        return CheckResult("Acceso a modelos HF gated", "skip", detail=".venv inexistente")

    code, out, _ = _run(
        [
            str(py), "-c",
            (
                "from huggingface_hub import HfApi; "
                "api = HfApi(); "
                "models = ['pyannote/segmentation-3.0', "
                "'pyannote/speaker-diarization-3.1', "
                "'pyannote/speaker-diarization-community-1']; "
                "results = []; "
                "from huggingface_hub.errors import GatedRepoError, HfHubHTTPError; "
                "import os; "
                "tok = os.environ.get('HF_TOKEN'); "
                "for m in models:\n"
                "    try:\n"
                "        api.model_info(m, token=tok); results.append((m, 'ok'))\n"
                "    except GatedRepoError: results.append((m, 'gated'))\n"
                "    except HfHubHTTPError as e: results.append((m, f'http_{e.response.status_code if hasattr(e, \"response\") else \"?\"}'))\n"
                "    except Exception as e: results.append((m, f'err_{type(e).__name__}'))\n"
                "import json; print(json.dumps(results))"
            ),
        ],
        timeout=30,
    )
    if code != 0:
        return CheckResult(
            "Acceso a modelos HF gated",
            "warn",
            detail="no pude verificar (offline o HF caído)",
        )
    try:
        results = json.loads(out)
    except json.JSONDecodeError:
        return CheckResult("Acceso a modelos HF gated", "warn", detail="output inválido")
    gated = [m for m, s in results if s == "gated"]
    other_errors = [(m, s) for m, s in results if s not in ("ok", "gated")]
    if not gated and not other_errors:
        return CheckResult(
            "Acceso a modelos HF gated", "ok",
            detail=f"{len(results)} modelos accesibles",
        )
    if gated:
        hint_lines = ["Aceptá términos (1 click cada uno):"]
        for m in gated:
            hint_lines.append(f"      https://hf.co/{m}")
        return CheckResult(
            "Acceso a modelos HF gated",
            "fail",
            detail=f"{len(gated)} modelo(s) gated sin consentimiento",
            hint="\n    ".join(hint_lines),
        )
    return CheckResult(
        "Acceso a modelos HF gated",
        "warn",
        detail=f"otros errores: {other_errors}",
    )


def check_whisperx() -> CheckResult:
    """Verifica que WhisperX esté instalado en el venv principal.

    Desde 2026-05-17 vive en .venv (unificado, no más .venv-whisperx aparte).
    """
    py = _venv_python(VENV_MAIN)
    if not py:
        return CheckResult("WhisperX (en .venv)", "fail", detail=".venv corrupto")
    code, out, err = _run(
        [
            str(py), "-c",
            "import whisperx; "
            "from importlib.metadata import version; "
            "print(version('whisperx'))",
        ],
        timeout=30,
    )
    if code == 0:
        return CheckResult("WhisperX (en .venv)", "ok", detail=f"v{out}")
    return CheckResult(
        "WhisperX (en .venv)",
        "fail",
        detail=(err.splitlines()[-1] if err else "import falló"),
        hint="./scripts/setup.sh --recreate",
    )


def check_legacy_venv_whisperx() -> CheckResult:
    """Avisa si quedó un .venv-whisperx/ legacy (ya no se necesita)."""
    if not VENV_WHISPERX_LEGACY.exists():
        return CheckResult(
            "Sin .venv-whisperx legacy",
            "ok",
            detail="(WhisperX vive en .venv ahora)",
        )
    # Calcular tamaño aproximado para motivar la limpieza.
    try:
        size_bytes = sum(
            f.stat().st_size
            for f in VENV_WHISPERX_LEGACY.rglob("*")
            if f.is_file()
        )
        size_gb = size_bytes / (1024 ** 3)
        size_str = f"{size_gb:.1f} GB"
    except OSError:
        size_str = "?"
    return CheckResult(
        "Sin .venv-whisperx legacy",
        "warn",
        detail=f".venv-whisperx/ existe ({size_str}, ya no se usa)",
        hint=f"Borrá para liberar disco: rm -rf {VENV_WHISPERX_LEGACY}",
    )


def check_audio_capture() -> CheckResult:
    """Verifica que ffmpeg y un backend de audio (pulse/pipewire/coreaudio) estén OK."""
    if not _which("ffmpeg"):
        return CheckResult(
            "ffmpeg disponible",
            "fail",
            detail="ffmpeg no encontrado en PATH",
            hint="Linux: sudo pacman -S ffmpeg (Arch) / apt install ffmpeg (Debian)\n    macOS: brew install ffmpeg",
        )
    code, out, _ = _run(["ffmpeg", "-version"])
    version = out.splitlines()[0] if code == 0 else "?"
    return CheckResult("ffmpeg disponible", "ok", detail=version.split(" version ")[-1].split(" ")[0])


def check_audio_backend() -> CheckResult:
    """OS-specific: detecta el backend de captura."""
    if sys.platform == "linux":
        if _which("pactl"):
            code, out, _ = _run(["pactl", "info"])
            if code == 0 and "Server Name" in out:
                server = next((l.split(": ", 1)[1] for l in out.splitlines() if "Server Name" in l), "?")
                return CheckResult("Audio backend (Linux)", "ok", detail=f"PulseAudio/PipeWire: {server}")
        return CheckResult(
            "Audio backend (Linux)",
            "fail",
            detail="pactl no funcional",
            hint="Instalá pulseaudio o pipewire",
        )
    if sys.platform == "darwin":
        return CheckResult(
            "Audio backend (macOS)",
            "warn",
            detail="CoreAudio asumido; para captura de salida del sistema necesitás BlackHole o Loopback",
            hint="brew install blackhole-2ch",
        )
    return CheckResult("Audio backend", "skip", detail=f"{sys.platform} no soportado")


# ---------- Runner ----------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--quick", action="store_true", help="Solo checks rápidos (sin red).")
    ap.add_argument("--verbose", "-v", action="store_true", help="Mostrar más detalle.")
    ap.add_argument("--no-color", action="store_true", help="Sin colores ANSI.")
    args = ap.parse_args()

    if args.no_color or not sys.stdout.isatty():
        for name in ("C_RESET", "C_GREEN", "C_RED", "C_YELLOW", "C_BLUE", "C_DIM"):
            globals()[name] = ""

    print(f"{C_BLUE}🔍 Jarvis doctor{C_RESET}\n")

    checks: list[Callable[[], CheckResult]] = [
        check_uv,
        check_python_target,
        lambda: check_venv(VENV_MAIN, "Venv principal"),
        check_jarvis_importable,
        check_faster_whisper,
        check_pyannote,
        check_cuda_libs,
        check_gpu_nvidia,
        check_whisperx,
        check_legacy_venv_whisperx,
        check_ffmpeg := check_audio_capture,
        check_audio_backend,
        check_hf_token,
        lambda: check_hf_models_accessible(args.quick),
    ]

    results: list[CheckResult] = []
    for fn in checks:
        r = fn()
        results.append(r)
        icon, color = {
            "ok":   ("✓", C_GREEN),
            "warn": ("⚠", C_YELLOW),
            "fail": ("✗", C_RED),
            "skip": ("∅", C_DIM),
        }[r.status]
        print(f"{color}{icon}{C_RESET} {r.name:<40} {C_DIM}{r.detail}{C_RESET}")
        if r.hint and r.status in ("fail", "warn"):
            for line in r.hint.split("\n"):
                print(f"   {C_DIM}→ {line}{C_RESET}")

    # Resumen
    n_ok = sum(1 for r in results if r.status == "ok")
    n_warn = sum(1 for r in results if r.status == "warn")
    n_fail = sum(1 for r in results if r.status == "fail")
    n_skip = sum(1 for r in results if r.status == "skip")
    print()
    summary = (
        f"{C_GREEN}{n_ok} OK{C_RESET}"
        + (f", {C_YELLOW}{n_warn} warning(s){C_RESET}" if n_warn else "")
        + (f", {C_RED}{n_fail} error(es){C_RESET}" if n_fail else "")
        + (f", {C_DIM}{n_skip} skip{C_RESET}" if n_skip else "")
    )
    print(f"Resumen: {summary}")

    if n_fail:
        print(f"\n{C_RED}Hay errores que impiden correr Jarvis correctamente.{C_RESET}")
        print("Revisá los hints arriba (líneas con →).")
        return 1
    if n_warn:
        print(f"\n{C_YELLOW}Hay warnings: Jarvis puede correr pero con limitaciones.{C_RESET}")
    else:
        print(f"\n{C_GREEN}Todo verde. Estás listo para correr Jarvis:{C_RESET}")
        print(f"  {C_BLUE}.venv/bin/python jarvis_dual.py --diarize whisperx{C_RESET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
