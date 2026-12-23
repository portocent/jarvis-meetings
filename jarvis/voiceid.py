"""Automatic voice fingerprinting (Roadmap §3.9 Block B).

Cross-session speaker recognition by voice-print centroids. Once a person
has been labeled in a few sessions, Jarvis can match their voice in NEW
sessions and pre-fill ``<id>.speakers.toml`` automatically, removing the
manual `SPEAKER_XX → name` step.

Design — independent of diarization backend and device
======================================================

Both diarization backends (`PyannoteDiarizer` on CUDA/CPU and
`WhisperXDiarizer` via subprocess) converge, at session close, on the SAME
artifact: segments whose ``speaker == "others"`` carry a
``speaker_id = "SPEAKER_XX"`` label, plus a ``<id>.others.wav`` master WAV
on disk and the ``<id>.json``.

So voice fingerprinting is modeled as a **post-diarization primitive** that
operates on ``(others.wav, intervals-per-speaker_id)`` reconstructed from
the segments. It does not care whether pyannote or WhisperX ran, nor on
which device. The embedding model itself is small and runs on CPU by
default (seconds over minutes of cropped audio), so it never fights the
diarizer for VRAM — important for Macs and GPU-less PCs.

Storage (``~/.config/jarvis/voices/``)
======================================

  - ``voices.json``  — manifest: ``{version, model, dim, people: {slug:
    {n_samples, first_enrolled, updated}}}``. Hand-inspectable.
  - ``<slug>.npy``   — one normalized centroid (float32) per person.
  - ``Person.voice_id`` (in ``people.toml``) is set to the slug on enroll,
    bridging the people catalog to the voice store.

A **model-consistency guard** lives in the manifest (``model`` + ``dim``):
centroids from one embedding model are meaningless against another, so
matching is disabled with a clear message when the configured model
differs, and enrolling into a foreign-model store requires
``--learn-voices --rebuild``.

This module never hard-depends on `pyannote.audio` at import time: the
embedder is loaded lazily and every model path is guarded so that a missing
dependency / HF token degrades to "no fingerprinting" rather than crashing
the recording.
"""

from __future__ import annotations

import datetime
import json
import os
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

    from .config import Config, VoiceIdConfig
    from .people import Person


MANIFEST_NAME = "voices.json"
STORE_VERSION = 1

# Sidecar written per session with the match results, so the interactive
# labeler can surface medium-confidence suggestions without recomputing.
VOICEID_SIDECAR_SUFFIX = ".voiceid.json"

# A fingerprint built from this many crops or fewer is weak evidence: on a long
# 1-on-1 the selection budget can be spent on a couple of atypical monologues
# (see tools/eval_voiceid_selection.py), which lands every candidate score low.
THIN_EVIDENCE_CROPS = 3

# Shared with the WhisperX runner (`tools/run_whisperx.py`): a per-repo map of
# `{repo_id: unix_ts}` recording the last time we verified a model online. Lets
# the embedding model honor the SAME "check Hugging Face at most once a month"
# policy as the diarization models — within the window we set HF_HUB_OFFLINE=1
# and use only the local cache (zero outbound HTTP).
_HF_LAST_CHECK_FILE = Path.home() / ".cache" / "jarvis" / "hf_last_check.json"


# ---------------------------------------------------------------------------
# Pure math helpers (numpy) — unit-testable without pyannote/torch/audio.
# ---------------------------------------------------------------------------


def _np():
    """Import numpy lazily so importing this module is cheap and safe."""
    import numpy as np

    return np


def normalize(vec: np.ndarray) -> np.ndarray:
    """Return the L2-normalized vector (float32). Zero vectors pass through."""
    np = _np()
    v = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(v))
    if norm <= 1e-12:
        return v
    return (v / norm).astype(np.float32)


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    """Cosine similarity in [-1, 1]. Robust to non-normalized inputs."""
    np = _np()
    a = np.asarray(a, dtype=np.float32).reshape(-1)
    b = np.asarray(b, dtype=np.float32).reshape(-1)
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


# ---------------------------------------------------------------------------
# Voice store (manifest + per-person centroid .npy)
# ---------------------------------------------------------------------------


def default_voices_dir() -> Path:
    """``~/.config/jarvis/voices/`` (XDG-aware, next to ``people.toml``)."""
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "jarvis" / "voices"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "jarvis" / "voices"


class VoiceStoreModelMismatch(RuntimeError):
    """Raised when the configured embedding model differs from the store's."""


@dataclass
class _Entry:
    slug: str
    n_samples: int
    first_enrolled: str
    updated: str


