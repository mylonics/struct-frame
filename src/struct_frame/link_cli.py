"""``struct-frame link-test``: latency, throughput and integrity tests of a live link.

    struct-frame link-test latency serial://COM3?baud=115200 --count 50
    struct-frame link-test throughput tcp://10.0.0.5:9000 --mode downlink --frames 5000
    struct-frame link-test integrity udp://10.0.0.5:9000 --payload 200 --json
    struct-frame link-test serve tcp-listen://0.0.0.0:9000
    struct-frame link-test monitor serial:///dev/ttyUSB0

The other end runs any struct-frame node (it answers Pings by default and serves link tests
once its LinkTestResponder is enabled), or ``struct-frame link-test serve``. Exit status: 0
when the run passed its thresholds, 1 when a threshold failed, 2 on an error or when the other
end never answered.
"""

import argparse
import json
import math
import os
import queue
import socket
import sys
import threading
import time
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from .runtime import frame_profiles, link_session, link_test, sf_system, system_node

PROFILES = {"standard": "PROFILE_STANDARD_CONFIG", "sensor": "PROFILE_SENSOR_CONFIG",
            "ipc": "PROFILE_IPC_CONFIG", "bulk": "PROFILE_BULK_CONFIG",
            "network": "PROFILE_NETWORK_CONFIG"}
MODES = {"uplink": link_test.Mode.UPLINK, "downlink": link_test.Mode.DOWNLINK,
         "echo": link_test.Mode.ECHO}
EXIT_PASS, EXIT_THRESHOLD, EXIT_ERROR = 0, 1, 2
# Bumped when the --json output changes incompatibly (docs/.../reference/cli-reference.md).
JSON_SCHEMA_VERSION = 1


class LinkError(Exception):
    pass


# --------------------------------------------------------------------------- transports

class Link:
    """A byte link. A reader thread queues received data; ``read(timeout)`` returns what
    arrived (b"" on timeout); ``write`` returns False when the bytes could not be sent."""

    def __init__(self):
        self._rx: "queue.Queue[bytes]" = queue.Queue()
        self.closed = threading.Event()

    def _start_reader(self, recv) -> None:
        def run():
            while not self.closed.is_set():
                try:
                    data = recv()
                except (OSError, ValueError):
                    data = None
                if not data:
                    self.closed.set()
                    return
                self._rx.put(bytes(data))
        threading.Thread(target=run, daemon=True).start()

    def read(self, timeout: float) -> bytes:
        try:
            chunks = [self._rx.get(timeout=timeout)]
        except queue.Empty:
            return b""
        while True:
            try:
                chunks.append(self._rx.get_nowait())
            except queue.Empty:
                return b"".join(chunks)

    def write(self, data: bytes) -> bool:
        raise NotImplementedError

    def close(self) -> None:
        self.closed.set()


class StdioLink(Link):
    def __init__(self):
        super().__init__()
        self._out = sys.stdout.buffer
        fd = sys.stdin.buffer.fileno()
        self._start_reader(lambda: os.read(fd, 4096))

    def write(self, data: bytes) -> bool:
        try:
            self._out.write(data)
            self._out.flush()
            return True
        except OSError:
            return False


class SocketLink(Link):
    """A connected TCP socket (client, or one accepted connection)."""

    def __init__(self, sock: socket.socket):
        super().__init__()
        self.sock = sock
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._start_reader(lambda: sock.recv(4096))

    def write(self, data: bytes) -> bool:
        try:
            self.sock.sendall(data)
            return True
        except OSError:
            return False

    def close(self) -> None:
        super().close()
        try:
            self.sock.close()
        except OSError:
            pass


