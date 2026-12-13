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
import link_test as lt  # noqa: E402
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

    def msg(self, now: int, message, tail: bytes = b"", seq: int = 0, sys_id: int = 2,
            comp_id: int = 1, note: str = "") -> "Script":
        """Feed any system message from a peer."""
        frame = system_frames.encode(self.config, message, tail=tail, seq=seq, sys_id=sys_id,
                                     comp_id=comp_id)
        return self.add(f"feed {now} {frame.hex()}  # {type(message).__name__} from {sys_id}/{comp_id}"
                        f"{' ' + note if note else ''}")

    def data(self, now: int, seed: int, test_id: int, data_seq: int, size: int, corrupt: bool = False,
             **kw) -> "Script":
        """Feed a LinkTestData frame (``seq=`` in ``kw`` is the frame's header sequence)."""
        tail = bytearray(lt.prbs(seed, test_id, data_seq, size))
        if corrupt:
            tail[0] ^= 0xFF
        kw.setdefault("note", f"data seq={data_seq}{' corrupted' if corrupt else ''}")
        return self.msg(now, sf.LinkTestData(seq=data_seq, test_id=test_id), bytes(tail), **kw)

    def requires(self, feature: str) -> "Script":
        """Mark the script as needing a feature only some runtimes have (C has no initiators)."""
        self.lines.insert(0, f"# requires: {feature}")
        return self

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


def ping_responder():
    s = Script("network", """
Ping responder (on by default, reads no clock): a Ping for this node (or for any node) is
answered with a Pong echoing its time, sequence and padding, and max_tail set to this
profile's Pong tail limit. A Ping for another node is ignored; with the responder off nothing
is answered.""")
    s.add("node sys=3 comp=4")
    s.msg(10, sf.Ping(t_send_us=123456789012, seq=7, target_sys=0, target_comp=0), b"abc", seq=0)
    s.msg(20, sf.Ping(t_send_us=5, seq=8, target_sys=3, target_comp=4), bytes(range(40)), seq=1)
    s.msg(30, sf.Ping(t_send_us=6, seq=9, target_sys=3, target_comp=0), seq=2)
    s.msg(40, sf.Ping(t_send_us=7, seq=10, target_sys=9, target_comp=0), seq=3, note="for node 9")
    s.msg(50, sf.Ping(t_send_us=8, seq=11, target_sys=3, target_comp=5), seq=4, note="for 3/5")
    s.add("pingresp 0")
    s.msg(60, sf.Ping(t_send_us=9, seq=12), seq=5, note="responder off")
    s.add("pingresp 1")
    s.add("writefail 1")
    s.msg(70, sf.Ping(t_send_us=10, seq=13), seq=6, note="answer refused by the link")
    s.msg(80, sf.Ping(t_send_us=11, seq=14), seq=7)
    return s


def ping_ipc():
    s = Script("ipc", """
Ping on a profile without a length field: no padding travels, the Pong says max_tail 0.""")
    s.add("node sys=1 comp=1")
    s.msg(10, sf.Ping(t_send_us=99, seq=1))
    return s


def latency_probe():
    s = Script("network", """
Latency probe: Pings carry the probe's microsecond clock; each Pong gives rtt = now - t_send_us.
A Pong for a sequence number never sent, counted already or expired is late; an unanswered
Ping past timeout_us is lost at expire. Pongs from a node other than the target are ignored.
Report: nearest-rank percentiles, mean, jitter = mean |rtt[i] - rtt[i-1]| in sequence order.""")
    s.requires("initiator")
    s.add("node sys=1 comp=1")
    s.add("probe target_sys=2 target_comp=1 padding=4 timeout_us=50000")
    times = [1000, 2000, 3000, 4000, 5000, 6000]
    rtts = [300, 250, 400, 0, 1200, 275]          # seq 3 is never answered
    for seq, t in enumerate(times):
        s.add(f"clock_us {t}").add("ping")
    for seq, (t, rtt) in enumerate(zip(times, rtts)):
        if seq == 3:
            continue
        s.add(f"clock_us {t + rtt}")
        s.msg(10 + seq, sf.Pong(t_send_us=t, seq=seq, max_tail=1024), bytes(range(4)), seq=seq)
    s.msg(30, sf.Pong(t_send_us=1000, seq=0), seq=10, note="a duplicate: late")
    s.msg(31, sf.Pong(t_send_us=1, seq=77), seq=11, note="never sent: late")
    s.msg(32, sf.Pong(t_send_us=2000, seq=1), sys_id=5, seq=12, note="from another node: ignored")
    s.add("clock_us 60000").add("expire")
    s.add("clock_us 61000")
    s.msg(40, sf.Pong(t_send_us=4000, seq=3), seq=13, note="after it expired: late")
    s.add("latency")
    return s