class VoiceStore:
    """On-disk catalog of per-person voice centroids.

    The manifest (``voices.json``) tracks bookkeeping (model, dim, per-person
    sample counts). The actual centroid vectors live in sibling ``<slug>.npy``
    files, loaded lazily on first access.
    """

    def __init__(self, store_dir: Path) -> None:
        self.dir = store_dir
        self.model: str = ""
        self.dim: int = 0
        self.entries: dict[str, _Entry] = {}
        self._centroids: dict[str, np.ndarray] = {}
        self._loaded = False

    # ----- load / save -----

    @property
    def manifest_path(self) -> Path:
        return self.dir / MANIFEST_NAME

    def load(self) -> VoiceStore:
        """Read the manifest (centroids are loaded lazily). Never raises."""
        self.entries = {}
        self._centroids = {}
        self.model = ""
        self.dim = 0
        self._loaded = True
        path = self.manifest_path
        if not path.exists():
            return self
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self
        if not isinstance(data, dict):
            return self
        self.model = str(data.get("model", "") or "")
        try:
            self.dim = int(data.get("dim", 0) or 0)
        except (TypeError, ValueError):
            self.dim = 0
        people = data.get("people", {})
        if isinstance(people, dict):
            for slug, meta in people.items():
                if not isinstance(slug, str) or not isinstance(meta, dict):
                    continue
                self.entries[slug] = _Entry(
                    slug=slug,
                    n_samples=int(meta.get("n_samples", 0) or 0),
                    first_enrolled=str(meta.get("first_enrolled", "") or ""),
                    updated=str(meta.get("updated", "") or ""),
                )
        return self

    def _ensure_loaded(self) -> None:
        if not self._loaded:
            self.load()

    def save(self) -> Path:
        """Atomically persist manifest + every centroid .npy."""
        np = _np()
        self.dir.mkdir(parents=True, exist_ok=True)
        # Persist centroids first so the manifest never references a missing file.
        for slug, vec in self._centroids.items():
            npy = self.dir / f"{slug}.npy"
            tmp = self.dir / f"{slug}.npy.tmp"
            # Use a file handle so numpy does NOT append a second ".npy" to
            # the temp filename (np.save(path) auto-appends; np.save(fh) does not).
            with open(tmp, "wb") as fh:
                np.save(fh, np.asarray(vec, dtype=np.float32))
            tmp.replace(npy)
        manifest = {
            "version": STORE_VERSION,
            "model": self.model,
            "dim": int(self.dim),
            "updated": _today(),
            "people": {
                slug: {
                    "n_samples": e.n_samples,
                    "first_enrolled": e.first_enrolled,
                    "updated": e.updated,
                }
                for slug, e in sorted(
                    self.entries.items(), key=lambda kv: -kv[1].n_samples
                )
            },
        }
        tmp = self.manifest_path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(self.manifest_path)
        return self.manifest_path

    # ----- introspection -----

    def is_empty(self) -> bool:
        self._ensure_loaded()
        return not self.entries

    def slugs(self) -> list[str]:
        self._ensure_loaded()
        return list(self.entries.keys())

    def centroid(self, slug: str) -> np.ndarray | None:
        """Return the (normalized) centroid for ``slug``, loading the .npy lazily."""
        self._ensure_loaded()
        if slug in self._centroids:
            return self._centroids[slug]
        npy = self.dir / f"{slug}.npy"
        if not npy.exists():
            return None
        try:
            np = _np()
            vec = np.load(npy)
        except (OSError, ValueError):
            return None
        vec = normalize(vec)
        self._centroids[slug] = vec
        return vec

    # ----- model guard -----

    def check_model(self, model: str, dim: int | None = None) -> None:
        """Raise ``VoiceStoreModelMismatch`` if ``model`` is incompatible.

        A fresh / empty store has no model yet and accepts anything (the
        first enroll stamps it). Once stamped, mixing models is refused.
        """
        self._ensure_loaded()
        if self.is_empty() and not self.model:
            return
        if self.model and model and self.model != model:
            raise VoiceStoreModelMismatch(
                f"voice store was built with embedding model '{self.model}' "
                f"but the config requests '{model}'. Centroids are not "
                f"comparable across models. Run:\n"
                f"    ./jarvis-cli --learn-voices --rebuild\n"
                f"to rebuild the store with the new model."
            )
        if dim and self.dim and dim != self.dim:
            raise VoiceStoreModelMismatch(
                f"voice store dimension ({self.dim}) != embedding dimension "
                f"({dim}). Run `--learn-voices --rebuild`."
            )

    # ----- mutation -----

    def enroll(self, slug: str, vec: np.ndarray, *, model: str = "") -> None:
        """Add ``vec`` to ``slug``'s centroid (running mean of unit vectors).

        The new centroid is ``normalize(old_centroid * n + new_unit_vec)``,
        which keeps the direction as the mean of all enrolled session
        vectors without storing each one.
        """
        self._ensure_loaded()
        v = normalize(vec)
        if model and not self.model:
            self.model = model
        if not self.dim:
            self.dim = int(v.shape[0])
        today = _today()
        if slug in self.entries and self.centroid(slug) is not None:
            c = self._centroids[slug]
            n = self.entries[slug].n_samples
            merged = normalize(c * float(n) + v)
            self._centroids[slug] = merged
            self.entries[slug].n_samples = n + 1
            self.entries[slug].updated = today
        else:
            self._centroids[slug] = v
            self.entries[slug] = _Entry(
                slug=slug, n_samples=1, first_enrolled=today, updated=today
            )

    def forget(self, slug: str) -> bool:
        """Drop a person's enrollment (manifest entry + .npy). Returns True if removed."""
        self._ensure_loaded()
        removed = self.entries.pop(slug, None) is not None
        self._centroids.pop(slug, None)
        npy = self.dir / f"{slug}.npy"
        try:
            if npy.exists():
                npy.unlink()
        except OSError:
            pass
        return removed

    def clear(self) -> None:
        """Wipe the whole store (used by ``--learn-voices --rebuild``)."""
        self._ensure_loaded()
        for slug in list(self.entries.keys()):
            npy = self.dir / f"{slug}.npy"
            try:
                if npy.exists():
                    npy.unlink()
            except OSError:
                pass
        self.entries = {}
        self._centroids = {}
        self.model = ""
        self.dim = 0

    # ----- matching -----

    def match(self, vec: np.ndarray) -> tuple[str | None, float]:
        """Return ``(best_slug, cosine_score)`` for ``vec`` (or ``(None, 0.0)``)."""
        self._ensure_loaded()
        v = normalize(vec)
        best_slug: str | None = None
        best_score = -1.0
        for slug in self.entries:
            c = self.centroid(slug)
            if c is None:
                continue
            score = cosine(v, c)
            if score > best_score:
                best_score = score
                best_slug = slug
        if best_slug is None:
            return (None, 0.0)
        return (best_slug, max(0.0, best_score))


