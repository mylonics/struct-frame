"""Link tests: throughput and integrity sessions between two nodes (conformance § 9.7).

A session is started by an initiator (``LinkTestRunner``) and served by a responder
(``LinkTestResponder``). Data frames are ``LinkTestData`` messages whose tail is a
pseudo-random pattern (``prbs``) both sides can compute, so the receiving side can tell
received, lost, duplicate, reordered and corrupted frames apart exactly (``LinkTestCounter``).

Modes: UPLINK (the initiator sends, the responder counts and reports), DOWNLINK (the
responder sends, the initiator counts) and ECHO (the initiator sends, the responder sends each
frame back, the initiator counts). Everything is sans-IO: the classes run inside a
``SystemNode`` (its ``poll`` drives the senders) and read time only from the node's
milliseconds and, on the initiator, a ``clock_us`` callable.
"""

from dataclasses import dataclass
from typing import Callable, Optional, Set, Tuple

try:
    from . import sf_system, system_frames
    from .system_node import u32_diff
except ImportError:  # pragma: no cover - flat layout
    import sf_system
    import system_frames
    from system_node import u32_diff

U32 = 0xFFFFFFFF
WINDOW = 256            # sequence numbers remembered below the highest one
MAX_BURST = 32          # data frames a sender writes per poll at most
IDLE_GRACE_MS = 2000    # a responder ends a session after duration_ms + this without data

Mode = sf_system.LinkTestMode
Status = sf_system.LinkTestStatus


# --------------------------------------------------------------------------- PRBS

def splitmix32(x: int) -> int:
    x = (x + 0x9E3779B9) & U32
    x ^= x >> 16
    x = (x * 0x85EBCA6B) & U32
    x ^= x >> 13
    x = (x * 0xC2B2AE35) & U32
    x ^= x >> 16
    return x


def prbs(seed: int, test_id: int, seq: int, n: int) -> bytes:
    """The ``n``-byte pattern of data frame ``seq``: xorshift32 seeded from (seed, test_id, seq)."""
    x = splitmix32(splitmix32((seed ^ test_id) & U32) ^ (seq & U32)) or 0x9E3779B9
    out = bytearray(n)
    for i in range(n):
        x ^= (x << 13) & U32
        x ^= x >> 17
        x ^= (x << 5) & U32
        out[i] = x & 0xFF
    return bytes(out)


# --------------------------------------------------------------------------- counting

class LinkTestCounter:
    """The receiving side's counters (§ 9.7). Feed every data frame of the session to ``add``."""

    def __init__(self, seed: int, test_id: int, payload_size: int, frame_count: int,
                 crc_start: int = 0, sync_start: int = 0):
        self.seed, self.test_id = seed, test_id
        self.payload_size, self.frame_count = payload_size, frame_count
        self.crc_start, self.sync_start = crc_start, sync_start
        self.highest = -1
        self._seen: Set[int] = set()  # sequence numbers in (highest - WINDOW, highest]
        self.missing = 0
        self.received = 0
        self.corrupted = 0
        self.duplicate = 0
        self.reordered = 0
        self.bytes_received = 0
        self.first_us: Optional[int] = None
        self.last_us = 0

    def add(self, seq: int, tail: bytes, wire_len: int, now_us: int) -> None:
        if bytes(tail) != prbs(self.seed, self.test_id, seq, self.payload_size):
            self.corrupted += 1
            return
        if seq > self.highest:
            self.missing += seq - self.highest - 1
            self.highest = seq
            low = seq - WINDOW
            self._seen = {s for s in self._seen if s > low}
            self._seen.add(seq)
        elif seq > self.highest - WINDOW:
            if seq in self._seen:
                self.duplicate += 1
                return
            self.reordered += 1
            self.missing -= 1
            self._seen.add(seq)
        else:
            self.duplicate += 1           # older than the window: cannot be told apart
            return
        self.received += 1
        self.bytes_received += wire_len
        if self.first_us is None:
            self.first_us = now_us
        self.last_us = now_us

    def lost(self) -> int:
        lost = self.missing
        if self.frame_count and self.highest + 1 < self.frame_count:
            lost += self.frame_count - (self.highest + 1)
        return lost

    def report(self, crc_now: int = 0, sync_now: int = 0) -> "sf_system.LinkTestReport":
        span = (self.last_us - self.first_us) if self.first_us is not None else 0
        return sf_system.LinkTestReport(
            bytes_received=self.bytes_received, frames_received=self.received & U32,
            frames_corrupted=self.corrupted & U32, frames_lost=self.lost() & U32,
            frames_duplicate=self.duplicate & U32, frames_reordered=self.reordered & U32,
            first_to_last_us=span & U32, crc_failures=(crc_now - self.crc_start) & U32,
            sync_recoveries=(sync_now - self.sync_start) & U32, test_id=self.test_id)


