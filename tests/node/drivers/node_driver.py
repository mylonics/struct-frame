"""Python node driver: replays a node script from stdin and prints the transcript.

The script and transcript formats are specified in tests/node/README.md; every language's
driver must print the same transcript for the same script (tests/test_node_cross_lang.py).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src" / "struct_frame" / "boilerplate" / "py"))

import frame_profiles as fp  # noqa: E402
import latency  # noqa: E402
import link_test as lt  # noqa: E402
import system_node as sn  # noqa: E402

# Application messages: id -> (size, magic1, magic2), as in tests/fuzz/corpus.py.
TABLE = {1: (8, 11, 22), 2: (32, 33, 44), 3: (100, 55, 66), 4: (1, 77, 88), 5: (200, 99, 111)}
PROFILES = {"standard": fp.PROFILE_STANDARD_CONFIG, "sensor": fp.PROFILE_SENSOR_CONFIG,
            "ipc": fp.PROFILE_IPC_CONFIG, "bulk": fp.PROFILE_BULK_CONFIG,
            "network": fp.PROFILE_NETWORK_CONFIG}


def get_info(msg_id):
    entry = TABLE.get(msg_id)
    if entry is None:
        return None
    size, m1, m2 = entry
    return fp.MessageInfo(size=size, magic1=m1, magic2=m2, base_size=size, min_size=size)


class AppMessage:
    def __init__(self, msg_id, payload):
        self.MSG_ID = msg_id
        self._payload = payload

    def serialize(self):
        return self._payload


def app_message(msg_id, payload):
    _size, m1, m2 = TABLE[msg_id]
    return type("App", (AppMessage,), {"MAGIC1": m1, "MAGIC2": m2})(msg_id, payload)


def kv(words):
    return {k: int(v, 0) for k, v in (w.split("=", 1) for w in words)}


def main():
    out = []
    profile = "standard"
    node_args = {}
    hb_args = {}
    node = None
    fail = [0]
    clock = [0]
    probe = runner = None

    def write(frame):
        if fail[0] > 0:
            fail[0] -= 1
            out.append(f"blocked {frame.hex()}")
            return False
        out.append(f"tx {frame.hex()}")
        return True

    def build():
        n = sn.SystemNode(PROFILES[profile], get_info, write, sys_id=node_args.get("sys", 0),
                          comp_id=node_args.get("comp", 0), wire_hash=node_args.get("wire_hash", 0),
                          max_peers=hb_args.get("max_peers", 16),
                          heartbeat=sn.HeartbeatConfig(
                              enabled=bool(hb_args.get("enabled", 1)) if hb_args else False,
                              interval_ms=hb_args.get("interval", 1000), node_type=hb_args.get("node_type", 0),
                              stats_every=hb_args.get("stats_every", 0), timeout_factor=hb_args.get("k", 3)))
        e = n.events
        e.on_peer_up = lambda p: out.append(f"event peer_up {p.sys_id} {p.comp_id}")
        e.on_peer_down = lambda p: out.append(f"event peer_down {p.sys_id} {p.comp_id}")
        e.on_restart = lambda p: out.append(f"event restart {p.sys_id} {p.comp_id} {p.counter} {p.uptime_ms}")
        e.on_state_change = lambda p, old: out.append(f"event state_change {p.sys_id} {p.comp_id} {old} {p.state}")
        e.on_schema_mismatch = lambda p, h: out.append(f"event schema_mismatch {p.sys_id} {p.comp_id} 0x{h:08x}")
        e.on_link_stats = lambda p, s: out.append(
            f"event link_stats {p.sys_id} {p.comp_id} {s.rx_bytes} {s.tx_bytes} {s.rx_frames} {s.tx_frames} "
            f"{s.crc_failures} {s.sync_recoveries} {s.seq_gaps} {s.len_errors}")
        return n

    for raw in sys.stdin.read().splitlines():
        words = raw.split("#", 1)[0].split()
        if not words:
            continue
        cmd, args = words[0], words[1:]
        if cmd == "profile":
            profile = args[0]
        elif cmd == "node":
            node_args = kv(args)
        elif cmd == "heartbeat":
            hb_args = kv(args)
        else:
            if node is None:
                node = build()
            if cmd == "state":
                node.state = int(args[0], 0)
            elif cmd == "feed":
                for f in node.feed(bytes.fromhex("".join(args[1:])), int(args[0], 0)):
                    out.append(f"app {f.msg_id} {bytes(f.msg_data[:f.msg_len]).hex()}")
            elif cmd == "poll":
                node.poll(int(args[0], 0))
            elif cmd == "writefail":
                fail[0] = int(args[0], 0)
            elif cmd == "send":
                node.send(app_message(int(args[0], 0), bytes.fromhex(args[1])))
            elif cmd == "clock_us":
                clock[0] = int(args[0], 0)
            elif cmd == "pingresp":
                node.respond_to_ping = bool(int(args[0], 0))
            elif cmd == "probe":
                a = kv(args)
                probe = latency.LatencyProbe(node, lambda: clock[0], target=(a.get("target_sys", 0), a.get("target_comp", 0)),
                                             padding=a.get("padding", 0), timeout_us=a.get("timeout_us", 1_000_000))
                probe.on_pong = lambda seq, rtt: out.append(f"event pong {seq} {rtt}")
            elif cmd == "ping":
                probe.send()
            elif cmd == "expire":
                probe.expire()
            elif cmd == "latency":
                r = probe.report()
                out.append(f"latency {r.sent} {r.received} {r.lost} {r.late} {r.min_us} {r.max_us} {r.mean_us:.3f} "
                           f"{r.p50_us} {r.p95_us} {r.p99_us} {r.jitter_us:.3f}")
            elif cmd == "linktest_responder":
                lt.LinkTestResponder(node)
            elif cmd == "runner":
                a = kv(args)
                runner = lt.LinkTestRunner(node, lambda: clock[0], target=(a.get("target_sys", 0), a.get("target_comp", 0)))
                runner.on_ack = lambda status, max_tail: out.append(f"event linktest_ack {status} {max_tail}")

                def done(res, runner=runner):  # bind this runner, not a later one
                    r = res.report
                    if r is None:
                        out.append(f"event linktest_done {runner.state} {res.status}")
                    else:
                        out.append(f"event linktest_done {runner.state} {res.status} {r.frames_received} "
                                   f"{r.frames_corrupted} {r.frames_lost} {r.frames_duplicate} {r.frames_reordered} "
                                   f"{r.bytes_received} {r.first_to_last_us} {r.crc_failures} {r.sync_recoveries}")
                runner.on_done = done
            elif cmd == "linktest_start":
                a = kv(args)
                runner.start(a.get("mode", 0), test_id=a.get("test_id", 1), seed=a.get("seed", 1),
                             payload_size=a.get("payload_size", 64), frame_count=a.get("frame_count", 0),
                             duration_ms=a.get("duration_ms", 0), rate_hz=a.get("rate_hz", 0))
            elif cmd == "linktest_stop":
                runner.stop()
            elif cmd == "prbs":
                seed, test_id, seq, n = (int(x, 0) for x in args)
                out.append(f"prbs {lt.prbs(seed, test_id, seq, n).hex()}")
            elif cmd == "peers":
                for p in node.peers:
                    out.append(f"peer {p.sys_id} {p.comp_id} {int(p.up)} {p.counter} {p.uptime_ms} "
                               f"{p.interval_ms} {p.state} 0x{p.wire_hash:08x} {p.node_type} {p.flags} "
                               f"{p.lost} {p.last_ms}")
            else:
                raise SystemExit(f"unknown command {cmd!r}")
    if node is None:
        node = build()
    d = node.diagnostics
    out.append(f"diag {d.cnt_crc_failures} {d.cnt_len_errors} {d.cnt_seq_gaps} {d.cnt_system_frames} "
               f"{d.cnt_system_rejected} {d.rx_frames} {d.rx_bytes} {d.tx_frames} {d.tx_bytes} "
               f"{d.peers_dropped}")
    sys.stdout.write("".join(line + "\n" for line in out))


if __name__ == "__main__":
    main()