def _today() -> str:
    return datetime.date.today().isoformat()


# ---------------------------------------------------------------------------
# Speaker interval reconstruction (backend / device agnostic)
# ---------------------------------------------------------------------------


def _seg_fields(seg: Any) -> tuple[str, float, float, str | None]:
    """Extract ``(role, start, end, speaker_id)`` from a segment (object or dict)."""
    if isinstance(seg, dict):
        role = str(seg.get("speaker", "others"))
        start = float(seg.get("start", 0.0) or 0.0)
        end = float(seg.get("end", 0.0) or 0.0)
        sid = seg.get("speaker_id")
        return role, start, end, (str(sid) if sid else None)
    role = str(getattr(seg, "speaker", "others"))
    start = float(getattr(seg, "start", 0.0) or 0.0)
    end = float(getattr(seg, "end", 0.0) or 0.0)
    sid = getattr(seg, "speaker_id", None)
    return role, start, end, (str(sid) if sid else None)


def speaker_intervals_from_segments(
    segments: Iterable[Any],
    *,
    role: str = "others",
    min_seconds: float = 3.0,
) -> dict[str, list[tuple[float, float]]]:
    """Group ``[(start, end), ...]`` per ``speaker_id`` for one role.

    Accepts either `TranscribedSegment` objects or JSON dicts. Clusters whose
    total audio is below ``min_seconds`` are dropped (too little signal to
    fingerprint reliably).
    """
    by_id: dict[str, list[tuple[float, float]]] = {}
    for seg in segments:
        seg_role, start, end, sid = _seg_fields(seg)
        if seg_role != role or not sid:
            continue
        if end <= start:
            continue
        by_id.setdefault(sid, []).append((start, end))
    out: dict[str, list[tuple[float, float]]] = {}
    for sid, intervals in by_id.items():
        total = sum(e - s for s, e in intervals)
        if total < min_seconds:
            continue
        intervals.sort(key=lambda iv: -(iv[1] - iv[0]))
        out[sid] = intervals
    return out


# ---------------------------------------------------------------------------
# Voice embedder (lazy pyannote Inference, CPU-by-default, defensive)
# ---------------------------------------------------------------------------


def _hf_cache_dir_for(repo_id: str) -> Path:
    """Local cache directory `huggingface_hub` uses for a given repo."""
    from .runtime_env import hf_hub_cache_dir

    return hf_hub_cache_dir() / f"models--{repo_id.replace('/', '--')}"


def _is_repo_cached(repo_id: str) -> bool:
    """True if `repo_id` has at least one snapshot on disk (something to load
    offline). Exact integrity is left to huggingface_hub at load time."""
    snap = _hf_cache_dir_for(repo_id) / "snapshots"
    try:
        return snap.is_dir() and any(snap.iterdir())
    except OSError:
        return False


