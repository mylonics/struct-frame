"""Python node harness: sf_node_harness.py <sys> <comp> <interval_ms> [k]

Runs a SystemNode on the Network profile with heartbeats enabled over binary stdin/stdout,
using the real monotonic clock, and prints its events on stderr (one line each, the node
driver's ``event ...`` format, tests/node/README.md). Used by tests/harness/relay.py."""
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src" / "struct_frame" / "boilerplate" / "py"))

import frame_profiles as fp  # noqa: E402
import sf_system  # noqa: E402
import system_node as sn  # noqa: E402


def main() -> int:
    sys_id, comp_id, interval = (int(x) for x in sys.argv[1:4])
    k = int(sys.argv[4]) if len(sys.argv) > 4 else 3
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

    def reader() -> None:
        fd = sys.stdin.buffer.fileno()
        while True:
            data = os.read(fd, 4096)
            if not data:
                done.set()
                return
            with lock:
                node.feed(data, now_ms())

    threading.Thread(target=reader, daemon=True).start()
    event("ready")
    while not done.is_set():
        with lock:
            node.poll(now_ms())
        time.sleep(0.002)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