class UdpLink(Link):
    """UDP: a client sends to (host, port); a listener answers whoever sent last."""

    def __init__(self, host: str, port: int, listen: bool):
        super().__init__()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.peer = None if listen else (host, port)
        # A client binds an ephemeral port up front: the reader thread calls recvfrom before the
        # first sendto, and Windows rejects recvfrom on an unbound socket (WSAEINVAL).
        self.sock.bind((host, port) if listen else ("", 0))

        def recv():
            while True:
                try:
                    data, addr = self.sock.recvfrom(65535)
                except ConnectionResetError:
                    # Windows reports an ICMP port-unreachable for an earlier send (the peer
                    # went away) as a reset on the next receive; UDP has no connection to lose.
                    if self.closed.is_set():
                        raise
                    continue
                self.peer = addr if listen else self.peer
                return data
        self._start_reader(recv)

    def write(self, data: bytes) -> bool:
        if self.peer is None:
            return False                      # a listener with no client yet
        try:
            self.sock.sendto(data, self.peer)
            return True
        except OSError:
            return False

    def close(self) -> None:
        super().close()
        self.sock.close()


class SerialLink(Link):
    def __init__(self, port: str, baud: int):
        super().__init__()
        try:
            import serial  # pyserial
        except ImportError as exc:
            raise LinkError("serial:// needs pyserial (pip install struct-frame[serial])") from exc
        self.port = serial.Serial(port, baud, timeout=0.05)

        def recv():
            while not self.closed.is_set():
                data = self.port.read(self.port.in_waiting or 1)
                if data:
                    return data
            return b""
        self._start_reader(recv)

    def write(self, data: bytes) -> bool:
        try:
            self.port.write(data)
            return True
        except Exception:  # serial.SerialException
            return False

    def close(self) -> None:
        super().close()
        self.port.close()


class WebSocketClientLink(Link):
    def __init__(self, url: str):
        super().__init__()
        try:
            import websocket  # websocket-client
        except ImportError as exc:
            raise LinkError("ws:// needs websocket-client (pip install struct-frame[websocket])") from exc
        self.ws = websocket.create_connection(url)

        def recv():
            data = self.ws.recv()
            return data if isinstance(data, bytes) else data.encode()
        self._start_reader(recv)

    def write(self, data: bytes) -> bool:
        try:
            self.ws.send_binary(data)
            return True
        except Exception:
            return False

    def close(self) -> None:
        super().close()
        self.ws.close()


class WebSocketServerLink(Link):
    """Serves one WebSocket client at a time on ws-listen://host:port."""

    def __init__(self, host: str, port: int):
        super().__init__()
        try:
            from websockets.sync.server import serve
        except ImportError as exc:
            raise LinkError("ws-listen:// needs websockets (pip install struct-frame[websocket])") from exc
        self.conn = None
        self.ready = threading.Event()

        def handler(conn):
            self.conn = conn
            self.ready.set()
            try:
                for message in conn:
                    self._rx.put(message if isinstance(message, bytes) else message.encode())
            finally:
                self.conn = None
        self.server = serve(handler, host, port)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def write(self, data: bytes) -> bool:
        conn = self.conn
        if conn is None:
            return False
        try:
            conn.send(data)
            return True
        except Exception:
            return False

    def close(self) -> None:
        super().close()
        self.server.shutdown()


def _host_port(netloc: str):
    host, _, port = netloc.rpartition(":")
    if not host or not port.isdigit():
        raise LinkError(f"expected host:port, got {netloc!r}")
    return host.strip("[]"), int(port)


def open_link(url: str, accept_timeout: Optional[float] = None) -> Link:
    """Open a link from a URL (see the module docstring for the schemes)."""
    if url in ("stdio:", "stdio://", "-"):
        return StdioLink()
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme == "serial":
        port = (parts.netloc + parts.path) or ""
        baud = int(parse_qs(parts.query).get("baud", ["115200"])[0])
        if not port:
            raise LinkError("serial:// needs a port, e.g. serial://COM3 or serial:///dev/ttyUSB0")
        return SerialLink(port, baud)
    if scheme == "tcp":
        host, port = _host_port(parts.netloc)
        return SocketLink(socket.create_connection((host, port), timeout=10))
    if scheme == "tcp-listen":
        host, port = _host_port(parts.netloc)
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((host, port))
        server.listen(1)
        server.settimeout(accept_timeout)
        try:
            conn, _addr = server.accept()
        except socket.timeout as exc:
            raise LinkError(f"no connection on {url}") from exc
        finally:
            server.close()
        conn.settimeout(None)
        return SocketLink(conn)
    if scheme in ("udp", "udp-listen"):
        host, port = _host_port(parts.netloc)
        return UdpLink(host, port, listen=scheme == "udp-listen")
    if scheme in ("ws", "wss"):
        return WebSocketClientLink(url)
    if scheme == "ws-listen":
        host, port = _host_port(parts.netloc)
        return WebSocketServerLink(host, port)
    raise LinkError(f"unknown link URL {url!r} (serial://, tcp://, tcp-listen://, udp://, "
                    f"udp-listen://, ws://, ws-listen://, stdio:)")


