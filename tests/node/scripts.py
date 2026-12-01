#!/usr/bin/env python3
"""Node scripts for the cross-language node drivers (tests/node/README.md).

Each scenario is written here with readable helpers and expanded into a raw script whose
peer frames are hex bytes, so the drivers only need the raw commands. The expanded scripts
are committed in tests/node/scripts/ for reading and debugging::

    python tests/node/scripts.py --write    # rewrite tests/node/scripts/*.txt
    python tests/node/scripts.py --check    # fail when they are stale (tests do this too)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "src" / "struct_frame" / "boilerplate" / "py"))

import frame_profiles as fp  # noqa: E402
import sf_system as sf  # noqa: E402
import system_frames  # noqa: E402

SCRIPT_DIR = HERE / "scripts"
TABLE = {1: (8, 11, 22), 2: (32, 33, 44), 3: (100, 55, 66), 4: (1, 77, 88), 5: (200, 99, 111)}
PROFILES = {"standard": fp.PROFILE_STANDARD_CONFIG, "sensor": fp.PROFILE_SENSOR_CONFIG,
            "ipc": fp.PROFILE_IPC_CONFIG, "bulk": fp.PROFILE_BULK_CONFIG,
            "network": fp.PROFILE_NETWORK_CONFIG}


class Script:
    def __init__(self, profile: str, comment: str):
        self.profile = profile
        self.lines = [f"# {line}" for line in comment.strip().splitlines()] + [f"profile {profile}"]
        self.config = PROFILES[profile]

    def add(self, line: str) -> "Script":
        self.lines.append(line)
        return self

    def hb(self, now: int, sys_id: int = 2, comp_id: int = 1, seq: int = 0, **fields) -> "Script":
        """Feed a peer heartbeat (defaults: interval 100, protocol version 1)."""
        fields.setdefault("interval_ms", 100)
        fields.setdefault("protocol_version", 1)
        frame = system_frames.encode(self.config, sf.Heartbeat(**fields), seq=seq, sys_id=sys_id,
                                     comp_id=comp_id)
        desc = " ".join(f"{k}={v}" for k, v in fields.items() if k not in ("protocol_version",))
        return self.add(f"feed {now} {frame.hex()}  # heartbeat from {sys_id}/{comp_id} seq={seq} {desc}")

    def stats(self, now: int, sys_id: int = 2, comp_id: int = 1, seq: int = 0, **fields) -> "Script":
        frame = system_frames.encode(self.config, sf.LinkStats(**fields), seq=seq, sys_id=sys_id,
                                     comp_id=comp_id)
        return self.add(f"feed {now} {frame.hex()}  # LinkStats from {sys_id}/{comp_id}")

    def app(self, now: int, msg_id: int, payload: bytes, seq: int = 0, sys_id: int = 2,
            comp_id: int = 1) -> "Script":
        size, m1, m2 = TABLE[msg_id]
        assert len(payload) == size
        msg = type("App", (), {"MSG_ID": msg_id, "MAGIC1": m1, "MAGIC2": m2,
                               "serialize": lambda self: payload})()
        frame = fp.encode_message(self.config, msg, seq=seq, sys_id=sys_id, comp_id=comp_id)
        return self.add(f"feed {now} {frame.hex()}  # application message {msg_id} seq={seq}")

    def text(self) -> str:
        return "\n".join(self.lines) + "\n"


def cadence():
    s = Script("network", """
Heartbeat cadence: the first heartbeat goes on the first poll; a poll late by less than the
interval keeps the schedule (no drift); one late by a whole interval or more restarts it from
now (no burst catch-up).""")
    s.add("node sys=1 comp=1 wire_hash=0x12345678")
    s.add("heartbeat interval=100 k=3 stats_every=0 node_type=7")
    for t in (1000, 1050, 1099, 1100, 1150, 1230, 1299, 1300, 1650, 1700, 1749, 1750, 1850):
        s.add(f"poll {t}")
    s.add("state 1")
    s.add("poll 1950")
    return s


def timeout_boundary():
    s = Script("network", """
Peer timeout: a peer is down when more than k x its advertised interval has passed since its
last heartbeat. Exactly k x interval is still up; one millisecond later is down. A heartbeat
brings it back up. A peer that advertises interval 0 never times out.""")
    s.add("node sys=1 comp=1")
    s.add("heartbeat interval=100 k=3 enabled=0")
    s.hb(1000, counter=0, uptime_ms=0)
    s.hb(1000, sys_id=3, comp_id=1, counter=0, uptime_ms=0, interval_ms=0)
    s.add("poll 1300").add("peers")
    s.add("poll 1301").add("peers")
    s.add("poll 9999")
    s.hb(10000, seq=1, counter=1, uptime_ms=9000)
    s.add("peers")
    return s


def restarts():
    s = Script("network", """