# --------------------------------------------------------------------------- sending

class _DataSender:
    """Sends a session's data frames from ``poll``: paced at ``rate_hz`` (0 = as fast as the
    link accepts, at most MAX_BURST per poll), until ``frame_count`` frames or ``duration_ms``
    (0 = unlimited). A refused frame is retried on the next poll, never skipped."""

    def __init__(self, node, start: "sf_system.LinkTestStart", start_ms: int):
        self.node = node
        self.start = start
        self.start_ms = start_ms
        self.next_seq = 0
        self.done = False

    def poll(self, now_ms: int) -> int:
        s = self.start
        sent = 0
        while not self.done and sent < MAX_BURST:
            if s.frame_count and self.next_seq >= s.frame_count:
                self.done = True
                break
            if s.duration_ms and u32_diff(now_ms, self.start_ms) >= s.duration_ms:
                self.done = True
                break
            if s.rate_hz:
                due = (self.start_ms + self.next_seq * 1000 // s.rate_hz) & U32
                if u32_diff(now_ms, due) < 0:
                    break
            data = sf_system.LinkTestData(seq=self.next_seq, test_id=s.test_id)
            if not self.node.send_system(data, prbs(s.seed, s.test_id, self.next_seq, s.payload_size)):
                break
            self.next_seq = (self.next_seq + 1) & U32
            sent += 1
        return sent


def _snapshot(node) -> Tuple[int, int]:
    d = node.diagnostics
    return d.cnt_crc_failures, d.cnt_sync_recoveries


# --------------------------------------------------------------------------- responder

class LinkTestResponder:
    """Serves link-test sessions on a node (one at a time). Enable it with
    ``LinkTestResponder(node)``; it sets ``Capability.LINK_TEST`` in the node's heartbeats."""

    def __init__(self, node):
        self.node = node
        self.session: Optional[dict] = None
        self.last_report = None          # resent when a Stop is repeated
        cap = sf_system.Capability.LINK_TEST
        node.register(sf_system.LinkTestStart.MSG_ID, self._on_start, cap)
        node.register(sf_system.LinkTestData.MSG_ID, self._on_data, cap)
        node.register(sf_system.LinkTestStop.MSG_ID, self._on_stop, cap)
        node.add_poller(self._poll)

    def _ack(self, test_id: int, status: int) -> None:
        limit = system_frames.tail_limit(self.node.config, sf_system.LinkTestData.MSG_ID)
        self.node.send_system(sf_system.LinkTestAck(max_tail=limit, test_id=test_id, status=status))

    def _on_start(self, frame, start, _tail, now_ms) -> None:
        if not self.node.addressed_to_me(start.target_sys, start.target_comp):
            return
        peer = (frame.system_id, frame.component_id)
        s = self.session
        if s is not None:
            same = s["peer"] == peer and s["start"].serialize() == start.serialize()
            self._ack(start.test_id, Status.OK if same else Status.BUSY)
            return
        limit = system_frames.tail_limit(self.node.config, sf_system.LinkTestData.MSG_ID)
        if start.mode not in (Mode.UPLINK, Mode.DOWNLINK, Mode.ECHO):
            status = Status.UNSUPPORTED
        elif start.payload_size > limit:
            status = Status.TOO_LARGE
        else:
            status = Status.OK
            crc, sync = _snapshot(self.node)
            self.session = {
                "peer": peer, "start": start, "last_ms": now_ms,
                "counter": LinkTestCounter(start.seed, start.test_id, start.payload_size,
                                           start.frame_count, crc, sync)
                if start.mode == Mode.UPLINK else None,
                "sender": _DataSender(self.node, start, now_ms) if start.mode == Mode.DOWNLINK else None,
            }
            self.last_report = None
        self._ack(start.test_id, status)

    def _on_data(self, frame, data, tail, now_ms) -> None:
        s = self.session
        if s is None or data.test_id != s["start"].test_id or (frame.system_id, frame.component_id) != s["peer"]:
            return
        s["last_ms"] = now_ms
        mode = s["start"].mode
        if mode == Mode.UPLINK:
            s["counter"].add(data.seq, tail, frame.frame_size, now_ms * 1000)
        elif mode == Mode.ECHO:
            self.node.send_system(data, tail)      # sent back unchanged; refused echoes are dropped

    def _on_stop(self, frame, stop, _tail, _now_ms) -> None:
        s = self.session
        if s is None:
            if self.last_report is not None and self.last_report.test_id == stop.test_id:
                self.node.send_system(self.last_report)
            return
        if stop.test_id != s["start"].test_id or (frame.system_id, frame.component_id) != s["peer"]:
            return
        if s["counter"] is not None:
            self.last_report = s["counter"].report(*_snapshot(self.node))
            self.node.send_system(self.last_report)
        self.session = None

    def _poll(self, now_ms: int) -> None:
        s = self.session
        if s is None:
            return
        if s["sender"] is not None and not s["sender"].done:
            if s["sender"].poll(now_ms):
                s["last_ms"] = now_ms
        elif u32_diff(now_ms, s["last_ms"]) > s["start"].duration_ms + IDLE_GRACE_MS:
            self.session = None                   # the initiator went away


# --------------------------------------------------------------------------- initiator

@dataclass
class LinkTestResult:
    """A finished session: the receiving side's report plus derived rates."""
    status: int
    report: Optional["sf_system.LinkTestReport"]
    payload_size: int = 0

    @property
    def bytes_per_s(self) -> float:
        r = self.report
        return r.bytes_received * 1e6 / r.first_to_last_us if r and r.first_to_last_us else 0.0

    @property
    def frames_per_s(self) -> float:
        r = self.report
        return r.frames_received * 1e6 / r.first_to_last_us if r and r.first_to_last_us else 0.0

    @property
    def goodput_bytes_per_s(self) -> float:
        r = self.report
        return (r.frames_received * self.payload_size * 1e6 / r.first_to_last_us
                if r and r.first_to_last_us else 0.0)

    @property
    def passed(self) -> bool:
        """Integrity: no corrupted, lost or duplicate frames."""
        r = self.report
        return (self.status == Status.OK and r is not None and r.frames_corrupted == 0
                and r.frames_lost == 0 and r.frames_duplicate == 0)


class LinkTestRunner:
    """Runs one link-test session against ``target`` (sys, comp; (0, 0) = any node).

    ``start`` sends LinkTestStart; once the responder acks OK the session runs (the node's
    ``poll`` sends the data in UPLINK and ECHO). ``stop`` ends it: in UPLINK the result comes
    with the responder's LinkTestReport, in DOWNLINK and ECHO it is counted here. ``state``
    is one of idle, starting, running, stopping, done, failed.
    """

    def __init__(self, node, clock_us: Callable[[], int], target: Tuple[int, int] = (0, 0)):
        self.node = node
        self.clock_us = clock_us
        self.target = target
        self.state = "idle"
        self.status = Status.OK
        self.max_tail = 0
        self.result: Optional[LinkTestResult] = None
        self.on_ack: Optional[Callable[[int, int], None]] = None          # (status, max_tail)
        self.on_done: Optional[Callable[[LinkTestResult], None]] = None
        self._start: Optional[sf_system.LinkTestStart] = None
        self._sender: Optional[_DataSender] = None
        self._counter: Optional[LinkTestCounter] = None
        cap = 0
        node.register(sf_system.LinkTestAck.MSG_ID, self._on_ack, cap)
        node.register(sf_system.LinkTestData.MSG_ID, self._on_data, cap)
        node.register(sf_system.LinkTestReport.MSG_ID, self._on_report, cap)
        node.add_poller(self._poll)

    def start(self, mode: int, *, test_id: int = 1, seed: int = 1, payload_size: int = 64,
              frame_count: int = 0, duration_ms: int = 0, rate_hz: int = 0) -> bool:
        """Send LinkTestStart (again, to retry a Start whose Ack was lost)."""
        self._start = sf_system.LinkTestStart(
            frame_count=frame_count, duration_ms=duration_ms, seed=seed, payload_size=payload_size,
            rate_hz=rate_hz, test_id=test_id, mode=mode, target_sys=self.target[0],
            target_comp=self.target[1])
        self.state = "starting"
        self.result = None
        return self.node.send_system(self._start)

    def _from_target(self, frame) -> bool:
        return self.target == (0, 0) or (frame.system_id, frame.component_id) == self.target

    def _on_ack(self, frame, ack, _tail, now_ms) -> None:
        s = self._start
        if s is None or self.state != "starting" or ack.test_id != s.test_id or not self._from_target(frame):
            return
        self.status, self.max_tail = ack.status, ack.max_tail
        if self.on_ack is not None:
            self.on_ack(ack.status, ack.max_tail)
        if ack.status != Status.OK:
            self.state = "failed"
            self._finish(None)
            return
        self.state = "running"
        if s.mode == Mode.UPLINK or s.mode == Mode.ECHO:
            self._sender = _DataSender(self.node, s, now_ms)
        if s.mode == Mode.DOWNLINK or s.mode == Mode.ECHO:
            crc, sync = _snapshot(self.node)
            self._counter = LinkTestCounter(s.seed, s.test_id, s.payload_size, s.frame_count, crc, sync)

    def _on_data(self, frame, data, tail, _now_ms) -> None:
        if (self._counter is not None and self._start is not None and self.state in ("running", "stopping")
                and data.test_id == self._start.test_id and self._from_target(frame)):
            self._counter.add(data.seq, tail, frame.frame_size, self.clock_us())

    def _on_report(self, frame, report, _tail, _now_ms) -> None:
        if (self.state == "stopping" and self._start is not None and self._start.mode == Mode.UPLINK
                and report.test_id == self._start.test_id and self._from_target(frame)):
            self._finish(report)

    def _poll(self, now_ms: int) -> None:
        if self.state == "running" and self._sender is not None:
            self._sender.poll(now_ms)

    @property
    def sending_done(self) -> bool:
        """True once every data frame this side sends went out (UPLINK, ECHO) or the side
        sends none (DOWNLINK)."""
        return self._sender is None or self._sender.done

    def stop(self) -> bool:
        """Send LinkTestStop (again, to retry). DOWNLINK and ECHO finish at once."""
        if self._start is None or self.state not in ("running", "stopping"):
            return False
        ok = self.node.send_system(sf_system.LinkTestStop(test_id=self._start.test_id))
        if self._start.mode == Mode.UPLINK:
            self.state = "stopping"
        elif self.state == "running" and self._counter is not None:
            self._finish(self._counter.report(*_snapshot(self.node)))
        return ok

    def _finish(self, report) -> None:
        if report is not None:
            self.state = "done"
        self.result = LinkTestResult(self.status, report, self._start.payload_size if self._start else 0)
        if self.on_done is not None:
            self.on_done(self.result)