def _read_hf_last_check() -> dict:
    try:
        return json.loads(_HF_LAST_CHECK_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _record_hf_check(repo_id: str) -> None:
    """Persist a fresh "verified online" timestamp for `repo_id` (best-effort)."""
    import time

    data = _read_hf_last_check()
    data[repo_id] = time.time()
    try:
        _HF_LAST_CHECK_FILE.parent.mkdir(parents=True, exist_ok=True)
        _HF_LAST_CHECK_FILE.write_text(
            json.dumps(data, indent=2, sort_keys=True), encoding="utf-8"
        )
    except OSError:
        pass


def _should_check_online(repo_id: str, update_days: int) -> tuple[bool, str]:
    """Whether loading `repo_id` should be allowed to contact Hugging Face.

    Mirrors the WhisperX runner policy: go online only if the model is not
    cached, was never verified, or its last check is older than
    ``update_days``. ``update_days <= 0`` disables the timer (always online).
    Returns ``(need_online, reason)``.
    """
    import time

    if update_days <= 0:
        return True, "update_check_days disabled (always check)"
    if not _is_repo_cached(repo_id):
        return True, f"{repo_id} not cached locally"
    last = float(_read_hf_last_check().get(repo_id, 0.0) or 0.0)
    if last <= 0:
        return True, f"{repo_id} never verified online"
    age_days = (time.time() - last) / 86400.0
    if age_days > update_days:
        return True, f"{repo_id} last checked {age_days:.0f}d ago (> {update_days}d)"
    return False, f"cached & checked within {update_days}d"


def _looks_like_network_or_auth_error(exc: BaseException) -> bool:
    """Heuristic: does this exception smell like a transient HF/network/auth
    failure (vs a real bug)? Used to decide whether to retry offline."""
    name = type(exc).__name__
    if any(
        k in name
        for k in ("HTTP", "Gated", "Repository", "Connection", "Timeout", "Offline")
    ):
        return True
    text = str(exc).lower()
    return any(
        k in text
        for k in ("connection", "timeout", "offline", "401", "403", "404", "gated")
    )


class VoiceEmbedder:
    """Lazily-loaded speaker-embedding model over cropped WAV regions.

    Uses `pyannote.audio` (already a Jarvis dependency). The model and HF
    token mirror the pyannote diarizer. The device defaults to CPU because
    embedding extraction is cheap and we want to avoid contending with the
    diarizer for GPU memory (and MPS is flaky on Mac, same caveat as the
    pyannote backend).
    """

    # Per-interval guards: skip too-short crops, cap how many we embed per
    # speaker (longest-first) so a 3h session does not embed 500 fragments.
    MIN_INTERVAL_S = 0.6
    MAX_INTERVALS = 12
    MAX_TOTAL_S = 60.0

    def __init__(self, cfg: VoiceIdConfig) -> None:
        self.cfg = cfg
        self._inference: Any = None
        self._dim: int | None = None
        self._device_used = "cpu"
        # Provenance of the last embed_speakers() call: speaker_id ->
        # (n_crops, total_seconds). Fingerprint quality depends heavily on how
        # much audio this was, so it is recorded in the sidecar and surfaced.
        self.last_crops: dict[str, tuple[int, float]] = {}

    @property
    def model_name(self) -> str:
        return self.cfg.model

    def _resolve_device(self) -> str:
        device = self.cfg.device
        if device != "auto":
            return device
        # Conservative default: CPU. Embedding a handful of crops is fast on
        # CPU and avoids OOM/contention with the diarizer; on Mac MPS is
        # unreliable for pyannote. Users who want CUDA can set it explicitly.
        return "cpu"

    @staticmethod
    def _force_offline() -> tuple:
        """Force huggingface_hub into offline mode for the duration of a model
        load and return a token to restore the previous state.

        Setting only the ``HF_HUB_OFFLINE`` env var is NOT enough in-process:
        ``huggingface_hub`` snapshots it into ``constants.HF_HUB_OFFLINE`` at
        import time, so if the library was already imported (e.g. diarization
        ran earlier in the same process) the env var is ignored. We therefore
        flip the module constant too. Returns ``(prev_env, prev_const)``.
        """
        prev_env = os.environ.get("HF_HUB_OFFLINE")
        os.environ["HF_HUB_OFFLINE"] = "1"
        prev_const = None
        try:
            from huggingface_hub import constants as _hf_const

            prev_const = getattr(_hf_const, "HF_HUB_OFFLINE", None)
            _hf_const.HF_HUB_OFFLINE = True
        except Exception:  # pragma: no cover - very old huggingface_hub
            prev_const = "__unset__"
        return prev_env, prev_const

    @staticmethod
    def _restore_offline(state: tuple | None) -> None:
        """Restore the HF offline env var + module constant captured by
        ``_force_offline`` (we toggle them only for the load, never globally)."""
        if state is None:
            return
        prev_env, prev_const = state
        if prev_env is None:
            os.environ.pop("HF_HUB_OFFLINE", None)
        else:
            os.environ["HF_HUB_OFFLINE"] = prev_env
        if prev_const != "__unset__":
            try:
                from huggingface_hub import constants as _hf_const

                _hf_const.HF_HUB_OFFLINE = bool(prev_const)
            except Exception:  # pragma: no cover
                pass

    def _from_pretrained(self, Model: Any, token: str | None) -> Any:
        """Call `Model.from_pretrained` tolerating the `token`/`use_auth_token`
        kwarg rename across pyannote versions. Raises the underlying error."""
        last_error: Exception | None = None
        for kwarg in ("token", "use_auth_token"):
            try:
                if token is None:
                    return Model.from_pretrained(self.cfg.model)
                return Model.from_pretrained(self.cfg.model, **{kwarg: token})
            except TypeError as e:
                last_error = e
                continue
        raise RuntimeError(
            f"Model.from_pretrained() rejected both `token=` and "
            f"`use_auth_token=`. Incompatible pyannote.audio? "
            f"Last error: {last_error}"
        )

    def _load(self) -> Any:
        if self._inference is not None:
            return self._inference
        try:
            from pyannote.audio import Inference, Model
        except ImportError as e:  # pragma: no cover - optional dep
            raise RuntimeError(
                "`pyannote.audio` is not installed; voice fingerprinting is "
                "unavailable. Install it with `./scripts/setup.sh`."
            ) from e

        token = os.environ.get(self.cfg.hf_token_env)
        cached = _is_repo_cached(self.cfg.model)
        if not token and not cached:
            raise RuntimeError(
                f"Missing Hugging Face token in `${self.cfg.hf_token_env}` and "
                f"`{self.cfg.model}` is not cached. Accept the terms of "
                f"`{self.cfg.model}` on its HF page and export the token "
                f"(same one used by diarization)."
            )

        # Monthly online policy (same as the WhisperX runner): only phone home
        # when the model is missing or the check window has expired; otherwise
        # force HF_HUB_OFFLINE=1 and use the local cache (zero outbound HTTP).
        need_online, reason = _should_check_online(
            self.cfg.model, self.cfg.update_check_days
        )
        if need_online and not token and cached:
            # Can't verify online without a token, but we have a cache: stay
            # offline rather than fail (matches the diarization policy).
            need_online = False
            reason = f"no ${self.cfg.hf_token_env}; using cache"

        offline_state: tuple | None = None
        if not need_online:
            offline_state = self._force_offline()
            print(
                f"ℹ️  voiceid: HF offline policy ({reason}); "
                f"loading `{self.cfg.model}` from cache.",
                file=sys.stderr,
            )

        try:
            try:
                model = self._from_pretrained(Model, token)
                if need_online:
                    _record_hf_check(self.cfg.model)
            except RuntimeError:
                raise
            except Exception as e:  # network / HF / gated
                # Defensive fallback: if we tried online and it failed but the
                # model is cached, retry offline instead of breaking the session.
                if need_online and cached and _looks_like_network_or_auth_error(e):
                    print(
                        f"⚠️  voiceid: could not reach Hugging Face "
                        f"({type(e).__name__}); falling back to the cached "
                        f"`{self.cfg.model}` (offline).",
                        file=sys.stderr,
                    )
                    offline_state = self._force_offline()
                    try:
                        model = self._from_pretrained(Model, None)
                    except Exception as e2:  # pragma: no cover - cache corrupt
                        raise RuntimeError(
                            f"Could not load embedding model `{self.cfg.model}` "
                            f"even from cache. Original error: {e2}"
                        ) from e2
                else:
                    raise RuntimeError(
                        f"Could not load embedding model `{self.cfg.model}`. "
                        f"Verify you accepted its terms on Hugging Face. "
                        f"Original error: {e}"
                    ) from e
        finally:
            self._restore_offline(offline_state)

        device = self._resolve_device()
        try:
            import torch

            if device != "cpu":
                model.to(torch.device(device))
            self._device_used = device
        except Exception as e:  # pragma: no cover - driver quirks
            print(
                f"⚠️  voiceid: could not use device '{device}' "
                f"({type(e).__name__}: {e}); using CPU.",
                file=sys.stderr,
            )
            self._device_used = "cpu"

        self._inference = Inference(model, window="whole")
        return self._inference

    def embed_speakers(
        self,
        wav_path: Path,
        intervals_by_speaker: dict[str, list[tuple[float, float]]],
    ) -> dict[str, np.ndarray]:
        """Return one normalized centroid per speaker_id (duration-weighted).

        Returns an empty dict if the model/token is unavailable or the WAV is
        missing — callers treat that as "no fingerprinting available".
        """
        if not intervals_by_speaker:
            return {}
        if not wav_path.exists() or wav_path.stat().st_size <= 44:
            return {}
        self.last_crops = {}
        try:
            inference = self._load()
        except RuntimeError as e:
            print(f"⚠️  voiceid: {e}", file=sys.stderr)
            return {}

        from pyannote.core import Segment

        np = _np()
        out: dict[str, np.ndarray] = {}
        wav = str(wav_path)
        for sid, intervals in intervals_by_speaker.items():
            vecs: list[tuple[np.ndarray, float]] = []
            total = 0.0
            for start, end in intervals:
                dur = end - start
                if dur < self.MIN_INTERVAL_S:
                    continue
                try:
                    emb = inference.crop(wav, Segment(start, end))
                except Exception:
                    continue
                arr = np.asarray(emb, dtype=np.float32).reshape(-1)
                if arr.size == 0 or not np.all(np.isfinite(arr)):
                    continue
                vecs.append((normalize(arr), dur))
                total += dur
                if len(vecs) >= self.MAX_INTERVALS or total >= self.MAX_TOTAL_S:
                    break
            if not vecs:
                continue
            acc = np.zeros_like(vecs[0][0])
            for v, w in vecs:
                acc = acc + v * float(w)
            centroid = normalize(acc)
            if self._dim is None:
                self._dim = int(centroid.shape[0])
            out[sid] = centroid
            self.last_crops[sid] = (len(vecs), round(total, 2))
        return out


# ---------------------------------------------------------------------------
# Session-level helpers (read JSON + others.wav)
# ---------------------------------------------------------------------------


def _others_wav(session_dir: Path, session_id: str) -> Path:
    return session_dir / f"{session_id}.others.wav"


def embed_session(
    session_dir: Path,
    session_id: str,
    cfg: VoiceIdConfig,
    *,
    segments: Iterable[Any] | None = None,
    embedder: VoiceEmbedder | None = None,
    wav: Path | None = None,
) -> dict[str, np.ndarray]:
    """Compute one centroid per ``SPEAKER_XX`` for a session.

    If ``segments`` is not given, reads them from ``<id>.json``. Returns an
    empty dict when there is nothing to embed or the model is unavailable.
    """
    if segments is None:
        json_path = session_dir / f"{session_id}.json"
        if not json_path.exists():
            return {}
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        segments = data.get("segments", []) if isinstance(data, dict) else []

    intervals = speaker_intervals_from_segments(
        segments, role="others", min_seconds=cfg.min_speaker_seconds
    )
    if not intervals:
        return {}
    emb = embedder or VoiceEmbedder(cfg)
    return emb.embed_speakers(wav or _others_wav(session_dir, session_id), intervals)


def echo_merges(
    segments: Iterable[Any],
    centroids: dict[str, np.ndarray],
    *,
    max_share: float,
    min_similarity: float,
) -> dict[str, str]:
    """`{small group: group it joins}` for the "others" speaker groups.

    A group with under `max_share` of the speech joins the most similar group
    that has more speech, if the cosine of their centroids is at least
    `min_similarity`. The diarizer's unknown group never merges.
    """
    from .diarize import is_diarizer_unknown_id

    np = _np()
    talk: dict[str, float] = {}
    for seg in segments:
        role, start, end, sid = _seg_fields(seg)
        if role == "others" and sid and not is_diarizer_unknown_id(sid):
            talk[sid] = talk.get(sid, 0.0) + max(0.0, end - start)
    total = sum(talk.values())
    if total <= 0:
        return {}
    out: dict[str, str] = {}
    for g in sorted(talk, key=talk.get):
        if g not in centroids or talk[g] / total >= max_share:
            continue
        cands = [(float(np.dot(centroids[g], centroids[o])), o)
                 for o in centroids if o != g and talk.get(o, 0.0) > talk[g]]
        if cands:
            sim, target = max(cands)
            if sim >= min_similarity:
                out[g] = target
    for g in out:  # a -> b -> c becomes a -> c
        while out[g] in out:
            out[g] = out[out[g]]
    return out


def merge_echo_groups(
    segments: list[Any],
    wav: Path,
    cfg: VoiceIdConfig,
    *,
    embedder: VoiceEmbedder | None = None,
) -> dict[str, str]:
    """Join each small "echo" speaker group into the voice it matches, in place.

    Rewrites `speaker_id` on the segments; returns `{old: new}` (empty when
    off, when there is one group, or when the embedding model is unavailable).
    """
    if cfg.merge_min_similarity <= 0 or cfg.merge_small_share <= 0:
        return {}
    intervals = speaker_intervals_from_segments(segments, role="others", min_seconds=cfg.min_speaker_seconds)
    if len(intervals) < 2:
        return {}
    centroids = (embedder or VoiceEmbedder(cfg)).embed_speakers(wav, intervals)
    merges = echo_merges(segments, centroids, max_share=cfg.merge_small_share,
                         min_similarity=cfg.merge_min_similarity)
    for seg in segments:
        if getattr(seg, "speaker_id", None) in merges:
            seg.speaker_id = merges[seg.speaker_id]
    return merges


def _archived_others_wav(cfg: Config, session_dir: Path, session_id: str) -> Path | None:
    """Temporary 16 kHz mono WAV of an archived session's `others` track.

    Sessions older than `audio_archive_after_days` keep their audio only as
    Opus in the archive; without this, a rebuild would silently drop every
    voice learned from them. Caller deletes the file. None = no audio.
    """
    import subprocess
    import tempfile

    from .commands.sessions import find_session_audio

    src = find_session_audio(cfg, session_dir, session_id, "others")
    if src is None or src.suffix == ".wav":
        return None
    fd, tmp = tempfile.mkstemp(prefix=f"{session_id}.others.", suffix=".wav")
    os.close(fd)
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
         "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", tmp],
        capture_output=True, stdin=subprocess.DEVNULL,
    )
    if out.returncode != 0:
        Path(tmp).unlink(missing_ok=True)
        return None
    return Path(tmp)