# --------------------------------------------------------------------------- the commands

def build_link_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="struct-frame link-test",
        description="Measure a live struct-frame link: latency (Ping/Pong), throughput and "
                    "integrity (link-test sessions), or serve / monitor one.",
        epilog="Exit status: 0 passed, 1 a threshold failed, 2 error or no answer.")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def common(p):
        p.add_argument("url", help="serial://PORT?baud=N, tcp://HOST:PORT, tcp-listen://HOST:PORT, "
                                   "udp://HOST:PORT, udp-listen://HOST:PORT, ws://HOST:PORT/PATH, "
                                   "ws-listen://HOST:PORT or stdio:")
        p.add_argument("--profile", choices=sorted(PROFILES), default="network",
                       help="frame profile of the link (default network)")
        p.add_argument("--sys", type=int, default=None, help="this node's system id")
        p.add_argument("--comp", type=int, default=1, help="this node's component id (default 1)")
        p.add_argument("--heartbeat-ms", type=int, default=0,
                       help="send heartbeats at this interval (default 0: off)")
        p.add_argument("--json", action="store_true", help="print the result as JSON")
        p.add_argument("--connect-timeout", type=float, default=30.0,
                       help="seconds to wait for a tcp-listen client (default 30)")

    def target(p):
        p.add_argument("--target-sys", type=int, default=0, help="node to test (default 0: any)")
        p.add_argument("--target-comp", type=int, default=0, help="component to test (default 0: any)")
        p.add_argument("--wait-peer", type=float, default=0.0,
                       help="first wait up to this many seconds for the target's heartbeat")

    p = sub.add_parser("latency", help="round-trip times with Ping/Pong")
    common(p)
    target(p)
    p.add_argument("--count", type=int, default=10)
    p.add_argument("--interval-ms", type=int, default=100)
    p.add_argument("--padding", type=int, default=0, help="Ping tail bytes")
    p.add_argument("--timeout-ms", type=int, default=1000, help="a Ping unanswered this long is lost")
    p.add_argument("--max-loss", type=float, default=None, help="fail above this lost fraction (0-1)")
    p.add_argument("--max-p99-us", type=int, default=None, help="fail above this p99 round trip")

    for name, default_mode, text in (("throughput", "uplink", "frames per second and bytes per second"),
                                     ("integrity", "echo", "every frame delivered intact, exactly once")):
        p = sub.add_parser(name, help=text)
        common(p)
        target(p)
        p.add_argument("--mode", choices=sorted(MODES), default=default_mode)
        p.add_argument("--frames", type=int, default=1000)
        p.add_argument("--payload", type=int, default=64, help="data-frame tail bytes")
        p.add_argument("--duration-ms", type=int, default=0)
        p.add_argument("--rate-hz", type=int, default=0, help="frames per second (0: as fast as possible)")
        p.add_argument("--seed", type=int, default=0x5EED)
        p.add_argument("--test-id", type=int, default=1)
        p.add_argument("--max-loss", type=float, default=None, help="fail above this lost fraction (0-1)")
        p.add_argument("--min-throughput", type=float, default=None, help="fail below this many bytes/s")

    p = sub.add_parser("serve", help="answer Pings and serve link tests")
    common(p)
    p.add_argument("--duration", type=float, default=None, help="seconds (default: until the link closes)")

    p = sub.add_parser("monitor", help="print heartbeat peers and their events")
    common(p)
    p.add_argument("--duration", type=float, default=None, help="seconds (default: until the link closes)")
    return parser


