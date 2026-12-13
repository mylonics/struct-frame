#!/usr/bin/env python3
"""``struct-frame link-test`` end to end: two CLI processes over stdio (through the relay),
TCP, UDP, WebSocket and a serial PTY; the --json output schema; threshold exit codes; and the
command in a built wheel."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests" / "harness"))
from relay import Relay  # noqa: E402

ENV = dict(os.environ, PYTHONPATH=str(REPO / "src"))
CLI = [sys.executable, "-m", "struct_frame", "link-test"]


def _free_port(kind=socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cli(*args, timeout=60):
    return subprocess.run(CLI + list(args), capture_output=True, text=True, timeout=timeout, env=ENV)


class _Server:
    """``link-test serve`` in the background."""

    def __init__(self, url, *extra, wait=None):
        self.proc = subprocess.Popen(CLI + ["serve", url, "--duration", "60", *extra], env=ENV,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if wait:
            wait()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.proc.kill()
        self.proc.wait()


def _wait_tcp(port):
    def wait():
        end = time.monotonic() + 15
        while time.monotonic() < end:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise AssertionError("server did not start")
    return wait


def _json(proc) -> dict:
    assert proc.stdout.strip(), proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_help():
    r = _cli("--help")
    assert r.returncode == 0 and "latency" in r.stdout and "monitor" in r.stdout


def test_stdio_serve_and_latency_through_the_relay():
    with Relay(CLI + ["latency", "stdio:", "--count", "10", "--interval-ms", "10"],
               CLI + ["serve", "stdio:", "--duration", "30"], env=ENV) as relay:
        assert relay.wait_for("a", "latency: 10/10 answered", 30), relay.lines("a") + relay.lines("b")


@pytest.fixture(scope="module")
def tcp_server():
    port = _free_port()
    with _Server(f"tcp-listen://127.0.0.1:{port}", wait=_wait_tcp(port)):
        # _wait_tcp's probe connection was the first client; serve takes the next one.
        time.sleep(0.2)
        yield f"tcp://127.0.0.1:{port}"


@pytest.mark.parametrize("mode", ["uplink", "downlink", "echo"])
def test_tcp_throughput_json(tcp_server, mode):
    r = _cli("throughput", tcp_server, "--mode", mode, "--frames", "300", "--payload", "48", "--json",
             "--test-id", str(10 + len(mode)))
    assert r.returncode == 0, r.stdout + r.stderr
    doc = _json(r)
    assert set(doc) >= {"schema", "command", "url", "profile", "mode", "status", "result", "frames_per_s",
                        "bytes_per_s", "goodput_bytes_per_s", "loss", "checks", "passed"}
    assert doc["schema"] == 1 and doc["command"] == "throughput" and doc["passed"] is True
    assert set(doc["result"]) == {"bytes_received", "frames_received", "frames_corrupted", "frames_lost",
                                  "frames_duplicate", "frames_reordered", "first_to_last_us",
                                  "crc_failures", "sync_recoveries"}
    assert doc["result"]["frames_received"] == 300 and doc["bytes_per_s"] > 0


def test_tcp_latency_json_and_thresholds(tcp_server):
    r = _cli("latency", tcp_server, "--count", "5", "--interval-ms", "5", "--json")
    assert r.returncode == 0, r.stderr
    doc = _json(r)
    assert set(doc["result"]) == {"sent", "received", "lost", "late", "min_us", "max_us", "mean_us",
                                  "p50_us", "p95_us", "p99_us", "jitter_us"}
    assert doc["result"]["received"] == 5 and doc["checks"] == {} and doc["passed"] is True
    r = _cli("latency", tcp_server, "--count", "3", "--interval-ms", "5", "--max-p99-us", "1", "--json")
    assert r.returncode == 1 and _json(r)["checks"] == {"max_p99_us": False}
    r = _cli("latency", tcp_server, "--count", "3", "--interval-ms", "5", "--max-loss", "0")
    assert r.returncode == 0


def test_tcp_integrity(tcp_server):
    r = _cli("integrity", tcp_server, "--frames", "200", "--payload", "100", "--test-id", "30")
    assert r.returncode == 0 and "200 received, 0 lost" in r.stdout, r.stdout + r.stderr


def test_too_large_payload_is_an_error(tcp_server):
    r = _cli("throughput", tcp_server, "--payload", "5000", "--test-id", "31")
    assert r.returncode == 2 and "too_large" in r.stderr, r.stderr


def test_no_server_is_an_error():
    r = _cli("latency", f"tcp://127.0.0.1:{_free_port()}", "--count", "1")
    assert r.returncode == 2


def test_no_answer_is_an_error():
    # A UDP peer that never answers: every Ping is lost.
    port = _free_port(socket.SOCK_DGRAM)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sink:
        sink.bind(("127.0.0.1", port))
        r = _cli("latency", f"udp://127.0.0.1:{port}", "--count", "2", "--interval-ms", "5",
                 "--timeout-ms", "100")
    assert r.returncode == 2 and "0/2 answered" in r.stdout


def test_udp():
    port = _free_port(socket.SOCK_DGRAM)
    with _Server(f"udp-listen://127.0.0.1:{port}"):
        time.sleep(1.0)
        r = _cli("latency", f"udp://127.0.0.1:{port}", "--count", "5", "--interval-ms", "5")
        assert r.returncode == 0 and "5/5 answered" in r.stdout, r.stdout + r.stderr
        r = _cli("throughput", f"udp://127.0.0.1:{port}", "--frames", "200", "--payload", "64",
                 "--rate-hz", "2000")
        assert r.returncode == 0 and "200 received" in r.stdout, r.stdout + r.stderr


def test_websocket():
    pytest.importorskip("websockets.sync.server")
    pytest.importorskip("websocket")
    port = _free_port()
    with _Server(f"ws-listen://127.0.0.1:{port}", wait=_wait_tcp(port)):
        r = _cli("latency", f"ws://127.0.0.1:{port}/", "--count", "5", "--interval-ms", "5")
        assert r.returncode == 0 and "5/5 answered" in r.stdout, r.stdout + r.stderr
        r = _cli("integrity", f"ws://127.0.0.1:{port}/", "--frames", "100", "--test-id", "4")
        assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="Linux PTYs (on macOS a read blocked on a closed PTY master hangs)")
def test_serial_over_a_pty_pair():
    """Two PTYs bridged by a thread stand in for a serial cable."""
    pytest.importorskip("serial")
    import tty
    (m1, s1), (m2, s2) = os.openpty(), os.openpty()
    for fd in (s1, s2):
        tty.setraw(fd)
    stop = threading.Event()

    def bridge(src, dst):
        while not stop.is_set():
            try:
                data = os.read(src, 4096)
            except OSError:
                return
            if data:
                os.write(dst, data)

    for a, b in ((m1, m2), (m2, m1)):
        threading.Thread(target=bridge, args=(a, b), daemon=True).start()
    try:
        with _Server(f"serial://{os.ttyname(s1)}?baud=115200"):
            time.sleep(1.0)
            r = _cli("latency", f"serial://{os.ttyname(s2)}?baud=115200", "--count", "5", "--interval-ms", "10")
            assert r.returncode == 0 and "5/5 answered" in r.stdout, r.stdout + r.stderr
    finally:
        stop.set()
        for fd in (m1, s1, m2, s2):
            os.close(fd)


def test_monitor_prints_peers():
    """monitor reports a peer that sends heartbeats (a serve with heartbeats on)."""
    port = _free_port()
    with _Server(f"tcp-listen://127.0.0.1:{port}", "--heartbeat-ms", "50", "--sys", "7"):
        time.sleep(1.0)
        r = _cli("monitor", f"tcp://127.0.0.1:{port}", "--duration", "0.5", "--json")
        assert r.returncode == 0, r.stderr
        lines = r.stdout.strip().splitlines()
        assert any(line.startswith("peer_up 7/1") for line in lines), lines
        doc = json.loads(lines[-1])
        assert doc["command"] == "monitor" and doc["peers"][0]["sys"] == 7


@pytest.mark.skipif(os.environ.get("SF_SKIP_WHEEL_TEST") == "1", reason="SF_SKIP_WHEEL_TEST=1")
def test_link_test_runs_from_a_built_wheel(tmp_path):
    """The wheel carries the runtime the CLI imports (struct_frame.runtime)."""
    wheel_dir = tmp_path / "wheel"
    build = subprocess.run([sys.executable, "-m", "pip", "wheel", str(REPO), "--no-deps", "-q",
                            "-w", str(wheel_dir)], capture_output=True, text=True, timeout=600)
    if build.returncode != 0:
        pytest.skip(f"could not build a wheel here: {build.stderr[-300:]}")
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True, timeout=300)
    py = venv / ("Scripts" if os.name == "nt" else "bin") / "python"
    wheel = next(wheel_dir.glob("*.whl"))
    subprocess.run([str(py), "-m", "pip", "install", "-q", "--no-deps", str(wheel)], check=True, timeout=300)
    exe = venv / ("Scripts" if os.name == "nt" else "bin") / ("struct-frame.exe" if os.name == "nt" else "struct-frame")
    r = subprocess.run([str(exe), "link-test", "--help"], capture_output=True, text=True, timeout=60,
                       cwd=tmp_path, env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert r.returncode == 0 and "latency" in r.stdout, r.stdout + r.stderr
    r = subprocess.run([str(py), "-c", "from struct_frame.runtime import link_test; print(link_test.prbs(1, 2, 3, 8).hex())"],
                       capture_output=True, text=True, timeout=60, cwd=tmp_path,
                       env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert r.stdout.strip() == "5edd6fc35998a637", r.stderr