# ---------------------------------------------------------------------------
# Auto-match at session close
# ---------------------------------------------------------------------------


@dataclass
class VoiceMatch:
    speaker_id: str
    slug: str | None
    canonical: str | None
    score: float
    applied: bool      # auto-written into speakers.toml (>= threshold)
    suggested: bool    # surfaced as a suggestion only (suggest_threshold..threshold)
    n_crops: int = 0       # how many audio crops backed this fingerprint
    crops_seconds: float = 0.0  # total audio behind it


def auto_match_session(
    cfg: Config,
    session_dir: Path,
    session_id: str,
    profiles: list[Any],
    *,
    segments: Iterable[Any] | None = None,
    store: VoiceStore | None = None,
    people: dict[str, Person] | None = None,
    printer=print,
) -> list[VoiceMatch]:
    """Match this session's voices against the store; auto-fill speakers.toml.

    - High confidence (``>= voiceid.threshold``): the matched canonical name
      is written into ``<id>.speakers.toml`` (only for SPEAKER_XX the user
      has not already named), annotated ``# auto (voiceid 0.83) - verify``.
    - Medium confidence (``>= suggest_threshold``): recorded in the
      ``<id>.voiceid.json`` sidecar so the interactive labeler can surface it
      as a prioritized suggestion. NOT auto-written.

    The session JSON keeps raw ``SPEAKER_XX`` as the source of truth; nothing
    here is destructive. Returns the list of matches (for printing).
    Best-effort: any failure degrades to ``[]`` with a warning.
    """
    vcfg = cfg.diarize.voiceid
    if not vcfg.enabled:
        return []

    if store is None:
        store = VoiceStore(_store_dir(cfg)).load()
    if store.is_empty():
        return []

    try:
        store.check_model(vcfg.model)
    except VoiceStoreModelMismatch as e:
        printer(f"⚠️  voiceid: {e}")
        return []

    if people is None:
        from .people import load_people

        people = load_people(cfg.paths.resolve_people_file())

    embedder = VoiceEmbedder(vcfg)
    embeddings = embed_session(
        session_dir, session_id, vcfg, segments=segments, embedder=embedder
    )
    if not embeddings:
        return []

    from .people import Person  # noqa: F401  (typing only)

    matches: list[VoiceMatch] = []
    for sid, vec in embeddings.items():
        slug, score = store.match(vec)
        canonical = None
        if slug is not None and slug in people:
            canonical = people[slug].canonical
        applied = bool(slug and score >= vcfg.threshold and canonical)
        suggested = bool(
            slug and canonical and vcfg.suggest_threshold <= score < vcfg.threshold
        )
        n_crops, crops_s = embedder.last_crops.get(sid, (0, 0.0))
        matches.append(
            VoiceMatch(
                speaker_id=sid,
                slug=slug,
                canonical=canonical,
                score=round(score, 4),
                applied=applied,
                suggested=suggested,
                n_crops=n_crops,
                crops_seconds=crops_s,
            )
        )

    _write_sidecar(session_dir, session_id, matches)
    auto_names = {
        m.speaker_id: (m.canonical or "", m.score) for m in matches if m.applied
    }
    if auto_names:
        _merge_auto_names_into_toml(
            session_dir, session_id, profiles, auto_names
        )

    _print_match_summary(
        matches,
        printer,
        suggest_threshold=vcfg.suggest_threshold,
        enrolled=len(store.entries),
    )
    return matches


