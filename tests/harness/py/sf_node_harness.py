"""Python node harness: sf_node_harness.py <sys> <comp> <interval_ms> [k] [mode ...]

Runs a SystemNode on the Network profile with heartbeats enabled over binary stdin/stdout,
using the real monotonic clock, and prints its events on stderr (one line each, the node
driver's ``event ...`` format, tests/node/README.md). Used by tests/harness/relay.py.

Modes (after k):

* none: answer Pings (always on) and serve link tests (``LinkTestResponder``).
* ``latency <count> <target_sys> <target_comp> [padding]``: once the target is up, send
  ``count`` Pings 10 ms apart, wait 500 ms, expire, print the ``latency ...`` line and exit.
* ``linktest <mode> <frames> <payload> <target_sys> <target_comp>``: once the target is up, run
  one link-test session (UPLINK 0, DOWNLINK 1, ECHO 2; rate unlimited), stop 300 ms after the
  sending side is done, print the ``event linktest_done ...`` line and exit.
"""
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src" / "struct_frame" / "boilerplate" / "py"))

import frame_profiles as fp  # noqa: E402
import latency  # noqa: E402
import link_test as lt  # noqa: E402
import sf_system  # noqa: E402
import system_node as sn  # noqa: E402


def main() -> int:
    sys_id, comp_id, interval = (int(x) for x in sys.argv[1:4])
    k = int(sys.argv[4]) if len(sys.argv) > 4 else 3
    mode = sys.argv[5:]
    out = sys.stdout.buffer
    err = sys.stderr

    def write(frame: bytes) -> bool:
        try:
            out.write(frame)
            out.flush()
            return True
        except (BrokenPipeError, OSError):
            return False

    def event(text: str) -> None:
        err.write(text + "\n")
        err.flush()

    node = sn.SystemNode(fp.PROFILE_NETWORK_CONFIG, None, write, sys_id=sys_id, comp_id=comp_id,
                         heartbeat=sn.HeartbeatConfig(enabled=True, interval_ms=interval, timeout_factor=k))
    node.state = sf_system.NodeState.ACTIVE
    e = node.events
    e.on_peer_up = lambda p: event(f"event peer_up {p.sys_id} {p.comp_id}")
    e.on_peer_down = lambda p: event(f"event peer_down {p.sys_id} {p.comp_id}")
    e.on_restart = lambda p: event(f"event restart {p.sys_id} {p.comp_id} {p.counter} {p.uptime_ms}")
    e.on_state_change = lambda p, old: event(f"event state_change {p.sys_id} {p.comp_id} {old} {p.state}")
    e.on_schema_mismatch = lambda p, h: event(f"event schema_mismatch {p.sys_id} {p.comp_id} 0x{h:08x}")

    lock = threading.Lock()
    done = threading.Event()
    start = time.monotonic()

    def now_ms() -> int:
        return int((time.monotonic() - start) * 1000) & 0xFFFFFFFF

    start_us = time.perf_counter_ns() // 1000

    def now_us() -> int:
        # perf_counter: monotonic ticks at ~15.6 ms on Windows, too coarse for round trips.
        return time.perf_counter_ns() // 1000 - start_us

    def reader() -> None:
        fd = sys.stdin.buffer.fileno()
        while True:
            data = os.read(fd, 4096)
            if not data:
                done.set()
                return
            with lock:
                node.feed(data, now_ms())

    def target_up(target) -> bool:
        return any((p.sys_id, p.comp_id) == target and p.up for p in node.peers)

    def step(seconds: float = 0.002) -> None:
        with lock:
            node.poll(now_ms())
        time.sleep(seconds)

    def wait(cond, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while not done.is_set() and time.monotonic() < end:
            with lock:
                if cond():
                    return True
            step()
        return False

    if not mode:
        lt.LinkTestResponder(node)
    threading.Thread(target=reader, daemon=True).start()
    event("ready")

    if mode and mode[0] == "latency":
        count, tsys, tcomp = int(mode[1]), int(mode[2]), int(mode[3])
        padding = int(mode[4]) if len(mode) > 4 else 0
        probe = latency.LatencyProbe(node, now_us, target=(tsys, tcomp), padding=padding, timeout_us=400_000)
        if not wait(lambda: target_up((tsys, tcomp)), 10):
            event("error target not up")
            return 2
        for _ in range(count):
            with lock:
                probe.send()
            wait(lambda: False, 0.01)
        wait(lambda: probe.outstanding == 0, 0.5)
        with lock:
            probe.expire()
            r = probe.report()
        event(f"latency {r.sent} {r.received} {r.lost} {r.late} {r.min_us} {r.max_us} {r.mean_us:.3f} "
              f"{r.p50_us} {r.p95_us} {r.p99_us} {r.jitter_us:.3f}")
        return 0

    if mode and mode[0] == "linktest":
        lmode, frames, payload, tsys, tcomp = (int(x) for x in mode[1:6])
        runner = lt.LinkTestRunner(node, now_us, target=(tsys, tcomp))
        if not wait(lambda: target_up((tsys, tcomp)), 10):
            event("error target not up")
            return 2
        with lock:
            runner.start(lmode, test_id=1, seed=0xC0FFEE, payload_size=payload, frame_count=frames)
        if not wait(lambda: runner.state != "starting", 2):
            event("error no ack")
            return 2
        wait(lambda: runner.state != "running" or runner.sending_done, 30)
        if lmode != lt.Mode.UPLINK:
            # DOWNLINK/ECHO: give the last frames time to arrive.
            counter = runner._counter
            wait(lambda: counter is not None and counter.received >= frames, 5)
        wait(lambda: False, 0.3)
        with lock:
            runner.stop()
        wait(lambda: runner.state in ("done", "failed"), 2)
        res = runner.result
        r = res.report if res else None
        if r is None:
            event(f"event linktest_done {runner.state} {runner.status}")
        else:
            event(f"event linktest_done {runner.state} {res.status} {r.frames_received} {r.frames_corrupted} "
                  f"{r.frames_lost} {r.frames_duplicate} {r.frames_reordered} {r.bytes_received} "
                  f"{r.first_to_last_us} {r.crc_failures} {r.sync_recoveries}")
        return 0

    while not done.is_set():
        step()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
