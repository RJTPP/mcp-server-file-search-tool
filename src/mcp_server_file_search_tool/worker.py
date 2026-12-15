"""
Runs the file commands in a separate process that can be stopped.

A damaged or hostile file, or a badly chosen regular expression, can make a library
use a huge amount of memory or never finish, and Python cannot interrupt that from
the inside. So the server only talks to the app, and this helper process does the
file work. The server watches it, and ends it when it uses too much memory or time.
The next request starts a new one.
"""

import contextlib
import json
import logging
import os
import pickle
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil

from .paths import FileToolError, display_path
from .tools import FileTools, Settings

MEMORY_LIMIT = 1_000_000_000
GRACE_SECONDS = 5  # commands stop by themselves at the time limit; this is for those that cannot
CHECK_SECONDS = 0.03

log = logging.getLogger(__name__)


class Worker:
    """The server's side. Handles one request at a time."""

    def __init__(self, settings: Settings, memory_limit: int = MEMORY_LIMIT):
        self.settings = settings
        self.memory_limit = memory_limit
        self.process: subprocess.Popen | None = None
        self._heavy: set[tuple] = set()  # files that had to be stopped, skipped until they change
        self._lock = threading.Lock()

    def start(self) -> None:
        with self._lock:
            self._start()

    def close(self) -> None:
        with self._lock:
            self._stop()

    def call(self, command: str, *args) -> str:
        with self._lock:
            self._start()
            process = self.process
            opened: tuple | None = None
            with _Watch(process, self.settings.time_limit + GRACE_SECONDS, self.memory_limit) as watch:
                with contextlib.suppress(OSError):  # it ended; reading the answer will show that
                    pickle.dump((command, args, self._heavy), process.stdin)
                    process.stdin.flush()
                for line in process.stdout:
                    kind, value = json.loads(line)
                    if kind == "opening":
                        opened = tuple(value) if value else None
                        continue
                    break
                else:
                    kind, value = "ended", None
            if kind == "ended":
                self._stop()
                raise FileToolError(self._ended(watch.reason, opened))
            if watch.memory() > self.memory_limit // 2:
                self._stop()  # memory that libraries did not give back
        if kind == "problem":
            raise FileToolError(value)
        if kind == "bug":
            raise RuntimeError(value)
        return value

    def _ended(self, reason: str, opened: tuple | None) -> str:
        log.warning("The helper process ended during a request (%s)", reason or "crash")
        why = {"memory": "it needed too much memory", "time": "it took too long"}.get(reason, "the file reader crashed")
        if opened is None:
            return f"The request was stopped because {why}. Use a simpler query or a smaller folder."
        self._heavy.add(opened)
        name = "a file"
        for root in self.settings.roots:
            with contextlib.suppress(ValueError):
                name = f"'{display_path(root, Path(opened[0]).relative_to(root.real).parts)}'"
                break
        return f"The request was stopped while opening {name} because {why}. That file is skipped from now on, so the same request can be tried again."

    def _start(self) -> None:
        if self.process is not None and self.process.poll() is None:
            return
        self._stop()
        # -P: never import code from the folder the app happened to start the server in.
        self.process = subprocess.Popen(
            [sys.executable, "-P", "-m", __spec__.name],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with contextlib.suppress(OSError):
            pickle.dump(self.settings, self.process.stdin)
            self.process.stdin.flush()

    def _stop(self) -> None:
        process, self.process = self.process, None
        if process is None:
            return
        process.kill()
        process.wait()
        for pipe in (process.stdin, process.stdout):
            with contextlib.suppress(OSError):
                pipe.close()


class _Watch:
    """Ends the helper process when a request goes over its limits."""

    def __init__(self, process: subprocess.Popen, seconds: float, memory_limit: int):
        self.process = process
        self.deadline = time.monotonic() + seconds
        self.memory_limit = memory_limit
        self.reason = ""
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._done.set()
        self._thread.join()

    def memory(self) -> int:
        try:
            return psutil.Process(self.process.pid).memory_info().rss
        except psutil.Error:
            return 0

    def _run(self) -> None:
        while not self._done.wait(CHECK_SECONDS):
            if self.memory() > self.memory_limit:
                self.reason = "memory"
            elif time.monotonic() > self.deadline:
                self.reason = "time"
            if self.reason:
                self.process.kill()
                return


# ---- The helper process ---------------------------------------------------------------------


def main() -> None:
    requests = sys.stdin.buffer
    # Keep the answers apart from anything a library may print.
    answers = os.fdopen(os.dup(1), "w", encoding="ascii")
    os.dup2(2, 1)

    def answer(kind: str, value) -> None:
        answers.write(json.dumps([kind, value]) + "\n")
        answers.flush()

    settings: Settings = pickle.load(requests)
    tools = FileTools(settings)
    tools.reader.opening = lambda key: answer("opening", key)
    while True:
        try:
            command, args, heavy = pickle.load(requests)
        except EOFError:
            return
        if hasattr(signal, "setitimer"):
            # If the server itself is gone, nobody is watching: let the system end this process.
            signal.setitimer(signal.ITIMER_REAL, settings.time_limit + 2 * GRACE_SECONDS)
        tools.reader.heavy = heavy
        try:
            answer("answer", getattr(tools, command)(*args))
        except FileToolError as err:
            answer("problem", str(err))
        except MemoryError:
            answer("problem", "The request needed too much memory. Use a simpler query or a smaller folder.")
        except Exception as err:
            log.exception("%s failed", command)
            answer("bug", type(err).__name__)
        if hasattr(signal, "setitimer"):
            signal.setitimer(signal.ITIMER_REAL, 0)


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt, BrokenPipeError):
        main()
