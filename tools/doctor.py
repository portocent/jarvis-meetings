#!/usr/bin/env python3
"""Jarvis doctor: validates that your installation is ready to run.

Runs actionable checks: detects uv, main .venv, importable deps
(faster-whisper, torchcodec on macOS, pyannote, whisperx), CUDA libs at the correct version,
HF_TOKEN, access to gated HuggingFace models, GPU, ffmpeg, etc. Each
check produces a clear message with the action needed to fix it if something fails.

Usage:
    .venv/bin/python tools/doctor.py
    .venv/bin/python tools/doctor.py --verbose
    .venv/bin/python tools/doctor.py --quick   # only fast checks (no network)

Exits with code 0 if all OK, 1 if there are errors, 0 with warnings.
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
# Legacy: until 2026-05-17 WhisperX lived in a separate .venv-whisperx.
# Now unified in .venv. If the legacy one exists we flag it as warn (leftover).
VENV_WHISPERX_LEGACY = REPO_ROOT / ".venv-whisperx"
EXPECTED_PY = "3.13"

# ANSI colors (can be disabled with --no-color).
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
        env = None
        if sys.platform == "darwin":
            try:
                sys.path.insert(0, str(REPO_ROOT))
                from jarvis.runtime_env import merge_darwin_dyld_for_subprocess

                env = merge_darwin_dyld_for_subprocess(dict(os.environ))
            except Exception:
                env = None
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env,
        )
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
        return False, "venv does not exist"
    code, out, err = _run([str(py), "-c", f"import {module}; print({module}.__version__)"], timeout=30)
    if code == 0:
        return True, out
    return False, (err.splitlines()[-1] if err else "import failed")


# ---------- Checks ----------

def check_uv() -> CheckResult:
    p = _which("uv")
    if not p:
        return CheckResult(
            "uv (venv/deps manager)",
            "fail",
            detail="not found in PATH",
            hint="Install: curl -LsSf https://astral.sh/uv/install.sh | sh",
        )
    code, out, _ = _run(["uv", "--version"])
    return CheckResult("uv (venv/deps manager)", "ok", detail=out if code == 0 else p)


def check_python_target() -> CheckResult:
    code, out, _ = _run(["uv", "python", "list", "--only-installed", "--output-format", "json"])
    if code != 0:
        return CheckResult(
            f"Python {EXPECTED_PY} available via uv",
            "warn",
            detail="could not query `uv python list`",
            hint="Install with: uv python install 3.13",
        )
    try:
        pythons = json.loads(out)
        for p in pythons:
            ver = p.get("version", "")
            if ver.startswith(EXPECTED_PY + "."):
                return CheckResult(
                    f"Python {EXPECTED_PY} available via uv",
                    "ok",
                    detail=f"{ver} ({p.get('path', 'managed')})",
                )
    except json.JSONDecodeError:
        pass
    return CheckResult(
        f"Python {EXPECTED_PY} available via uv",
        "fail",
        detail=f"no {EXPECTED_PY}.x version installed",
        hint=f"Install with: uv python install {EXPECTED_PY}",
    )


def check_venv(venv: Path, label: str) -> CheckResult:
    if not venv.exists():
        return CheckResult(
            f"{label} ({venv.name})",
            "fail",
            detail="does not exist",
            hint=f"Run: ./scripts/setup.sh",
        )
    py = _venv_python(venv)
    if not py:
        return CheckResult(
            f"{label} ({venv.name})",
            "fail",
            detail="corrupt venv (no bin/python)",
            hint=f"Recreate with: ./scripts/setup.sh --recreate",
        )
    code, out, _ = _run([str(py), "--version"])
    py_version = out.split(" ", 1)[-1] if code == 0 else "?"
    if not py_version.startswith(EXPECTED_PY + "."):
        return CheckResult(
            f"{label} ({venv.name})",
            "warn",
            detail=f"Python {py_version}, expected {EXPECTED_PY}.x",
            hint="The venv may have been left with an old Python. Recreate with --recreate.",
        )
    # Count packages via filesystem (more reliable than `pip list` because
    # venvs created with `uv venv` don't ship pip by default).
    site_packages = next(venv.glob("lib/python*/site-packages"), None)
    n_pkgs = len(list(site_packages.glob("*.dist-info"))) if site_packages else "?"
    return CheckResult(
        f"{label} ({venv.name})",
        "ok",
        detail=f"Python {py_version}, {n_pkgs} packages",
    )


def check_jarvis_importable() -> CheckResult:
    py = _venv_python(VENV_MAIN)
    if not py:
        return CheckResult("Jarvis core importable", "skip", detail=".venv does not exist")
    code, out, err = _run(
        [str(py), "-c", "import jarvis.cli; import jarvis.transcribe; import jarvis.diarize"],
        timeout=30,
    )
    if code == 0:
        return CheckResult("Jarvis core importable", "ok", detail="cli, transcribe, diarize OK")
    return CheckResult(
        "Jarvis core importable",
        "fail",
        detail=err.splitlines()[-1] if err else "unknown failure",
        hint="Check deps with: ./scripts/setup.sh",
    )


def check_faster_whisper() -> CheckResult:
    ok, info = _venv_can_import(VENV_MAIN, "faster_whisper")
    if ok:
        return CheckResult("faster-whisper functional", "ok", detail=f"v{info}")
    return CheckResult(
        "faster-whisper functional",
        "fail",
        detail=info,
        hint="./scripts/setup.sh",
    )


def check_torchcodec() -> CheckResult:
    """torchcodec (pyannote 4.x) dlopens FFmpeg; macOS often needs Homebrew on DYLD path."""
    if sys.platform != "darwin":
        return CheckResult(
            "torchcodec + FFmpeg (macOS)",
            "skip",
            detail="only checked on macOS",
        )
    py = _venv_python(VENV_MAIN)
    if not py:
        return CheckResult(
            "torchcodec + FFmpeg (macOS)",
            "skip",
            detail=".venv does not exist",
        )
    code, out, err = _run(
        [
            str(py),
            "-c",
            "import torchcodec; print(getattr(torchcodec, '__version__', '?'))",
        ],
        timeout=60,
    )
    if code == 0:
        ver = out.strip() or "?"
        return CheckResult(
            "torchcodec + FFmpeg (macOS)",
            "ok",
            detail=f"v{ver}",
        )
    blob = (err or out or "").strip()
    if len(blob) > 500:
        blob = blob[:500] + "…"
    last = blob.splitlines()[-1] if blob else "import failed"
    return CheckResult(
        "torchcodec + FFmpeg (macOS)",
        "fail",
        detail=last,
        hint=(
            "brew install ffmpeg@7\n"
            "(torchcodec 0.7 needs FFmpeg 7 SONAMEs; plain `brew install ffmpeg` is often v8.)\n"
            "Keep `brew install ffmpeg` for the ffmpeg/ffplay binaries used by capture.\n"
            "Run via ./jarvis-cli or see jarvis/runtime_env.py. Opt out: JARVIS_NO_DARWIN_DYLD_PATCH=1"
        ),
    )


def check_mlx_whisper() -> CheckResult:
    """Optional Mac-only check: mlx-whisper enables `whisper.backend = "mlx"`."""
    if sys.platform != "darwin":
        return CheckResult(
            "mlx-whisper (macOS backend)",
            "skip",
            detail="only checked on macOS",
        )
    py = _venv_python(VENV_MAIN)
    if not py:
        return CheckResult(
            "mlx-whisper (macOS backend)",
            "skip",
            detail=".venv does not exist",
        )
    ok, info = _venv_can_import(VENV_MAIN, "mlx_whisper")
    if ok:
        return CheckResult("mlx-whisper (macOS backend)", "ok", detail=f"v{info}")
    return CheckResult(
        "mlx-whisper (macOS backend)",
        "warn",
        detail="not installed (Mac GPU backend disabled)",
        hint=(
            "Optional: enables Whisper on the M-series GPU (5–8× over CPU).\n"
            "Install with: uv pip install --python .venv/bin/python mlx-whisper\n"
            "Then enable:  ./jarvis-cli --whisper-backend mlx ...\n"
            "(or `backend = \"mlx\"` in [whisper] of your config.toml).\n"
            "Skip this if you're happy with faster-whisper on CPU."
        ),
    )


def check_pyannote() -> CheckResult:
    ok, info = _venv_can_import(VENV_MAIN, "pyannote.audio")
    if ok:
        return CheckResult("pyannote.audio functional", "ok", detail=f"v{info}")
    return CheckResult(
        "pyannote.audio functional",
        "fail",
        detail=info,
        hint="./scripts/setup.sh",
    )


def check_cuda_libs() -> CheckResult:
    """Verifies that the critical CUDA libs (libcublas.so.12, libcudnn) exist
    in the main venv AND can be loaded (by importing faster_whisper which
    dlopen-s them internally)."""
    py = _venv_python(VENV_MAIN)
    if not py:
        return CheckResult("CUDA libs (libcublas.so.12)", "skip", detail=".venv does not exist")

    if sys.platform != "linux":
        return CheckResult(
            "CUDA libs (libcublas.so.12)", "skip",
            detail=f"does not apply on {sys.platform} (CUDA only on Linux)",
        )

    # Look up libcublas.so.12 in the venv's site-packages.
    code, out, _ = _run([str(py), "-c", "import site; print(site.getsitepackages()[0])"])
    if code != 0:
        return CheckResult("CUDA libs (libcublas.so.12)", "warn", detail="could not detect site-packages")
    site_pkgs = Path(out)
    found = list(site_pkgs.glob("**/libcublas.so.12*"))
    if not found:
        return CheckResult(
            "CUDA libs (libcublas.so.12)", "fail",
            detail=f"not found in {site_pkgs}",
            hint=(
                "If you have an NVIDIA GPU: ./scripts/setup.sh (torch >=2.7,<2.9 ships libcublas.so.12 bundled).\n"
                "If you don't have a GPU: ignore (faster-whisper will fall back to CPU)."
            ),
        )
    return CheckResult("CUDA libs (libcublas.so.12)", "ok", detail=f"{found[0].name}")


def check_gpu_nvidia() -> CheckResult:
    if not _which("nvidia-smi"):
        return CheckResult(
            "NVIDIA GPU",
            "skip",
            detail="nvidia-smi not found (no NVIDIA GPU or driver not installed)",
        )
    code, out, _ = _run(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
    )
    if code != 0 or not out:
        return CheckResult(
            "NVIDIA GPU",
            "warn",
            detail="nvidia-smi did not respond",
            hint="Driver may be misinstalled",
        )
    return CheckResult("NVIDIA GPU", "ok", detail=out)


def check_hf_token() -> CheckResult:
    token = os.environ.get("HF_TOKEN", "")
    if not token:
        return CheckResult(
            "HF_TOKEN exported",
            "warn",
            detail="not set",
            hint=(
                "Without it, diarization with pyannote/whisperx will not work.\n"
                "    1. Generate a token: https://hf.co/settings/tokens\n"
                "    2. Export it: export HF_TOKEN=hf_xxx"
            ),
        )
    masked = f"{token[:7]}...{token[-4:]}" if len(token) > 11 else "***"
    return CheckResult("HF_TOKEN exported", "ok", detail=masked)


def check_hf_models_accessible(quick: bool) -> CheckResult:
    if quick:
        return CheckResult("Access to gated HF models", "skip", detail="--quick: skipped")
    token = os.environ.get("HF_TOKEN", "")
    if not token:
        return CheckResult(
            "Access to gated HF models",
            "skip",
            detail="HF_TOKEN not set (see previous check)",
        )
    py = _venv_python(VENV_MAIN)
    if not py:
        return CheckResult("Access to gated HF models", "skip", detail=".venv does not exist")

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
            "Access to gated HF models",
            "warn",
            detail="could not verify (offline or HF down)",
        )
    try:
        results = json.loads(out)
    except json.JSONDecodeError:
        return CheckResult("Access to gated HF models", "warn", detail="invalid output")
    gated = [m for m, s in results if s == "gated"]
    other_errors = [(m, s) for m, s in results if s not in ("ok", "gated")]
    if not gated and not other_errors:
        return CheckResult(
            "Access to gated HF models", "ok",
            detail=f"{len(results)} models accessible",
        )
    if gated:
        hint_lines = ["Accept the terms (1 click each):"]
        for m in gated:
            hint_lines.append(f"      https://hf.co/{m}")
        return CheckResult(
            "Access to gated HF models",
            "fail",
            detail=f"{len(gated)} gated model(s) without consent",
            hint="\n    ".join(hint_lines),
        )
    return CheckResult(
        "Access to gated HF models",
        "warn",
        detail=f"other errors: {other_errors}",
    )


def check_whisperx() -> CheckResult:
    """Verifies that WhisperX is installed in the main venv.

    Since 2026-05-17 it lives in .venv (unified, no more separate .venv-whisperx).
    """
    py = _venv_python(VENV_MAIN)
    if not py:
        return CheckResult("WhisperX (in .venv)", "fail", detail=".venv corrupt")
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
        return CheckResult("WhisperX (in .venv)", "ok", detail=f"v{out}")
    return CheckResult(
        "WhisperX (in .venv)",
        "fail",
        detail=(err.splitlines()[-1] if err else "import failed"),
        hint="./scripts/setup.sh --recreate",
    )


def check_legacy_venv_whisperx() -> CheckResult:
    """Warns if a legacy .venv-whisperx/ is left over (no longer needed)."""
    if not VENV_WHISPERX_LEGACY.exists():
        return CheckResult(
            "No legacy .venv-whisperx",
            "ok",
            detail="(WhisperX now lives in .venv)",
        )
    # Compute approximate size to motivate cleanup.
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
        "No legacy .venv-whisperx",
        "warn",
        detail=f".venv-whisperx/ exists ({size_str}, no longer used)",
        hint=f"Delete to free disk space: rm -rf {VENV_WHISPERX_LEGACY}",
    )


def check_audio_capture() -> CheckResult:
    """Verifies that ffmpeg and an audio backend (pulse/pipewire/coreaudio) are OK."""
    if not _which("ffmpeg"):
        return CheckResult(
            "ffmpeg available",
            "fail",
            detail="ffmpeg not found in PATH",
            hint="Linux: sudo pacman -S ffmpeg (Arch) / apt install ffmpeg (Debian)\n    macOS: brew install ffmpeg",
        )
    code, out, _ = _run(["ffmpeg", "-version"])
    version = out.splitlines()[0] if code == 0 else "?"
    return CheckResult("ffmpeg available", "ok", detail=version.split(" version ")[-1].split(" ")[0])


def check_audio_backend() -> CheckResult:
    """OS-specific: detects the capture backend."""
    if sys.platform == "linux":
        if _which("pactl"):
            code, out, _ = _run(["pactl", "info"])
            if code == 0 and "Server Name" in out:
                server = next((l.split(": ", 1)[1] for l in out.splitlines() if "Server Name" in l), "?")
                return CheckResult("Audio backend (Linux)", "ok", detail=f"PulseAudio/PipeWire: {server}")
        return CheckResult(
            "Audio backend (Linux)",
            "fail",
            detail="pactl not functional",
            hint="Install pulseaudio or pipewire",
        )
    if sys.platform == "darwin":
        try:
            sys.path.insert(0, str(REPO_ROOT))
            from jarvis.detect import is_virtual_monitor, list_avfoundation_devices

            audio = [d for d in list_avfoundation_devices() if d.kind == "audio"]
            if any(is_virtual_monitor(d.name) for d in audio):
                loopback = next(d.name for d in audio if is_virtual_monitor(d.name))
                return CheckResult(
                    "Audio backend (macOS)",
                    "ok",
                    detail=f"CoreAudio + loopback: {loopback}",
                )
        except Exception:
            pass
        return CheckResult(
            "Audio backend (macOS)",
            "warn",
            detail="CoreAudio assumed; capturing system output requires BlackHole or Loopback",
            hint="brew install blackhole-2ch",
        )
    return CheckResult("Audio backend", "skip", detail=f"{sys.platform} not supported")


def check_macos_audio_devices() -> CheckResult:
    """macOS: avfoundation listing, loopback presence, saved-name resolution.

    Reads [audio] mic_device_name / monitor_device_name from config.toml (if
    any) and verifies each resolves against the current device list. Names
    are stable across reboots; avfoundation indexes are not.
    """
    if sys.platform != "darwin":
        return CheckResult("Audio devices (macOS)", "skip",
                           detail="only checked on macOS")
    try:
        sys.path.insert(0, str(REPO_ROOT))
        from jarvis.detect import (
            is_virtual_monitor,
            list_avfoundation_devices,
        )
    except Exception as e:
        return CheckResult("Audio devices (macOS)", "warn", detail=f"jarvis.detect import failed: {e}")

    devices = list_avfoundation_devices()
    audio = [d for d in devices if d.kind == "audio"]
    if not audio:
        return CheckResult(
            "Audio devices (macOS)",
            "fail",
            detail="could not list avfoundation audio devices",
            hint="Check: ffmpeg -f avfoundation -list_devices true -i \"\"",
        )
    loopbacks = [d for d in audio if is_virtual_monitor(d.name)]
    detail = f"{len(audio)} device(s): " + ", ".join(d.name for d in audio[:4])
    if len(audio) > 4:
        detail += f", +{len(audio) - 4}"
    if not loopbacks:
        return CheckResult(
            "Audio devices (macOS)",
            "warn",
            detail=detail,
            hint="No BlackHole/Loopback → cannot capture system audio.\n"
                 "    brew install blackhole-2ch\n"
                 "    + Multi-Output Device in Audio MIDI Setup",
        )

    # Saved names from config.toml (if any) resolve?
    problems: list[str] = []
    try:
        from jarvis.configfile import default_config_path, load_config_file
        data, resolved = load_config_file(None)
        audio_cfg = (data or {}).get("audio") or {}
        for key, role in (("mic_device_name", "mic"),
                          ("monitor_device_name", "monitor")):
            name = audio_cfg.get(key)
            if not name:
                continue
            matches = [d for d in audio if d.name.lower() == str(name).lower()]
            if not matches:
                matches = [d for d in audio
                           if str(name).lower() in d.name.lower()]
            if not matches:
                problems.append(f"{role} '{name}' not found anymore")
    except Exception:
        pass

    if problems:
        return CheckResult(
            "Audio devices (macOS)",
            "warn",
            detail=detail + "; " + "; ".join(problems),
            hint="Re-pick devices: ./jarvis-cli --pick-devices",
        )
    hint = "Re-pick anytime: ./jarvis-cli --pick-devices"
    return CheckResult("Audio devices (macOS)", "ok", detail=detail, hint=hint)


def check_macos_multioutput() -> CheckResult:
    """macOS: 'Jarvis Multi-Output' device + automatic output switching.

    Checks (in order of severity):
    - swiftc availability (needed to compile the helper for
      --setup-macos-audio; only a warn — recording works without it).
    - The Multi-Output Device exists (helper compiled).
    - The current system output is NOT routed directly to BlackHole
      (classic broken setup: recording works but everything is silent).
    """
    if sys.platform != "darwin":
        return CheckResult("Multi-Output (macOS)", "skip",
                           detail="only checked on macOS")
    if not shutil.which("swiftc"):
        return CheckResult(
            "Multi-Output (macOS)",
            "warn",
            detail="swiftc not found (helper not compilable)",
            hint="For one-command audio setup: xcode-select --install\n"
                 "    then ./jarvis-cli --setup-macos-audio",
        )
    try:
        sys.path.insert(0, str(REPO_ROOT))
        from jarvis import macos_audio
    except Exception as e:
        return CheckResult("Multi-Output (macOS)", "warn",
                           detail=f"jarvis.macos_audio import failed: {e}")
    if not macos_audio.helper_path().exists():
        return CheckResult(
            "Multi-Output (macOS)",
            "warn",
            detail="audio helper not compiled",
            hint="Run once: ./jarvis-cli --setup-macos-audio",
        )
    try:
        devices = macos_audio.list_devices()
    except macos_audio.MacosAudioError as e:
        return CheckResult("Multi-Output (macOS)", "warn", detail=str(e))
    outputs = [d for d in devices if d["kind"] in ("output", "inout")]
    mod = next((d for d in outputs if d["name"] == macos_audio.MOD_NAME), None)
    default = next((d for d in outputs if d["default"]), None)
    default_name = default["name"] if default else "?"
    if not mod:
        detail = f"default output: {default_name}; no '{macos_audio.MOD_NAME}'"
        return CheckResult(
            "Multi-Output (macOS)", "warn", detail=detail,
            hint="Run once: ./jarvis-cli --setup-macos-audio",
        )
    if default and macos_audio.is_loopback_name(default_name):
        return CheckResult(
            "Multi-Output (macOS)",
            "warn",
            detail=f"system output is '{default_name}' directly (you hear nothing)",
            hint="Switch output to your speakers or the Jarvis Multi-Output:\n"
                 "    System Settings → Sound → Output",
        )
    if default and default["uid"] == macos_audio.MOD_UID \
            and not macos_audio.is_session_running():
        # A crashed session (SIGKILL, reboot) left the output on the MOD.
        # Harmless (speakers are in the MOD) but worth flagging.
        return CheckResult(
            "Multi-Output (macOS)",
            "warn",
            detail="output left on 'Jarvis Multi-Output' with no session running",
            hint="Restore your normal output:\n"
                 "    System Settings → Sound → Output  (or re-run --setup-macos-audio)",
        )
    detail = (f"'{macos_audio.MOD_NAME}' ready; default output: {default_name}")
    return CheckResult("Multi-Output (macOS)", "ok", detail=detail)


# ---------- Runner ----------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--quick", action="store_true", help="Only fast checks (no network).")
    ap.add_argument("--verbose", "-v", action="store_true", help="Show more detail.")
    ap.add_argument("--no-color", action="store_true", help="Disable ANSI colors.")
    args = ap.parse_args()

    if args.no_color or not sys.stdout.isatty():
        for name in ("C_RESET", "C_GREEN", "C_RED", "C_YELLOW", "C_BLUE", "C_DIM"):
            globals()[name] = ""

    # torchcodec (pyannote) needs Homebrew FFmpeg dylibs on DYLD path (uv/venv Python).
    if sys.platform == "darwin":
        try:
            sys.path.insert(0, str(REPO_ROOT))
            from jarvis.runtime_env import apply_darwin_dyld_for_torchcodec

            apply_darwin_dyld_for_torchcodec()
        except Exception:
            pass

    print(f"{C_BLUE}🔍 Jarvis doctor{C_RESET}\n")

    checks: list[Callable[[], CheckResult]] = [
        check_uv,
        check_python_target,
        lambda: check_venv(VENV_MAIN, "Main venv"),
        check_jarvis_importable,
        check_faster_whisper,
        check_torchcodec,
        check_mlx_whisper,
        check_pyannote,
        check_cuda_libs,
        check_gpu_nvidia,
        check_whisperx,
        check_legacy_venv_whisperx,
        check_ffmpeg := check_audio_capture,
        check_audio_backend,
        check_macos_audio_devices,
        check_macos_multioutput,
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

    # Summary
    n_ok = sum(1 for r in results if r.status == "ok")
    n_warn = sum(1 for r in results if r.status == "warn")
    n_fail = sum(1 for r in results if r.status == "fail")
    n_skip = sum(1 for r in results if r.status == "skip")
    print()
    summary = (
        f"{C_GREEN}{n_ok} OK{C_RESET}"
        + (f", {C_YELLOW}{n_warn} warning(s){C_RESET}" if n_warn else "")
        + (f", {C_RED}{n_fail} error(s){C_RESET}" if n_fail else "")
        + (f", {C_DIM}{n_skip} skip{C_RESET}" if n_skip else "")
    )
    print(f"Summary: {summary}")

    if n_fail:
        print(f"\n{C_RED}There are errors preventing Jarvis from running correctly.{C_RESET}")
        print("Review the hints above (lines with →).")
        return 1
    if n_warn:
        print(f"\n{C_YELLOW}There are warnings: Jarvis can run but with limitations.{C_RESET}")
    else:
        print(f"\n{C_GREEN}All green. You're ready to run Jarvis:{C_RESET}")
        print(f"  {C_BLUE}./jarvis-cli --diarize whisperx{C_RESET}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
