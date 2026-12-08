from __future__ import annotations

import logging
import os
import queue
import selectors
import struct
import subprocess
import threading
import time
from pathlib import Path

from . import node_stats

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RENDERER = PROJECT_ROOT / "scripts" / "render-wrapped.mjs"
# restart a process now and then so native canvas memory can't creep up forever
RENDERS_PER_PROCESS = 500


class RenderTimeout(Exception):
    pass


class RenderUnavailable(Exception):
    pass


class RenderFailed(Exception):
    pass


class _Process:
    def __init__(self):
        self.proc = subprocess.Popen(
            ["node", "--max-old-space-size=128", str(RENDERER), "--serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=PROJECT_ROOT,
        )
        self.renders = 0

    def alive(self) -> bool:
        return self.proc.poll() is None

    def kill(self):
        try:
            self.proc.kill()
            self.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def _read(self, size: int, deadline: float) -> bytes:
        fd = self.proc.stdout.fileno()
        data = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_READ)
            while len(data) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise RenderTimeout()
                chunk = os.read(fd, size - len(data))
                if not chunk:
                    raise RenderUnavailable("renderer exited")
                data += chunk
        return bytes(data)

    def render(self, payload: bytes, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        try:
            self.proc.stdin.write(struct.pack(">I", len(payload)) + payload)
            self.proc.stdin.flush()
        except OSError as error:
            raise RenderUnavailable("renderer exited") from error
        status, size = struct.unpack(">BI", self._read(5, deadline))
        body = self._read(size, deadline)
        self.renders += 1
        if status:
            raise RenderFailed(body.decode("utf-8", errors="replace"))
        return body


class RenderPool:
    def __init__(self, size: int):
        self._idle: queue.LifoQueue[_Process | None] = queue.LifoQueue()
        for _ in range(size):
            self._idle.put(None)
        self._pid = os.getpid()
        self._lock = threading.Lock()

    def _reset_after_fork(self):
        # gunicorn forks after import, a child must not share the parent's pipes
        with self._lock:
            if self._pid == os.getpid():
                return
            size = self._idle.qsize()
            self._idle = queue.LifoQueue()
            for _ in range(size):
                self._idle.put(None)
            self._pid = os.getpid()

    def render(self, payload: bytes, timeout: float = 20) -> bytes:
        self._reset_after_fork()
        try:
            process = self._idle.get(timeout=timeout)
        except queue.Empty as error:
            raise RenderTimeout() from error
        try:
            if process is None or not process.alive() or process.renders >= RENDERS_PER_PROCESS:
                if process is not None:
                    process.kill()
                try:
                    process = _Process()
                except OSError as error:
                    process = None
                    raise RenderUnavailable("node could not be started") from error
            started = time.perf_counter()
            try:
                body = process.render(payload, timeout)
            except (RenderTimeout, RenderUnavailable):
                node_stats.record_render(time.perf_counter() - started, False)
                process.kill()
                process = None
                raise
            except RenderFailed:
                node_stats.record_render(time.perf_counter() - started, False)
                raise
            node_stats.record_render(time.perf_counter() - started, True)
            return body
        finally:
            self._idle.put(process)