Restarts: a counter or an uptime that went backwards is a restart (not lost heartbeats).
Otherwise a counter that jumps counts the missing heartbeats as lost.""")
    s.add("node sys=1 comp=1")
    s.hb(100, seq=0, counter=5, uptime_ms=500)
    s.hb(200, seq=1, counter=6, uptime_ms=600)
    s.hb(300, seq=2, counter=9, uptime_ms=900)       # 7 and 8 lost
    s.add("peers")
    s.hb(400, seq=3, counter=0, uptime_ms=0)         # restart by counter
    s.hb(500, seq=4, counter=1, uptime_ms=100)
    s.hb(600, seq=5, counter=2, uptime_ms=50)        # restart by uptime
    s.add("peers")
    return s


def wraps():
    s = Script("network", """
Wrap-safe arithmetic: a peer counter and uptime crossing 2^32, and the node's own clock
crossing 2^32, cause neither restarts nor timeouts.""")
    s.add("node sys=1 comp=1")
    s.add("heartbeat interval=100 k=3")
    top = 1 << 32
    s.add(f"poll {top - 150}")
    s.hb(top - 120, seq=0, counter=top - 2, uptime_ms=top - 100)
    s.add(f"poll {top - 50}")
    s.hb(top - 20, seq=1, counter=top - 1, uptime_ms=top - 20 + 0)
    s.add("poll 50")                                 # the node's clock wrapped
    s.hb(80, seq=2, counter=0, uptime_ms=80)
    s.add("poll 150")
    s.hb(180, seq=3, counter=1, uptime_ms=180)
    s.add("poll 250").add("peers")
    s.add("poll 480").add("peers")                   # 300 after the last heartbeat: still up
    s.add("poll 481").add("peers")
    return s


def state_and_schema():
    s = Script("network", """
State changes, and schema mismatches: reported once per change of the peer's hash, never
when either side's hash is 0.""")
    s.add("node sys=1 comp=1 wire_hash=0xAABBCCDD")
    s.hb(100, seq=0, counter=0, uptime_ms=0, state=0, wire_hash=0xAABBCCDD)
    s.hb(200, seq=1, counter=1, uptime_ms=100, state=1, wire_hash=0xAABBCCDD)
    s.hb(300, seq=2, counter=2, uptime_ms=200, state=1, wire_hash=0x11111111)
    s.hb(400, seq=3, counter=3, uptime_ms=300, state=2, wire_hash=0x11111111)
    s.hb(500, seq=4, counter=4, uptime_ms=400, state=2, wire_hash=0)
    s.hb(600, seq=5, counter=5, uptime_ms=500, state=2, wire_hash=0x22222222)
    s.hb(700, sys_id=4, comp_id=1, counter=0, uptime_ms=0, wire_hash=0x33333333)   # new peer
    s.add("peers")
    return s


def link_stats():
    s = Script("network", """
LinkStats after every Nth heartbeat (counter % N == 0), with the node's rx/tx counters and
its reader diagnostics; a received LinkStats is stored on its peer and reported. LinkStats
from an unknown node is ignored.""")
    s.add("node sys=1 comp=1")
    s.add("heartbeat interval=100 stats_every=2")
    s.hb(50, seq=0, counter=0, uptime_ms=0)
    s.add("feed 60 0102")                             # garbage: a sync recovery
    for t in (100, 200, 300, 400, 500):
        s.add(f"poll {t}")
    s.stats(510, seq=1, rx_bytes=1 << 40, tx_bytes=7, rx_frames=3, tx_frames=4, crc_failures=5,
            sync_recoveries=6, seq_gaps=7, len_errors=8)
    s.stats(520, sys_id=9, comp_id=9, rx_bytes=1)
    return s


def full_table():
    s = Script("network", """
A full peer table: a new peer beyond max_peers is ignored and counted in peers_dropped.""")
    s.add("node sys=1 comp=1")
    s.add("heartbeat interval=100 max_peers=2 enabled=0")
    s.hb(100, sys_id=2, counter=0, uptime_ms=0)
    s.hb(110, sys_id=3, counter=0, uptime_ms=0)
    s.hb(120, sys_id=4, counter=0, uptime_ms=0)
    s.hb(130, sys_id=4, seq=1, counter=1, uptime_ms=10)
    s.hb(140, sys_id=2, seq=1, counter=1, uptime_ms=40)
    s.add("peers")
    return s