def _print_match_summary(
    matches: list[VoiceMatch],
    printer,
    *,
    suggest_threshold: float | None = None,
    enrolled: int = 0,
) -> None:
    applied = [m for m in matches if m.applied]
    suggested = [m for m in matches if m.suggested]
    if applied or suggested:
        printer("🔎 Voice fingerprinting:")
        for m in applied:
            printer(
                f"   ✓ {m.speaker_id} → {m.canonical} (voiceid {m.score:.2f}) "
                f"auto-written to speakers.toml — verify"
            )
        for m in suggested:
            printer(
                f"   ~ {m.speaker_id} looks like {m.canonical} (voiceid {m.score:.2f}) "
                f"— confirm in --label-speakers"
            )

    # A successful match for one speaker must not hide a miss for another.
    ranked = sorted(
        (m for m in matches if m.slug and not m.applied and not m.suggested),
        key=lambda m: -m.score,
    )
    if not ranked:
        return
    best = ranked[0]
    if not applied and not suggested:
        printer("🔎 Voice fingerprinting: nothing cleared the suggest threshold")
    line = f"   · {best.speaker_id} → {best.canonical} at {best.score:.2f}"
    if suggest_threshold is not None:
        line += f" (suggest needs {suggest_threshold:.2f})"
    if 0 < best.n_crops <= THIN_EVIDENCE_CROPS:
        line += (
            f" — thin evidence: only {best.n_crops} crop"
            f"{'' if best.n_crops == 1 else 's'}/{best.crops_seconds:.0f}s"
        )
    if enrolled:
        line += f" · {enrolled} enrolled"
    printer(line)