def latency_wrap():
    s = Script("network", """
Latency statistics on even and odd counts, and a single answer (jitter 0).""")
    s.requires("initiator")
    s.add("node sys=1 comp=1")
    s.add("probe")
    s.add("clock_us 10").add("ping").add("clock_us 1010")
    s.msg(1, sf.Pong(t_send_us=10, seq=0))
    s.add("latency")
    for seq, rtt in enumerate([7, 3, 9, 1, 5, 11, 13, 2], start=1):
        s.add(f"clock_us {seq * 100}").add("ping").add(f"clock_us {seq * 100 + rtt}")
        s.msg(2 + seq, sf.Pong(t_send_us=seq * 100, seq=seq), seq=seq)
    s.add("latency")
    return s


def linktest_uplink_responder():
    s = Script("network", """
Link-test responder, UPLINK: the initiator sends; the responder counts with the exact algorithm
(received, lost, duplicate, reordered, corrupted, 256-number window: a frame older than the
window counts as a duplicate) and answers Stop with a LinkTestReport. A repeated Stop resends
the report. Only the session's peer and test id count.""")
    s.add("node sys=2 comp=1")
    s.add("linktest_responder")
    seed, tid, size = 0x1234, 5, 16
    s.msg(100, sf.LinkTestStart(frame_count=400, seed=seed, payload_size=size, test_id=tid, mode=0), sys_id=1)
    t = 110
    for seq in (0, 1, 2, 4):
        s.data(t, seed, tid, seq, size, sys_id=1, seq=seq); t += 1
    s.data(t, seed, tid, 4, size, sys_id=1, seq=5); t += 1            # duplicate
    s.data(t, seed, tid, 3, size, sys_id=1, seq=6); t += 1            # reordered
    s.data(t, seed, tid, 5, size, corrupt=True, sys_id=1, seq=7); t += 1
    s.data(t, seed, tid, 300, size, sys_id=1, seq=8); t += 1          # 295 missing
    s.data(t, seed, tid, 40, size, sys_id=1, seq=9); t += 1           # older than the window
    s.data(t, seed, tid, 45, size, sys_id=1, seq=10); t += 1          # inside it: reordered
    s.data(t, seed, tid, 44, size, sys_id=1, seq=11); t += 1          # at the window edge: duplicate
    s.data(t, seed, 9, 301, size, sys_id=1, seq=12, ); t += 1         # another test id: ignored
    s.data(t, seed, tid, 302, size, sys_id=7, seq=13); t += 1         # another node: ignored
    s.msg(t, sf.LinkTestStop(test_id=tid), sys_id=1, seq=14); t += 1
    s.msg(t, sf.LinkTestStop(test_id=tid), sys_id=1, seq=15, note="repeated: the report again")
    return s


def linktest_start_answers():
    s = Script("standard", """
LinkTestStart answers: TOO_LARGE for a payload above this profile's LinkTestData tail limit
(Standard: 255 - 1 - 5 = 249), UNSUPPORTED for an unknown mode, BUSY while a session runs (a
repeat of the same Start is re-acked OK), and a Start for another node is ignored. A session
the initiator abandons ends after duration_ms + 2 s without data.""")
    s.add("node sys=2 comp=1")
    s.add("linktest_responder")
    s.msg(10, sf.LinkTestStart(payload_size=250, test_id=1, mode=0))
    s.msg(20, sf.LinkTestStart(payload_size=249, test_id=2, mode=3))
    s.msg(30, sf.LinkTestStart(payload_size=249, test_id=3, mode=0, duration_ms=500))
    s.msg(40, sf.LinkTestStart(payload_size=249, test_id=3, mode=0, duration_ms=500), note="repeat")
    s.msg(50, sf.LinkTestStart(payload_size=8, test_id=4, mode=0))
    s.msg(60, sf.LinkTestStart(payload_size=8, test_id=6, mode=0, target_sys=9), note="for node 9")
    s.add("poll 2530")                       # 2500 after the last activity: still running
    s.msg(2540, sf.LinkTestStart(payload_size=8, test_id=5, mode=0), note="still busy")
    s.add("poll 5100")                       # > 500 + 2000 idle: the session ended
    s.msg(5110, sf.LinkTestStart(payload_size=8, test_id=7, mode=0))
    return s


def linktest_downlink_responder():
    s = Script("network", """
Link-test responder, DOWNLINK: the responder sends the data from poll, paced at rate_hz, up to
frame_count; a frame the link refuses is retried on the next poll, never skipped. Stop ends the
session without a report (the initiator counted). Unpaced (rate 0) it sends at most 32 frames
per poll.""")
    s.add("node sys=2 comp=1")
    s.add("linktest_responder")
    s.msg(100, sf.LinkTestStart(frame_count=5, seed=3, payload_size=4, rate_hz=100, test_id=1, mode=1), sys_id=1)
    for t in (100, 105, 110, 125, 129):
        s.add(f"poll {t}")
    s.add("writefail 1").add("poll 130").add("poll 131").add("poll 200").add("poll 300")
    s.msg(310, sf.LinkTestStop(test_id=1), sys_id=1, seq=1)
    s.msg(320, sf.LinkTestStart(frame_count=40, seed=3, payload_size=1, test_id=2, mode=1), sys_id=1, seq=2)
    s.add("poll 320").add("poll 321").add("poll 322")
    return s


