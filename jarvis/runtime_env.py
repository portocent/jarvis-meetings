"""Process-wide environment tweaks before heavy native deps load.

`pyannote.audio` 4.x pulls in `torchcodec`, whose extension links against
FFmpeg shared libraries (libavcodec, libavutil, …). On macOS:

1. **ABI:** ``torchcodec`` 0.7.x (pinned by WhisperX on Darwin) expects
   **FFmpeg 7** SONAMEs (e.g. ``libavutil.59``). The default Homebrew ``ffmpeg``
   formula is often **FFmpeg 8** (``libavutil.60``), which does not satisfy
   those loads. Install the keg-only FFmpeg 7 libs::

       brew install ffmpeg@7

2. **Linker search path:** ``libtorchcodec`` uses ``@rpath`` to libavutil.
   Set **both** ``DYLD_LIBRARY_PATH`` and ``DYLD_FALLBACK_LIBRARY_PATH`` to
   include ``$(brew --prefix ffmpeg@7)/lib`` first, then generic Homebrew
   ``lib`` dirs. Many macOS Pythons strip ``DYLD_*`` from ``os.environ`` at
   startup, so ``./jarvis-cli`` exports them **before** ``exec``; subprocess
   runners use `merge_darwin_dyld_for_subprocess`.

3. **Duplicate Objective-C classes (``AVFFrameReceiver``, ``AVFAudioReceiver``)**:
   one process often loads **two** FFmpeg AVFoundation bridges — PyAV's
   bundled ``libavdevice`` (via **faster-whisper**) and Homebrew's
   ``libavdevice`` (via ``DYLD_LIBRARY_PATH`` for **torchcodec**). macOS then
   warns that the same ObjC class exists in both dylibs. This is **expected**
   and usually **harmless**; disabling the DYLD patch tends to break torchcodec
   instead of fixing the duplicate.

Opt out: ``export JARVIS_NO_DARWIN_DYLD_PATCH=1``
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def _prepend_unique_path_var(key: str, prefixes: list[str]) -> None:
    cur = os.environ.get(key, "")
    parts = [x for x in cur.split(":") if x]
    merged: list[str] = []
    seen: set[str] = set()
    for p in prefixes + parts:
        if p not in seen:
            seen.add(p)
            merged.append(p)
    os.environ[key] = ":".join(merged)


def _ffmpeg7_keg_lib_dirs() -> list[str]:
    """Homebrew ``ffmpeg@7`` (keg-only): libavutil.59 etc. for torchcodec 0.7."""
    found: list[str] = []
    seen: set[str] = set()
    candidates: list[Path] = []

    try:
        r = subprocess.run(
            ["brew", "--prefix", "ffmpeg@7"],
            capture_output=True,
            text=True,
            timeout=6,
            check=False,
        )
        if r.returncode == 0:
            p = Path(r.stdout.strip()) / "lib"
            if p.is_dir():
                candidates.append(p)
    except (OSError, subprocess.SubprocessError):
        pass

    candidates.extend(
        (
            Path("/opt/homebrew/opt/ffmpeg@7/lib"),
            Path("/usr/local/opt/ffmpeg@7/lib"),
        )
    )

    for p in candidates:
        s = str(p)
        if p.is_dir() and s not in seen:
            seen.add(s)
            found.append(s)
    return found


def _generic_homebrew_lib_dirs() -> list[str]:
    dirs: list[str] = []
    for p in ("/opt/homebrew/lib", "/usr/local/lib"):
        if Path(p).is_dir():
            dirs.append(p)
    return dirs


def _darwin_dyld_prefixes() -> list[str]:
    """ffmpeg@7 must come *before* generic ``lib`` (which may only have FFmpeg 8)."""
    return _ffmpeg7_keg_lib_dirs() + _generic_homebrew_lib_dirs()


def apply_darwin_dyld_for_torchcodec() -> None:
    """Mutate ``os.environ`` so ``libtorchcodec`` can dlopen FFmpeg on macOS."""
    if sys.platform != "darwin":
        return
    flag = os.environ.get("JARVIS_NO_DARWIN_DYLD_PATCH", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return
    extra = _darwin_dyld_prefixes()
    if not extra:
        return
    # libtorchcodec resolves @rpath/libavutil via DYLD_LIBRARY_PATH on macOS;
    # DYLD_FALLBACK_LIBRARY_PATH alone is often insufficient.
    _prepend_unique_path_var("DYLD_LIBRARY_PATH", extra)
    _prepend_unique_path_var("DYLD_FALLBACK_LIBRARY_PATH", extra)


def merge_darwin_dyld_for_subprocess(env: dict[str, str]) -> dict[str, str]:
    """Copy *env* with FFmpeg / Homebrew dirs for ``torchcodec`` child processes.

    Some macOS Python builds strip ``DYLD_*`` from the interpreter's
    ``os.environ`` at startup, so mutating the parent is unreliable. Pass the
    result as ``subprocess.run(..., env=…)`` so the **child** sees paths at
    exec time (WhisperX runner, doctor checks).
    """
    if sys.platform != "darwin":
        return dict(env)
    flag = env.get("JARVIS_NO_DARWIN_DYLD_PATCH", "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return dict(env)
    out = dict(env)
    prefixes = _darwin_dyld_prefixes()
    if not prefixes:
        return out
    for key in ("DYLD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH"):
        cur = out.get(key, "")
        parts = [x for x in cur.split(":") if x]
        merged: list[str] = []
        seen: set[str] = set()
        for p in prefixes + parts:
            if p not in seen:
                seen.add(p)
                merged.append(p)
        out[key] = ":".join(merged)
    return out


def hf_hub_cache_dir() -> Path:
    """The Hugging Face hub cache folder, in `huggingface_hub`'s own order.

    Not imported from `huggingface_hub`: importing it early freezes
    `HF_HUB_OFFLINE` before the runner decides whether to go online.
    """
    if os.environ.get("HF_HUB_CACHE"):
        return Path(os.environ["HF_HUB_CACHE"]).expanduser()
    if os.environ.get("HF_HOME"):
        return Path(os.environ["HF_HOME"]).expanduser() / "hub"
    return Path.home() / ".cache" / "huggingface" / "hub"