# ----- speakers.toml merge (non-destructive) -----


def _merge_auto_names_into_toml(
    session_dir: Path,
    session_id: str,
    profiles: list[Any],
    auto_names: dict[str, tuple[str, float]],
) -> Path | None:
    """Write high-confidence matches into ``<id>.speakers.toml``.

    Never overwrites a SPEAKER_XX the user has already named. Preserves the
    template look (per-speaker stats comment) and annotates auto entries.
    """
    from .diarize import SPEAKERS_TOML_SUFFIX

    path = session_dir / f"{session_id}{SPEAKERS_TOML_SUFFIX}"

    # Existing user-set names take precedence — read them before writing.
    existing = _read_existing_mapping(path)

    # Profiles drive ordering + stats. Skip `you`.
    others = [p for p in profiles if getattr(p, "role", "others") != "you"]
    if not others:
        return None

    final: dict[str, tuple[str, str]] = {}  # sid -> (name, comment_suffix)
    for p in others:
        sid = p.id
        stats = (
            f"  # {p.n_segments} segments, {p.talk_time_s / 60:.1f} min spoken"
        )
        if sid in existing and existing[sid]:
            final[sid] = (existing[sid], stats)
        elif sid in auto_names and auto_names[sid][0]:
            name, score = auto_names[sid]
            final[sid] = (name, f"{stats}; auto (voiceid {score:.2f}) - verify")
        else:
            final[sid] = ("", stats)

    lines = [
        "# Mapping of SPEAKER_XX → real name for this session.",
        "# Entries marked `auto (voiceid ...)` were filled by voice",
        "# fingerprinting — please verify them. Two ways to edit:",
        "#   A) interactive (recommended; plays audio fragments):",
        f"#        jarvis --label-speakers {session_id}",
        "#   B) edit the values below by hand, then regenerate outputs:",
        f"#        jarvis --re-finalize {session_id}",
        "# The JSON keeps the raw IDs as the source of truth.",
        "",
        "[speakers]",
    ]
    for p in sorted(others, key=lambda x: -x.talk_time_s):
        name, comment = final[p.id]
        name_esc = name.replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f'{p.id} = "{name_esc}"{comment}')
    try:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        return None
    return path


def _read_existing_mapping(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        try:
            import tomllib
        except ImportError:  # pragma: no cover
            import tomli as tomllib  # type: ignore[no-redef]
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except Exception:
        return {}
    raw = data.get("speakers", data)
    if not isinstance(raw, dict):
        return {}
    return {
        k: str(v).strip()
        for k, v in raw.items()
        if isinstance(k, str) and v is not None and str(v).strip()
    }


# ----- per-session sidecar (for the interactive labeler) -----


def _write_sidecar(
    session_dir: Path, session_id: str, matches: list[VoiceMatch]
) -> None:
    payload = {
        "session_id": session_id,
        "matches": [
            {
                "speaker_id": m.speaker_id,
                "slug": m.slug,
                "canonical": m.canonical,
                "score": m.score,
                "applied": m.applied,
                "suggested": m.suggested,
                "n_crops": m.n_crops,
                "crops_seconds": m.crops_seconds,
            }
            for m in matches
        ],
    }
    path = session_dir / f"{session_id}{VOICEID_SIDECAR_SUFFIX}"
    try:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
    except OSError:
        pass


def load_sidecar(session_dir: Path, session_id: str) -> dict[str, VoiceMatch]:
    """Return ``{speaker_id: VoiceMatch}`` from a session's sidecar (or {})."""
    path = session_dir / f"{session_id}{VOICEID_SIDECAR_SUFFIX}"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, VoiceMatch] = {}
    for m in data.get("matches", []) if isinstance(data, dict) else []:
        if not isinstance(m, dict):
            continue
        sid = m.get("speaker_id")
        if not sid:
            continue
        out[str(sid)] = VoiceMatch(
            speaker_id=str(sid),
            slug=m.get("slug"),
            canonical=m.get("canonical"),
            score=float(m.get("score", 0.0) or 0.0),
            applied=bool(m.get("applied")),
            suggested=bool(m.get("suggested")),
            n_crops=int(m.get("n_crops", 0) or 0),
            crops_seconds=float(m.get("crops_seconds", 0.0) or 0.0),
        )
    return out


