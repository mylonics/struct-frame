"""Latency probe: round-trip times measured with Ping/Pong (conformance § 9.6).

Every node answers Pings (``SystemNode.respond_to_ping``, on by default). A ``LatencyProbe`` on
the measuring side sends Pings carrying its own microsecond clock and turns the Pongs into
round-trip times. Like the node it is sans-IO: it reads time only from the ``clock_us``
callable you give it (an int of microseconds that does not wrap) and sends through the node.

    probe = LatencyProbe(node, clock_us=lambda: time.perf_counter_ns() // 1000, padding=32)
    probe.send()          # repeat at your interval; feed the node as usual
    probe.expire()        # count Pings that never got an answer
    print(probe.report())
"""

import math
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

try:
    from . import sf_system, system_frames
except ImportError:  # pragma: no cover - flat layout
    import sf_system
    import system_frames

U32 = 0xFFFFFFFF


@dataclass
class LatencyReport:
    """Statistics of a probe's round-trip times, in microseconds."""
    sent: int = 0
    received: int = 0
    lost: int = 0
    late: int = 0
    min_us: int = 0
    max_us: int = 0
    mean_us: float = 0.0
    p50_us: int = 0
    p95_us: int = 0
    p99_us: int = 0
    jitter_us: float = 0.0


def percentile(sorted_rtts: List[int], p: int) -> int:
    """Nearest rank: the value at index ceil(p/100 x n) - 1 of the ascending list (0 if empty)."""
    if not sorted_rtts:
        return 0
    rank = -(-p * len(sorted_rtts) // 100)        # ceil without floats
    return sorted_rtts[max(rank, 1) - 1]


def summarize(rtts_by_seq: List[Tuple[int, int]], sent: int, lost: int, late: int) -> LatencyReport:
    """A LatencyReport from (seq, rtt_us) pairs. Jitter is the mean absolute difference of
    consecutive round-trip times in sequence order."""
    in_order = [rtt for _seq, rtt in sorted(rtts_by_seq)]
    report = LatencyReport(sent=sent, received=len(in_order), lost=lost, late=late)
    if not in_order:
        return report
    ascending = sorted(in_order)
    report.min_us, report.max_us = ascending[0], ascending[-1]
    report.mean_us = sum(in_order) / len(in_order)
    report.p50_us = percentile(ascending, 50)
    report.p95_us = percentile(ascending, 95)
    report.p99_us = percentile(ascending, 99)
    if len(in_order) > 1:
        report.jitter_us = sum(abs(b - a) for a, b in zip(in_order, in_order[1:])) / (len(in_order) - 1)
    return report


class LatencyProbe:
    """Sends Pings through a node and measures the answers.

    ``target`` (sys, comp) is the node that should answer; (0, 0) asks any node, and then a
    Pong from anyone counts. ``padding`` bytes ride in each Ping's tail and come back in the
    Pong (a responder whose profile cannot carry them answers without). A Ping still
    unanswered after ``timeout_us`` is lost at the next ``expire``; its Pong, should it come,
    counts as late, as does a Pong for a sequence number the probe never sent or already
    counted.
    """

    def __init__(self, node, clock_us: Callable[[], int], target: Tuple[int, int] = (0, 0),
                 padding: int = 0, timeout_us: int = 1_000_000):
        limit = system_frames.tail_limit(node.config, sf_system.Ping.MSG_ID)
        if padding > limit:
            raise ValueError(f"padding of {padding} bytes exceeds the Ping tail limit ({limit}) "
                             f"of {node.config.name}")
        self.node = node
        self.clock_us = clock_us
        self.target = target
        self.padding = bytes(i & 0xFF for i in range(padding))
        self.timeout_us = timeout_us
        self.on_pong: Optional[Callable[[int, int], None]] = None    # (seq, rtt_us)
        self._seq = 0
        self._outstanding: Dict[int, int] = {}
        self._rtts: List[Tuple[int, int]] = []
        self._sent = 0
        self._lost = 0
        self._late = 0
        node.register(sf_system.Pong.MSG_ID, self._handle_pong)

    def send(self) -> bool:
        """Send the next Ping. Returns False (using no sequence number) when the link would
        block."""
        now = self.clock_us()
        ping = sf_system.Ping(t_send_us=now, seq=self._seq, target_sys=self.target[0],
                              target_comp=self.target[1])
        # Recorded before sending: on an in-process link the Pong can arrive inside the write.
        self._outstanding[self._seq] = now
        self._sent += 1
        if not self.node.send_system(ping, self.padding):
            self._outstanding.pop(self._seq, None)
            self._sent -= 1
            return False
        self._seq = (self._seq + 1) & U32
        return True

    def _handle_pong(self, frame, pong, _tail, _now_ms) -> None:
        if self.target != (0, 0) and (frame.system_id, frame.component_id) != self.target:
            return
        sent_at = self._outstanding.pop(pong.seq, None)
        if sent_at is None:
            self._late += 1
            return
        rtt = max(0, self.clock_us() - pong.t_send_us)
        self._rtts.append((pong.seq, rtt))
        if self.on_pong is not None:
            self.on_pong(pong.seq, rtt)

    def expire(self) -> int:
        """Count Pings older than ``timeout_us`` as lost; returns how many were lost now."""
        now = self.clock_us()
        old = [seq for seq, t in self._outstanding.items() if now - t > self.timeout_us]
        for seq in old:
            del self._outstanding[seq]
        self._lost += len(old)
        return len(old)

    @property
    def outstanding(self) -> int:
        return len(self._outstanding)

    def report(self) -> LatencyReport:
        return summarize(self._rtts, self._sent, self._lost, self._late)
