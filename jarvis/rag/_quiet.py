"""Best-effort silencing of LEANN + sentence-transformers noise.

LEANN's HNSW backend prints diagnostics from C++ directly to ``stderr``
(``[read_HNSW NL v4] Read levels vector, size: …``), which can't be
suppressed via Python's ``logging`` module. We work around it with an
``os.dup2`` redirection of file descriptor 2 to ``/dev/null`` around
the noisy calls.

sentence-transformers and huggingface_hub use ``logging``, so a
straightforward ``setLevel(ERROR)`` on the relevant loggers takes
care of those.

We expose a single context manager :func:`quiet_leann` plus an idempotent
:func:`init_quiet_loggers` that callers can invoke once at startup.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import warnings
from typing import Iterator

_LOGGERS_INITIALIZED = False


def init_quiet_loggers() -> None:
    """Hide INFO/WARNING noise from libraries we depend on.

    Idempotent: safe to call multiple times. Does NOT touch ERROR or
    CRITICAL — actual errors still surface.
    """
    global _LOGGERS_INITIALIZED
    if _LOGGERS_INITIALIZED:
        return
    for name in (
        "sentence_transformers",
        "sentence_transformers.util",
        "sentence_transformers.util.decorators",
        "sentence_transformers.SentenceTransformer",
        "transformers",
        "huggingface_hub",
        "huggingface_hub.file_download",
        "leann",
        "leann.api",
        "leann.embedding_compute",
        "leann_backend_hnsw",
        "leann_backend_hnsw.hnsw_backend",
    ):
        logging.getLogger(name).setLevel(logging.ERROR)

    # sentence-transformers emits one DeprecationWarning per import.
    warnings.filterwarnings(
        "ignore",
        message=".*tokenizer_kwargs.*",
        category=DeprecationWarning,
    )
    warnings.filterwarnings(
        "ignore",
        message=".*tokenizer_kwargs.*",
        category=UserWarning,
    )

    # Tell HuggingFace + transformers to keep their tqdm bars and
    # progress prints quiet — we only want hard errors.
    os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    _LOGGERS_INITIALIZED = True


@contextlib.contextmanager
def quiet_leann() -> Iterator[None]:
    """Redirect fd 2 (stderr) to /dev/null for the duration of the block.

    Necessary because LEANN's HNSW backend writes diagnostics straight
    to file descriptor 2 from C++ (not via Python's stderr object),
    so neither ``logging`` nor ``contextlib.redirect_stderr`` would
    catch them.

    The redirection is reverted on exit, INCLUDING on exception, so a
    crash inside the block still produces a readable traceback after
    the context closes. Real errors that the library raises as Python
    exceptions are unaffected — only its informational ``printf``
    output is hidden.

    On platforms where ``/dev/null`` is unavailable (very unusual,
    locked-down containers) or fd duplication fails, we silently fall
    back to a no-op so the call site doesn't crash for cosmetics.
    """
    devnull_fd = None
    saved_stderr_fd = None
    try:
        try:
            devnull_fd = os.open(os.devnull, os.O_WRONLY)
            sys.stderr.flush()
            saved_stderr_fd = os.dup(2)
            os.dup2(devnull_fd, 2)
        except OSError:
            # Couldn't dup; just skip silencing rather than crash.
            saved_stderr_fd = None
        yield
    finally:
        if saved_stderr_fd is not None:
            try:
                sys.stderr.flush()
                os.dup2(saved_stderr_fd, 2)
            finally:
                os.close(saved_stderr_fd)
        if devnull_fd is not None:
            os.close(devnull_fd)
