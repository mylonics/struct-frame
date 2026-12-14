"""Blocking (and asyncio) latency and link-test runs over a SystemNode.

``LatencyProbe`` and ``LinkTestRunner`` are sans-IO; a ``LinkSession`` adds the waiting. It is
given the node and a ``pump(timeout_s)`` callable that performs I/O for up to ``timeout_s``
seconds (reads the transport and feeds the node, or just sleeps when something else already
does that, as in an SDK that owns the node). ``lock`` serialises access to the node when other
threads use it too.

    session = LinkSession(node, pump)
    print(session.latency(count=20, interval_ms=50, padding=32))
    result = session.throughput(Mode.UPLINK, frames=1000, payload_size=128)
"""

import contextlib
import time
from typing import Callable, Optional, Tuple

try:
    from . import latency as _latency
    from . import link_test as _lt
except ImportError:  # pragma: no cover - flat layout
    import latency as _latency
    import link_test as _lt

Mode = _lt.Mode
# Result status when the responder never answered the Start (or the Stop of an UPLINK run).
NO_ANSWER = -1


def monotonic_us() -> int:
    # perf_counter, not monotonic: monotonic ticks at ~15.6 ms on Windows, far too coarse for
    # round-trip times (both are monotonic and never wrap).
    return time.perf_counter_ns() // 1000


def monotonic_ms() -> int:
    return (time.monotonic_ns() // 1_000_000) & 0xFFFFFFFF


class LinkSession:
    """Runs latency and link-test sessions to completion (see the module docstring)."""

    def __init__(self, node, pump: Callable[[float], None], *, lock=None,
                 clock_us: Callable[[], int] = monotonic_us,
                 clock_ms: Callable[[], int] = monotonic_ms, poll: bool = True):
        self.node = node
        self.pump = pump
        self.lock = lock if lock is not None else contextlib.nullcontext()
        self.clock_us = clock_us
        self.clock_ms = clock_ms
        self.poll = poll            # False when something else already polls the node

    def _step(self, seconds: float = 0.002) -> None:
        if self.poll:
            with self.lock:
                self.node.poll(self.clock_ms())
        self.pump(seconds)

    def wait(self, cond: Callable[[], bool], timeout_s: float) -> bool:
        """Pump until ``cond()`` holds (checked under the lock) or the timeout passes."""
        end = time.monotonic() + timeout_s
        while True:
            with self.lock:
                if cond():
                    return True
            if time.monotonic() >= end:
                return False
            self._step()

    def run_for(self, seconds: float) -> None:
        self.wait(lambda: False, seconds)

    def peer_up(self, target: Tuple[int, int], timeout_s: float) -> bool:
        """Wait for a heartbeat from ``target`` ((0, 0) = any peer)."""
        def up():
            return any(p.up and (target == (0, 0) or (p.sys_id, p.comp_id) == target)
                       for p in self.node.peers)
        return self.wait(up, timeout_s)

    def latency(self, count: int = 10, interval_ms: int = 100, padding: int = 0,
                target: Tuple[int, int] = (0, 0), timeout_ms: int = 1000) -> "_latency.LatencyReport":
        """Send ``count`` Pings ``interval_ms`` apart and wait up to ``timeout_ms`` for the last
        answers."""
        with self.lock:
            probe = _latency.LatencyProbe(self.node, self.clock_us, target=target, padding=padding,
                                          timeout_us=timeout_ms * 1000)
        for i in range(count):
            with self.lock:
                probe.send()
            if i + 1 < count:
                self.run_for(interval_ms / 1000)
        self.wait(lambda: probe.outstanding == 0, timeout_ms / 1000)
        with self.lock:
            probe.expire()
            return probe.report()

    def throughput(self, mode: int, frames: int = 1000, payload_size: int = 64,
                   duration_ms: int = 0, rate_hz: int = 0, target: Tuple[int, int] = (0, 0),
                   test_id: int = 1, seed: int = 0x5EED, start_timeout_ms: int = 2000,
                   settle_ms: int = 300, timeout_s: float = 60.0) -> "_lt.LinkTestResult":
        """Run one link-test session. Start and Stop are retried until answered. The result's
        ``status`` is the responder's answer; ``report`` is None when there was none."""
        with self.lock:
            runner = _lt.LinkTestRunner(self.node, self.clock_us, target=target)
        kw = dict(test_id=test_id, seed=seed, payload_size=payload_size, frame_count=frames,
                  duration_ms=duration_ms, rate_hz=rate_hz)
        end = time.monotonic() + start_timeout_ms / 1000
        while True:
            with self.lock:
                runner.start(mode, **kw)
            if self.wait(lambda: runner.state != "starting", 0.25) or time.monotonic() > end:
                break
        if runner.state == "starting":
            return _lt.LinkTestResult(NO_ANSWER, None, payload_size)
        if runner.state == "failed":
            assert runner.result is not None  # set by the runner when it fails
            return runner.result
        self.wait(lambda: runner.sending_done, timeout_s)
        if mode != Mode.UPLINK and frames:
            self.wait(lambda: runner._counter is not None and runner._counter.received >= frames,
                      settle_ms / 1000 * 10)
        self.run_for(settle_ms / 1000)
        for _ in range(10):
            with self.lock:
                runner.stop()
            if self.wait(lambda: runner.state == "done", 0.5):
                break
        return runner.result if runner.result is not None else _lt.LinkTestResult(NO_ANSWER, None, payload_size)

    def integrity(self, mode: int = Mode.ECHO, frames: int = 1000, payload_size: int = 64,
                  **kw) -> "_lt.LinkTestResult":
        """A throughput run whose ``passed`` says whether every frame arrived intact, once."""
        return self.throughput(mode, frames=frames, payload_size=payload_size, **kw)

    def serve(self, seconds: Optional[float] = None) -> None:
        """Answer Pings and serve link tests for ``seconds`` (forever when None)."""
        with self.lock:
            _lt.LinkTestResponder(self.node)
        end = None if seconds is None else time.monotonic() + seconds
        while end is None or time.monotonic() < end:
            self._step(0.002)


class AsyncLinkSession:
    """The asyncio counterpart: ``pump`` is an async callable (e.g. one that sleeps and
    flushes the SDK's outbox)."""

    def __init__(self, node, pump, *, clock_us: Callable[[], int] = monotonic_us,
                 clock_ms: Callable[[], int] = monotonic_ms, poll: bool = True):
        self.node = node
        self.pump = pump
        self.clock_us = clock_us
        self.clock_ms = clock_ms
        self.poll = poll

    async def _step(self, seconds: float = 0.002) -> None:
        if self.poll:
            self.node.poll(self.clock_ms())
        await self.pump(seconds)

    async def wait(self, cond, timeout_s: float) -> bool:
        end = time.monotonic() + timeout_s
        while not cond():
            if time.monotonic() >= end:
                return False
            await self._step()
        return True

    async def latency(self, count: int = 10, interval_ms: int = 100, padding: int = 0,
                      target: Tuple[int, int] = (0, 0), timeout_ms: int = 1000):
        probe = _latency.LatencyProbe(self.node, self.clock_us, target=target, padding=padding,
                                      timeout_us=timeout_ms * 1000)
        for i in range(count):
            probe.send()
            await self.pump(0)
            if i + 1 < count:
                await self.wait(lambda: False, interval_ms / 1000)
        await self.wait(lambda: probe.outstanding == 0, timeout_ms / 1000)
        probe.expire()
        return probe.report()
