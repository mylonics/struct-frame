"""Frame-aware relay between two node harness processes, with a seeded fault schedule.

Each harness (``tests/harness/<lang>/``) runs a SystemNode over binary stdin/stdout and prints
its events on stderr, one per line (``event peer_up 2 1``). The relay splits each side's
output into frames (Network profile) and forwards them to the other side, optionally dropping,
duplicating, reordering, delaying or corrupting them, or dropping everything (a blackhole). A
side can be restarted, which restarts its node (counter and uptime back to 0).

    relay = Relay(cmd_a, cmd_b, seed=1)
    relay.wait_for("b", "event peer_up 1 1")
    relay.faults["a"].blackhole = True          # nothing from a reaches b
    relay.wait_for("b", "event peer_down 1 1")
    relay.close()
"""
from __future__ import annotations

import heapq
import random
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src" / "struct_frame" / "boilerplate" / "py"))
import frame_profiles as fp  # noqa: E402

CONFIG = fp.PROFILE_NETWORK_CONFIG


@dataclass
class Faults:
    """What happens to frames leaving one side. Probabilities are per frame."""
    drop: float = 0.0
    duplicate: float = 0.0
    reorder: float = 0.0        # hold the frame back and send it after the next one
    corrupt: float = 0.0        # flip one bit
    delay_ms: float = 0.0       # extra latency, uniform in [0, delay_ms]
    blackhole: bool = False     # drop everything


def split_frames(buf: bytearray) -> List[bytes]:
    """Remove and return the complete frames at the start of ``buf`` (harness output is
    clean, so anything that does not parse is a partial frame or skipped garbage)."""
    frames = []
    while buf:
        result = fp.BufferReader(CONFIG, bytes(buf), deliver_system_frames=True).next()
        if result.valid:
            frames.append(bytes(buf[:result.frame_size]))
            del buf[:result.frame_size]
        elif result.frame_size > 0:
            del buf[:result.frame_size]
        else:
            break
    return frames


class _Side:
    def __init__(self, name: str, cmd: List[str]):
        self.name = name
        self.cmd = cmd
        self.proc: Optional[subprocess.Popen] = None
        self.lines: List[str] = []
        self.cond = threading.Condition()
        self.generation = 0


class Relay:
    def __init__(self, cmd_a: List[str], cmd_b: List[str], seed: int = 1,
                 env: Optional[Dict[str, str]] = None):
        self.env = env
        self.rng = random.Random(seed)
        self.faults: Dict[str, Faults] = {"a": Faults(), "b": Faults()}
        self.forwarded = {"a": 0, "b": 0}
        self._sides = {"a": _Side("a", cmd_a), "b": _Side("b", cmd_b)}
        self._held: Dict[str, Optional[bytes]] = {"a": None, "b": None}
        self._queue: list = []
        self._qlock = threading.Condition()
        self._seq = 0
        self._closed = False
        self._lock = threading.Lock()
        for side in self._sides.values():
            self._start(side)
        threading.Thread(target=self._sender, daemon=True).start()

    # -- processes -----------------------------------------------------------------------

    def _start(self, side: _Side) -> None:
        side.generation += 1
        side.proc = subprocess.Popen(side.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0, env=self.env)
        gen = side.generation
        threading.Thread(target=self._pump, args=(side, side.proc, gen), daemon=True).start()
        threading.Thread(target=self._log, args=(side, side.proc), daemon=True).start()

    def restart(self, name: str) -> None:
        """Kill a side's harness and start a fresh one (its node restarts from counter 0)."""
        side = self._sides[name]
        old = side.proc
        old.kill()
        old.wait()
        self._start(side)

    def close(self) -> None:
        self._closed = True
        with self._qlock:
            self._qlock.notify_all()
        for side in self._sides.values():
            if side.proc and side.proc.poll() is None:
                side.proc.kill()
                side.proc.wait()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- events --------------------------------------------------------------------------

    def _log(self, side: _Side, proc: subprocess.Popen) -> None:
        for raw in iter(proc.stderr.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if line:
                with side.cond:
                    side.lines.append(line)
                    side.cond.notify_all()

    def lines(self, name: str) -> List[str]:
        side = self._sides[name]
        with side.cond:
            return list(side.lines)

    def mark(self, name: str) -> int:
        """Position in a side's log, for wait_for(..., after=mark)."""
        return len(self.lines(name))

    def wait_for(self, name: str, text: str, timeout: float = 10.0, after: int = 0) -> bool:
        """Wait until a line containing ``text`` appears in a side's log at or after ``after``."""
        side = self._sides[name]
        end = time.monotonic() + timeout
        with side.cond:
            while True:
                if any(text in line for line in side.lines[after:]):
                    return True
                left = end - time.monotonic()
                if left <= 0:
                    return False
                side.cond.wait(left)

    # -- forwarding ----------------------------------------------------------------------

    def _pump(self, side: _Side, proc: subprocess.Popen, gen: int) -> None:
        other = "b" if side.name == "a" else "a"
        buf = bytearray()
        while not self._closed:
            try:
                data = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(1)
            except (OSError, ValueError):
                return
            if not data:
                return
            buf += data
            for frame in split_frames(buf):
                if side.generation != gen:
                    return
                self._forward(side.name, other, frame)

    def _forward(self, src: str, dst: str, frame: bytes) -> None:
        f = self.faults[src]
        with self._lock:
            if f.blackhole or self.rng.random() < f.drop:
                return
            copies = 2 if self.rng.random() < f.duplicate else 1
            out = []
            for _ in range(copies):
                data = bytearray(frame)
                if self.rng.random() < f.corrupt:
                    data[self.rng.randrange(len(data))] ^= 1 << self.rng.randrange(8)
                out.append(bytes(data))
            if self._held[src] is not None:
                out.append(self._held[src])
                self._held[src] = None
            elif self.rng.random() < f.reorder:
                self._held[src] = out.pop(0)
            delay = self.rng.uniform(0, f.delay_ms) / 1000.0 if f.delay_ms else 0.0
            self.forwarded[src] += len(out)
        due = time.monotonic() + delay
        with self._qlock:
            for data in out:
                self._seq += 1
                heapq.heappush(self._queue, (due, self._seq, dst, data))
            self._qlock.notify()

    def _sender(self) -> None:
        while True:
            with self._qlock:
                while not self._closed and (not self._queue or self._queue[0][0] > time.monotonic()):
                    wait = (self._queue[0][0] - time.monotonic()) if self._queue else None
                    self._qlock.wait(wait)
                if self._closed:
                    return
                _due, _seq, dst, data = heapq.heappop(self._queue)
            proc = self._sides[dst].proc
            if proc is None:
                continue
            try:
                proc.stdin.write(data)
                proc.stdin.flush()
            except (OSError, ValueError):
                pass   # the side is restarting