def _report_dict(obj) -> dict:
    return {k: getattr(obj, k) for k in obj.__dataclass_fields__} if hasattr(obj, "__dataclass_fields__") \
        else {name: getattr(obj, name) for name in obj._fields}


def _linktest_report(report) -> Optional[dict]:
    if report is None:
        return None
    names = ("bytes_received", "frames_received", "frames_corrupted", "frames_lost",
             "frames_duplicate", "frames_reordered", "first_to_last_us", "crc_failures",
             "sync_recoveries")
    return {n: getattr(report, n) for n in names}


def link_main(argv=None, out=None, err=None) -> int:
    out = out or sys.stdout
    err = err or sys.stderr
    args = build_link_parser().parse_args(argv)
    if args.url in ("stdio:", "stdio://", "-"):
        # stdout carries the frames: reports go to stderr, and JSON has nowhere to go.
        if args.json:
            print("struct-frame link-test: --json cannot share stdout with a stdio: link", file=err)
            return EXIT_ERROR
        out = err
    config = getattr(frame_profiles, PROFILES[args.profile])
    sys_id = args.sys if args.sys is not None else (2 if args.command == "serve" else 1)
    if args.command in ("serve", "monitor") and args.url.lower().startswith("tcp-listen:"):
        # A server takes one client after another until --duration runs out.
        end = None if args.duration is None else time.monotonic() + args.duration
        status = EXIT_PASS
        while end is None or time.monotonic() < end:
            left = None if end is None else max(0.1, end - time.monotonic())
            try:
                link = open_link(args.url, accept_timeout=left)
            except LinkError:
                break
            except OSError as exc:
                print(f"struct-frame link-test: {exc}", file=err)
                return EXIT_ERROR
            if end is not None:
                args.duration = max(0.0, end - time.monotonic())
            status = _serve_link(args, config, sys_id, link, out, err)
        return status
    try:
        link = open_link(args.url, accept_timeout=args.connect_timeout)
    except (LinkError, OSError) as exc:
        print(f"struct-frame link-test: {exc}", file=err)
        return EXIT_ERROR
    return _serve_link(args, config, sys_id, link, out, err)


def _serve_link(args, config, sys_id, link, out, err) -> int:

    hb = system_node.HeartbeatConfig(enabled=args.heartbeat_ms > 0, interval_ms=args.heartbeat_ms or 1000)
    node = system_node.SystemNode(config, None, link.write, sys_id=sys_id, comp_id=args.comp,
                                  heartbeat=hb, buffer_size=4096)
    node.state = sf_system.NodeState.ACTIVE
    lock = threading.RLock()

    def pump(seconds: float) -> None:
        data = link.read(seconds)
        if data:
            with lock:
                node.feed(data, link_session.monotonic_ms())

    session = link_session.LinkSession(node, pump, lock=lock)
    try:
        return _run(args, session, node, link, out, err)
    finally:
        link.close()


def _emit(args, out, payload: dict, text: str) -> None:
    if args.json:
        payload = {"schema": JSON_SCHEMA_VERSION, "command": args.command, "url": args.url,
                   "profile": args.profile, **payload}
        print(json.dumps(payload, sort_keys=True), file=out)
    else:
        print(text, file=out)