def linktest_echo_responder():
    s = Script("network", """
Link-test responder, ECHO: each data frame of the session is sent back unchanged; Stop ends it.""")
    s.add("node sys=2 comp=1")
    s.add("linktest_responder")
    s.msg(10, sf.LinkTestStart(seed=9, payload_size=6, test_id=3, mode=2), sys_id=1)
    for seq in range(3):
        s.data(20 + seq, 9, 3, seq, 6, sys_id=1, seq=seq + 1)
    s.data(30, 9, 3, 3, 6, corrupt=True, sys_id=1, seq=4)
    s.msg(40, sf.LinkTestStop(test_id=3), sys_id=1, seq=5)
    s.data(50, 9, 3, 4, 6, sys_id=1, seq=6, note="after Stop: ignored")
    return s


def linktest_initiator_uplink():
    s = Script("network", """
Link-test initiator, UPLINK: start sends LinkTestStart; after an OK ack the node's poll sends
the data; stop sends LinkTestStop and the result arrives with the responder's report.""")
    s.requires("initiator")
    s.add("node sys=1 comp=1")
    s.add("runner target_sys=2 target_comp=1")
    s.add("linktest_start mode=0 test_id=4 seed=11 payload_size=3 frame_count=3 rate_hz=0")
    s.add("poll 5")                                          # no ack yet: nothing sent
    s.msg(10, sf.LinkTestAck(max_tail=1024, test_id=4, status=0))
    s.add("poll 11").add("poll 12").add("linktest_stop")
    s.msg(20, sf.LinkTestReport(bytes_received=60, frames_received=3, first_to_last_us=2000, test_id=4),
          sys_id=5, note="from another node: ignored")
    s.msg(30, sf.LinkTestReport(bytes_received=60, frames_received=3, first_to_last_us=2000, test_id=4), seq=1)
    return s


def linktest_initiator_failed():
    s = Script("network", """
Link-test initiator: a non-OK ack fails the session.""")
    s.requires("initiator")
    s.add("node sys=1 comp=1")
    s.add("runner")
    s.add("linktest_start mode=1 test_id=2 payload_size=2000")
    s.msg(10, sf.LinkTestAck(max_tail=1024, test_id=1, status=0), note="other test id: ignored")
    s.msg(11, sf.LinkTestAck(max_tail=1024, test_id=2, status=2), seq=1)
    return s


def linktest_initiator_downlink():
    s = Script("network", """
Link-test initiator, DOWNLINK and ECHO: the initiator counts the data (receive times from its
microsecond clock) and stop finishes at once with its own report.""")
    s.requires("initiator")
    s.add("node sys=1 comp=1")
    s.add("runner target_sys=2 target_comp=1")
    s.add("linktest_start mode=1 test_id=8 seed=21 payload_size=5 frame_count=6")
    s.msg(10, sf.LinkTestAck(max_tail=1024, test_id=8, status=0))
    for i, seq in enumerate((0, 2, 1, 2, 5)):
        s.add(f"clock_us {1000 + 250 * i}")
        s.data(20 + i, 21, 8, seq, 5, seq=1 + i, corrupt=(i == 4))
    s.add("clock_us 9000").add("linktest_stop")
    s.add("runner target_sys=2 target_comp=1")
    s.add("linktest_start mode=2 test_id=9 seed=21 payload_size=5 frame_count=2")
    s.msg(30, sf.LinkTestAck(max_tail=1024, test_id=9, status=0), seq=7)
    s.add("poll 31")
    for seq in range(2):
        s.add(f"clock_us {20000 + seq}")
        s.data(32 + seq, 21, 9, seq, 5, seq=8 + seq)
    s.add("linktest_stop")
    return s


def prbs_vectors():
    s = Script("standard", """
PRBS known answers (tests/test_link_test.py pins the same values).""")
    for args in ((0, 0, 0, 16), (1, 2, 3, 8), (0xFFFFFFFF, 255, 0xFFFFFFFF, 12), (0x9E3779B9, 0, 0, 4),
                 (12345, 7, 1000, 33)):
        s.add("prbs " + " ".join(str(a) for a in args))
    return s


SCENARIOS = {f.__name__: f for f in (cadence, timeout_boundary, restarts, wraps, state_and_schema,
                                     link_stats, full_table, write_failure, no_ids, ipc,
                                     shared_sequence, corrupted, chunked, ping_responder, ping_ipc,
                                     latency_probe, latency_wrap, linktest_uplink_responder,
                                     linktest_start_answers, linktest_downlink_responder,
                                     linktest_echo_responder, linktest_initiator_uplink,
                                     linktest_initiator_failed, linktest_initiator_downlink,
                                     prbs_vectors)}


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
