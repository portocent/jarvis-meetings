"""Listener de bookmarks en vivo.

Dos formas de marcar un momento importante durante la sesión:

  1. SIGUSR1 al proceso de Jarvis (sin label, marca el instante).
       kill -USR1 $(pgrep -f jarvis_dual.py)

  2. Línea escrita en un FIFO (con label opcional, recomendado para atajos del WM).
       echo "decisión clave sobre el rollout" > /tmp/jarvis.fifo

El FIFO sólo existe mientras Jarvis está activo y se elimina al cerrar.
"""

from __future__ import annotations

import os
import signal
import sys
from pathlib import Path
from threading import Thread
from typing import Callable

FIFO_DEFAULT = Path("/tmp/jarvis.fifo")


class BookmarkListener:
    def __init__(
        self,
        on_bookmark: Callable[[str], None],
        printer: Callable[[str], None],
        fifo_path: Path = FIFO_DEFAULT,
    ) -> None:
        self.on_bookmark = on_bookmark
        self.printer = printer
        self.fifo_path = fifo_path
        self._thread: Thread | None = None
        self._running = False
        self._fifo_fd: int | None = None
        self._enabled = sys.platform != "win32"

    def start(self) -> None:
        if not self._enabled:
            return
        # Señal SIGUSR1: bookmark sin label.
        try:
            signal.signal(signal.SIGUSR1, self._handle_signal)
        except (AttributeError, ValueError):
            pass

        # FIFO para bookmarks con label.
        try:
            if self.fifo_path.exists():
                self.fifo_path.unlink()
            os.mkfifo(self.fifo_path)
        except OSError as e:
            self.printer(f"⚠️  No se pudo crear FIFO {self.fifo_path}: {e}")
            return

        self._running = True
        self._thread = Thread(target=self._run, daemon=True, name="bookmark-listener")
        self._thread.start()
        self.printer(
            f"🔖 Bookmarks activos: kill -USR1 <pid={os.getpid()}>  o  "
            f"echo \"label\" > {self.fifo_path}"
        )

    def stop(self) -> None:
        self._running = False
        # Desbloquear el read() abriendo el FIFO en escritura y enviando un sentinel.
        try:
            if self.fifo_path.exists():
                fd = os.open(self.fifo_path, os.O_WRONLY | os.O_NONBLOCK)
                try:
                    os.write(fd, b"__STOP__\n")
                finally:
                    os.close(fd)
        except OSError:
            pass

        if self._thread:
            self._thread.join(timeout=2)

        try:
            if self.fifo_path.exists():
                self.fifo_path.unlink()
        except OSError:
            pass

    def _handle_signal(self, signum, frame) -> None:
        self.on_bookmark("")
        self.printer("🔖 Bookmark capturado (SIGUSR1).")

    def _run(self) -> None:
        # Abrimos read+write para no bloquear si nadie escribe aún;
        # leemos por buffer para soportar múltiples mensajes.
        try:
            fd = os.open(self.fifo_path, os.O_RDWR)
        except OSError as e:
            self.printer(f"⚠️  No se pudo abrir FIFO: {e}")
            return

        self._fifo_fd = fd
        buf = b""
        try:
            while self._running:
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    continue
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    label = line.decode(errors="replace").strip()
                    if label == "__STOP__":
                        self._running = False
                        break
                    if not label:
                        continue
                    self.on_bookmark(label)
                    self.printer(f"🔖 Bookmark: {label}")
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
            self._fifo_fd = None