# ---------------------------------------------------------------------------
# Learn from existing labeled sessions (--learn-voices)
# ---------------------------------------------------------------------------


@dataclass
class LearnStats:
    sessions_scanned: int = 0
    sessions_used: int = 0
    embeddings_added: int = 0
    people_enrolled: int = 0
    skipped_no_mapping: int = 0
    skipped_no_wav: int = 0
    skipped_no_match: int = 0
    sessions_from_archive: int = 0   # audio decoded from the Opus archive


def _store_dir(cfg: Config) -> Path:
    sd = cfg.diarize.voiceid.store_dir
    if sd is not None:
        return Path(sd)
    return default_voices_dir()


def learn_from_sessions(
    cfg: Config,
    *,
    rebuild: bool = False,
    store: VoiceStore | None = None,
    people: dict[str, Person] | None = None,
    printer=print,
) -> tuple[VoiceStore, LearnStats]:
    """Build / update the voice store from already-labeled sessions.

    For every session that has a ``<id>.speakers.toml`` mapping AND a
    ``<id>.others.wav``, embeds each named ``SPEAKER_XX`` and folds the
    centroid into the corresponding catalog person (resolved through aliases).
    This is the "learn from existing data" entry point.

    Returns ``(store, stats)``. Persisting the store and the ``people.toml``
    (``voice_id`` bookkeeping) is left to the caller so the CLI controls
    confirmation / dry-run semantics.
    """
    from .people import is_unknown_label, load_people, resolve_canonical
    from .storage import (
        _SESSION_ID_RE,
        _load_speakers_mapping,
        resolve_session_dir,
    )

    vcfg = cfg.diarize.voiceid
    if store is None:
        store = VoiceStore(_store_dir(cfg)).load()
    if rebuild:
        store.clear()
    else:
        try:
            store.check_model(vcfg.model)
        except VoiceStoreModelMismatch as e:
            raise VoiceStoreModelMismatch(str(e)) from e

    if people is None:
        people = load_people(cfg.paths.resolve_people_file())

    embedder = VoiceEmbedder(vcfg)
    stats = LearnStats()

    sessions_root = cfg.paths.sessions_dir
    enrolled_slugs: set[str] = set()
    if not sessions_root.exists():
        return store, stats

    # Enumerate both nested and legacy-flat sessions (mirror list_sessions).
    seen: set[str] = set()
    candidates: list[str] = []
    for child in sorted(sessions_root.iterdir()):
        if child.is_dir() and _SESSION_ID_RE.match(child.name):
            candidates.append(child.name)
            seen.add(child.name)
    for json_path in sorted(sessions_root.glob("session_*.json")):
        sid = json_path.stem
        if _SESSION_ID_RE.match(sid) and sid not in seen:
            candidates.append(sid)
            seen.add(sid)

    for session_id in candidates:
        stats.sessions_scanned += 1
        try:
            session_dir = resolve_session_dir(
                sessions_root, session_id, must_exist=True
            )
        except FileNotFoundError:
            continue
        toml_path = session_dir / f"{session_id}.speakers.toml"
        mapping = _load_speakers_mapping(toml_path)
        if not mapping:
            stats.skipped_no_mapping += 1
            continue
        wav = _others_wav(session_dir, session_id)
        tmp_wav = None
        if not wav.exists() or wav.stat().st_size <= 44:
            tmp_wav = _archived_others_wav(cfg, session_dir, session_id)
            if tmp_wav is None:
                stats.skipped_no_wav += 1
                continue
            stats.sessions_from_archive += 1
        try:
            embeddings = embed_session(
                session_dir, session_id, vcfg, embedder=embedder, wav=tmp_wav
            )
        finally:
            if tmp_wav is not None:
                tmp_wav.unlink(missing_ok=True)
        if not embeddings:
            stats.skipped_no_wav += 1
            continue

        used = False
        for sid, name in mapping.items():
            if sid not in embeddings:
                continue
            # Skip Unknown sentinel: by definition it marks a misclustered
            # SPEAKER_XX (multiple voices folded into one). Enrolling that
            # embedding would inject noise into whichever person's
            # centroid resolved from the name — the worst outcome we can
            # have for cross-session voice matching. The user already
            # opted out of identifying it; respect that.
            if is_unknown_label(name):
                stats.skipped_no_match += 1
                continue
            canonical, person = resolve_canonical(name, people)
            if person is None:
                stats.skipped_no_match += 1
                continue
            store.enroll(person.slug, embeddings[sid], model=vcfg.model)
            person.voice_id = person.slug
            enrolled_slugs.add(person.slug)
            stats.embeddings_added += 1
            used = True
        if used:
            stats.sessions_used += 1
        printer(
            f"  · {session_id}: "
            f"{sum(1 for s in mapping if s in embeddings)} voice(s) embedded"
        )

    stats.people_enrolled = len(enrolled_slugs)
    return store, stats