def _run(args, session, node, link, out, err) -> int:
    if args.command in ("serve", "monitor"):
        if args.command == "monitor":
            e = node.events
            log = lambda kind, p, extra="": print(f"{kind} {p.sys_id}/{p.comp_id}{extra}", file=out, flush=True)
            e.on_peer_up = lambda p: log("peer_up", p, f" state={p.state} interval={p.interval_ms}ms")
            e.on_peer_down = lambda p: log("peer_down", p)
            e.on_restart = lambda p: log("restart", p)
            e.on_state_change = lambda p, old: log("state_change", p, f" {old}->{p.state}")
            e.on_schema_mismatch = lambda p, h: log("schema_mismatch", p, f" 0x{h:08x}")
            e.on_link_stats = lambda p, s: log("link_stats", p, f" rx={s.rx_frames} crc={s.crc_failures}")
        else:
            link_test.LinkTestResponder(node)
        end = None if args.duration is None else time.monotonic() + args.duration
        while not link.closed.is_set() and (end is None or time.monotonic() < end):
            session._step(0.005)
        if args.command == "monitor":
            peers = [{"sys": p.sys_id, "comp": p.comp_id, "up": p.up, "state": p.state,
                      "lost": p.lost, "wire_hash": p.wire_hash} for p in node.peers]
            _emit(args, out, {"peers": peers, "passed": True},
                  "\n".join(f"peer {p['sys']}/{p['comp']} up={int(p['up'])} lost={p['lost']}" for p in peers)
                  or "no peers")
        return EXIT_PASS

    target = (args.target_sys, args.target_comp)
    if args.wait_peer and not session.peer_up(target, args.wait_peer):
        print("struct-frame link-test: no heartbeat from the target", file=err)
        return EXIT_ERROR

    if args.command == "latency":
        try:
            report = session.latency(args.count, args.interval_ms, args.padding, target, args.timeout_ms)
        except ValueError as exc:
            print(f"struct-frame link-test: {exc}", file=err)
            return EXIT_ERROR
        loss = report.lost / report.sent if report.sent else 1.0
        checks = {}
        if args.max_loss is not None:
            checks["max_loss"] = loss <= args.max_loss
        if args.max_p99_us is not None:
            checks["max_p99_us"] = report.received > 0 and report.p99_us <= args.max_p99_us
        passed = all(checks.values())
        status = EXIT_ERROR if report.received == 0 else (EXIT_PASS if passed else EXIT_THRESHOLD)
        text = (f"latency: {report.received}/{report.sent} answered, {report.lost} lost, {report.late} late; "
                f"min {report.min_us} us, mean {report.mean_us:.1f} us, p50 {report.p50_us} us, "
                f"p95 {report.p95_us} us, p99 {report.p99_us} us, max {report.max_us} us, "
                f"jitter {report.jitter_us:.1f} us")
        _emit(args, out, {"result": _report_dict(report), "loss": loss, "checks": checks,
                          "passed": status == EXIT_PASS}, text)
        return status

    mode = MODES[args.mode]
    result = session.throughput(mode, frames=args.frames, payload_size=args.payload,
                                duration_ms=args.duration_ms, rate_hz=args.rate_hz, target=target,
                                test_id=args.test_id, seed=args.seed)
    if result.report is None:
        names = {int(v): k.lower() for k, v in vars(link_test.Status).items() if k.isupper()}
        why = "no answer" if result.status == link_session.NO_ANSWER else names.get(result.status, result.status)
        print(f"struct-frame link-test: the session did not run ({why})", file=err)
        _emit(args, out, {"status": result.status, "result": None, "checks": {}, "passed": False},
              f"{args.command}: not run ({why})")
        return EXIT_ERROR
    r = result.report
    sent = args.frames or (r.frames_received + r.frames_lost)
    loss = r.frames_lost / sent if sent else 0.0
    checks = {}
    if args.command == "integrity":
        checks["integrity"] = result.passed
    if args.max_loss is not None:
        checks["max_loss"] = loss <= args.max_loss
    if args.min_throughput is not None:
        checks["min_throughput"] = result.bytes_per_s >= args.min_throughput
    passed = all(checks.values())
    text = (f"{args.command} ({args.mode}): {r.frames_received} received, {r.frames_lost} lost, "
            f"{r.frames_duplicate} duplicate, {r.frames_reordered} reordered, {r.frames_corrupted} corrupted; "
            f"{result.frames_per_s:.0f} frames/s, {result.bytes_per_s:.0f} B/s "
            f"(goodput {result.goodput_bytes_per_s:.0f} B/s)")
    _emit(args, out, {"mode": args.mode, "status": result.status, "result": _linktest_report(r),
                      "frames_per_s": result.frames_per_s, "bytes_per_s": result.bytes_per_s,
                      "goodput_bytes_per_s": result.goodput_bytes_per_s, "loss": loss,
                      "checks": checks, "passed": passed}, text)
    return EXIT_PASS if passed else EXIT_THRESHOLD


def main(argv=None) -> int:  # pragma: no cover - python -m struct_frame.link_cli
    return link_main(argv)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