def write_failure():
    s = Script("network", """
Write failure: a heartbeat the link refuses is skipped, not retried; its counter is used up
(the peer sees it as lost) and no sequence number is used.""")
    s.add("node sys=1 comp=1")
    s.add("heartbeat interval=100")
    s.add("poll 0").add("writefail 1").add("poll 100").add("poll 150").add("poll 200")
    s.add("writefail 1").add("send 4 aa").add("send 4 bb")
    return s


def no_ids():
    s = Script("standard", """
A profile without sys/comp ids (Standard): every peer is (0, 0), the node at the other end.""")
    s.add("node sys=5 comp=6")
    s.add("heartbeat interval=100")
    s.add("poll 0")
    s.hb(10, counter=0, uptime_ms=0)
    s.hb(110, counter=1, uptime_ms=100)
    s.add("poll 100").add("peers").add("poll 500")
    return s


def ipc():
    s = Script("ipc", """
IPC (no header, no length): heartbeats are sized from SYS_MSG_ID; application frames pass
through.""")
    s.add("node sys=1 comp=1")
    s.add("heartbeat interval=100")
    s.add("poll 0")
    s.hb(10, counter=0, uptime_ms=0)
    s.app(20, 4, b"\x42")
    s.hb(110, counter=1, uptime_ms=100)
    s.add("send 1 0102030405060708")
    s.add("peers")
    return s


def shared_sequence():
    s = Script("network", """
Application frames and system messages share one sequence space, sending and receiving: the
node numbers both from one counter, and a gap is found across both.""")
    s.add("node sys=1 comp=1")
    s.add("heartbeat interval=100")
    s.add("poll 0").add("send 4 01").add("send 1 0102030405060708").add("poll 100").add("send 4 02")
    s.app(10, 4, b"\x10", seq=0)
    s.hb(20, seq=1, counter=0, uptime_ms=0)
    s.app(30, 2, bytes(range(32)), seq=2)
    s.hb(40, seq=4, counter=1, uptime_ms=20)          # seq 3 lost: one gap
    s.app(50, 4, b"\x11", seq=5)
    return s


def corrupted():
    s = Script("network", """
A corrupted frame between heartbeats is a CRC failure; the heartbeats around it still count,
and the heartbeat it hid is counted as lost.""")
    s.add("node sys=1 comp=1")
    s.hb(100, seq=0, counter=0, uptime_ms=0)
    bad = bytearray(system_frames.encode(PROFILES["network"], sf.Heartbeat(counter=1, uptime_ms=100,
                                                                             interval_ms=100), seq=1, sys_id=2, comp_id=1))
    bad[-3] ^= 0xFF
    s.add(f"feed 200 {bad.hex()}  # heartbeat counter=1 with a corrupted byte")
    s.hb(300, seq=2, counter=2, uptime_ms=200)
    s.add("peers")
    return s


def chunked():
    s = Script("network", """
Frames split across feeds, and several frames in one feed.""")
    s.add("node sys=1 comp=1")
    a = system_frames.encode(PROFILES["network"], sf.Heartbeat(counter=0, uptime_ms=0, interval_ms=100),
                             seq=0, sys_id=2, comp_id=1)
    b = system_frames.encode(PROFILES["network"], sf.Heartbeat(counter=1, uptime_ms=100, interval_ms=100),
                             seq=1, sys_id=2, comp_id=1)
    s.add(f"feed 10 {a[:5].hex()}").add(f"feed 20 {a[5:].hex()}{b[:3].hex()}").add(f"feed 30 {b[3:].hex()}")
    s.add("peers")
    return s


SCENARIOS = {f.__name__: f for f in (cadence, timeout_boundary, restarts, wraps, state_and_schema,
                                     link_stats, full_table, write_failure, no_ids, ipc,
                                     shared_sequence, corrupted, chunked)}


def scripts() -> dict:
    return {name: build().text() for name, build in SCENARIOS.items()}


def stale() -> list:
    want = scripts()
    have = {p.stem: p.read_text(encoding="utf-8") for p in SCRIPT_DIR.glob("*.txt")}
    return sorted(n for n in set(want) | set(have) if want.get(n) != have.get(n))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true")
    group.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.write:
        SCRIPT_DIR.mkdir(exist_ok=True)
        for p in SCRIPT_DIR.glob("*.txt"):
            p.unlink()
        for name, text in scripts().items():
            (SCRIPT_DIR / f"{name}.txt").write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {len(SCENARIOS)} scripts to {SCRIPT_DIR}")
        return 0
    bad = stale()
    if bad:
        print("stale node scripts (run python tests/node/scripts.py --write): " + ", ".join(bad))
        return 1
    print("node scripts are up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
