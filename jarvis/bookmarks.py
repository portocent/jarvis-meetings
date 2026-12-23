"""Live bookmark listener.

Two ways to mark an important moment during the session:

  1. SIGUSR1 to the Jarvis process (no label, marks the instant).
       kill -USR1 $(pgrep -f "python.*-m jarvis")

  2. A line written to a FIFO (with optional label, recommended for WM shortcuts).
       echo "key decision about the rollout" > /tmp/jarvis.fifo

It also takes the pause commands: SIGUSR2 pauses or resumes, and the FIFO
lines `/pause` and `/resume` do one or the other (`jarvis-record pause`).

The FIFO only exists while Jarvis is active and is removed on shutdown.
"""

from __future__ import annotations

import os
import signal
import sys
from collections.abc import Callable
from pathlib import Path
from threading import Thread

FIFO_DEFAULT = Path("/tmp/jarvis.fifo")


class BookmarkListener:
    def __init__(
        self,
        on_bookmark: Callable[[str], None],
        printer: Callable[[str], None],
        fifo_path: Path = FIFO_DEFAULT,
        on_command: Callable[[str], None] | None = None,
    ) -> None:
        self.on_bookmark = on_bookmark
        self.on_command = on_command  # "pause" | "resume" | "toggle"
        self.printer = printer
        self.fifo_path = fifo_path
        self._thread: Thread | None = None
        self._running = False
        self._fifo_fd: int | None = None
        self._enabled = sys.platform != "win32"

    def start(self) -> None:
        if not self._enabled:
            return
        # SIGUSR1 signal: bookmark without label.
        try:
            signal.signal(signal.SIGUSR1, self._handle_signal)
            if self.on_command is not None:
                signal.signal(signal.SIGUSR2, lambda *_: self.on_command("toggle"))
        except (AttributeError, ValueError):
            pass

        # FIFO for labeled bookmarks.
        try:
            if self.fifo_path.exists():
                self.fifo_path.unlink()
            os.mkfifo(self.fifo_path)
        except OSError as e:
            self.printer(f"⚠️  Could not create FIFO {self.fifo_path}: {e}")
            return

        self._running = True
        self._thread = Thread(target=self._run, daemon=True, name="bookmark-listener")
        self._thread.start()
        self.printer(
            f"🔖 Bookmarks active: kill -USR1 <pid={os.getpid()}>  or  "
            f"echo \"label\" > {self.fifo_path}"
        )

    def stop(self) -> None:
        self._running = False
        # Unblock the read() by opening the FIFO for writing and sending a sentinel.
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
        self.printer("🔖 Bookmark captured (SIGUSR1).")

    def _run(self) -> None:
        # Open read+write so we don't block if nobody is writing yet;
        # read into a buffer to support multiple messages.
        try:
            fd = os.open(self.fifo_path, os.O_RDWR)
        except OSError as e:
            self.printer(f"⚠️  Could not open FIFO: {e}")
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
                    if self.on_command is not None and label in ("/pause", "/resume"):
                        self.on_command(label[1:])
                        continue
                    self.on_bookmark(label)
                    self.printer(f"🔖 Bookmark: {label}")
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
            self._fifo_fd = None
