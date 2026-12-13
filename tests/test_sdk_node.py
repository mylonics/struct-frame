#!/usr/bin/env python3
"""Python SDKs that own a SystemNode (plan 6.8): two SDKs wired back to back over an in-memory
transport exchange heartbeats, see each other come up, still dispatch application messages,
and number application frames and heartbeats from one sequence counter."""
from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCHEMA = REPO / "examples" / "basic" / "hello.sf"


@pytest.fixture(scope="module")
def pkg(tmp_path_factory):
    out = tmp_path_factory.mktemp("sdk_node")
    r = subprocess.run([sys.executable, "-m", "struct_frame", str(SCHEMA), "--lang", "py", "--sdk",
                        "--out", str(out), "-q"], capture_output=True, text=True,
                       env={"PYTHONPATH": str(REPO / "src"), "PATH": ""})
    assert r.returncode == 0, r.stdout + r.stderr
    sys.path.insert(0, str(out / "py"))
    saved = {k: v for k, v in sys.modules.items() if k == "structframe" or k.startswith("structframe.")}
    for k in saved:
        del sys.modules[k]
    import structframe
    from structframe import frame_profiles, hello, sf_system, system_node
    from structframe.struct_frame_sdk import (AsyncStructFrameSdk, AsyncStructFrameSdkConfig,
                                              SdkNodeConfig, StructFrameSdk, StructFrameSdkConfig)
    from structframe.struct_frame_sdk.transport import ITransport
    from structframe.struct_frame_sdk.async_transport import BaseAsyncTransport
    ns = type("Pkg", (), dict(fp=frame_profiles, hello=hello, sf=sf_system, sn=system_node,
                              Sdk=StructFrameSdk, SdkConfig=StructFrameSdkConfig, NodeConfig=SdkNodeConfig,
                              AsyncSdk=AsyncStructFrameSdk, AsyncConfig=AsyncStructFrameSdkConfig,
                              ITransport=ITransport, BaseAsyncTransport=BaseAsyncTransport,
                              root=structframe))
    yield ns
    sys.path.remove(str(out / "py"))
    for k in [k for k in sys.modules if k == "structframe" or k.startswith("structframe.")]:
        del sys.modules[k]
    sys.modules.update(saved)


def _loopback_pair(pkg):
    class Loop(pkg.ITransport):
        def __init__(self):
            self.peer = None
            self.data_cb = None
            self.connected = False
            self.sent = []

        def connect(self):
            self.connected = True

        def disconnect(self):
            self.connected = False

        def send(self, data):
            self.sent.append(bytes(data))
            if self.peer and self.peer.data_cb:
                # Deliver in two pieces to exercise reassembly across reads.
                half = len(data) // 2
                self.peer.data_cb(bytes(data[:half]))
                self.peer.data_cb(bytes(data[half:]))
            return len(data)

        def set_data_callback(self, cb):
            self.data_cb = cb

        def set_error_callback(self, cb):
            pass

        def set_close_callback(self, cb):
            pass

        def is_connected(self):
            return self.connected

    a, b = Loop(), Loop()
    a.peer, b.peer = b, a
    return a, b


def _sdk(pkg, transport, sys_id):
    hb = pkg.sn.HeartbeatConfig(enabled=True, interval_ms=20)
    return pkg.Sdk(pkg.SdkConfig(transport=transport, profile=pkg.fp.PROFILE_NETWORK_CONFIG,
                                 get_message_info=pkg.hello.get_message_info,
                                 node=pkg.NodeConfig(sys_id=sys_id, comp_id=1, wire_hash=pkg.hello.WIRE_HASH,
                                                     heartbeat=hb, poll_interval=0.005)))


def _wait(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return False


def test_sync_sdks_exchange_heartbeats_and_messages(pkg):
    ta, tb = _loopback_pair(pkg)
    a, b = _sdk(pkg, ta, 1), _sdk(pkg, tb, 2)
    ups, got = [], []
    b.node.events.on_peer_up = lambda p: ups.append((p.sys_id, p.comp_id))
    msg_cls = next(c for c in vars(pkg.hello).values() if isinstance(c, type) and getattr(c, "MSG_ID", None))
    b.subscribe(msg_cls.MSG_ID, lambda m, mid: got.append(mid))
    with a, b:
        assert _wait(lambda: ups == [(1, 1)] and a.node.peers and a.node.peers[0].up)
        assert a.send(msg_cls()).success
        assert _wait(lambda: got == [msg_cls.MSG_ID])
        assert _wait(lambda: len(ta.sent) >= 4)
    # One sequence counter: every frame a sent carries the next number.
    seqs = [pkg.fp.BufferReader(pkg.fp.PROFILE_NETWORK_CONFIG, f, pkg.hello.get_message_info, deliver_system_frames=True).next().sequence
            for f in ta.sent]
    assert seqs == [i & 0xFF for i in range(len(seqs))]
    d = b.diagnostics
    assert d.cnt_seq_gaps == 0 and d.cnt_crc_failures == 0 and d.cnt_system_frames >= 1
    assert d.cnt_valid_frames == d.rx_frames and d.tx_frames >= 1


def test_explicit_header_fields_bypass_the_node(pkg):
    ta, tb = _loopback_pair(pkg)
    a = _sdk(pkg, ta, 1)
    msg_cls = next(c for c in vars(pkg.hello).values() if isinstance(c, type) and getattr(c, "MSG_ID", None))
    assert a.send(msg_cls(), seq=77, sys_id=9, comp_id=8).success
    f = pkg.fp.BufferReader(pkg.fp.PROFILE_NETWORK_CONFIG, ta.sent[-1], pkg.hello.get_message_info).next()
    assert (f.sequence, f.system_id, f.component_id) == (77, 9, 8)
    assert a.node.diagnostics.tx_frames == 0


def test_sdk_without_a_node_is_unchanged(pkg):
    ta, tb = _loopback_pair(pkg)
    a = pkg.Sdk(pkg.SdkConfig(transport=ta, profile=pkg.fp.PROFILE_NETWORK_CONFIG,
                              get_message_info=pkg.hello.get_message_info))
    assert a.node is None
    msg_cls = next(c for c in vars(pkg.hello).values() if isinstance(c, type) and getattr(c, "MSG_ID", None))
    a.send(msg_cls())
    a.send(msg_cls())
    seqs = [pkg.fp.BufferReader(pkg.fp.PROFILE_NETWORK_CONFIG, f, pkg.hello.get_message_info).next().sequence for f in ta.sent]
    assert seqs == [0, 0]
    assert a.diagnostics.cnt_valid_frames == 0


def test_async_sdks_exchange_heartbeats(pkg):
    class ALoop(pkg.BaseAsyncTransport):
        def __init__(self):
            super().__init__()
            self.peer = None
            self.sent = []

        async def connect(self):
            self.is_connected_flag = True

        async def disconnect(self):
            pass

        async def send(self, data):
            self.sent.append(bytes(data))
            if self.peer:
                self.peer._handle_data(bytes(data))
            return len(data)

    async def run():
        ta, tb = ALoop(), ALoop()
        ta.peer, tb.peer = tb, ta
        hb = pkg.sn.HeartbeatConfig(enabled=True, interval_ms=20)
        mk = lambda t, s: pkg.AsyncSdk(pkg.AsyncConfig(
            transport=t, profile=pkg.fp.PROFILE_NETWORK_CONFIG, get_message_info=pkg.hello.get_message_info,
            node=pkg.NodeConfig(sys_id=s, comp_id=1, heartbeat=hb, poll_interval=0.005)))
        a, b = mk(ta, 1), mk(tb, 2)
        ups = []
        b.node.events.on_peer_up = lambda p: ups.append(p.sys_id)
        await a.connect()
        await b.connect()
        msg_cls = next(c for c in vars(pkg.hello).values() if isinstance(c, type) and getattr(c, "MSG_ID", None))
        for _ in range(200):
            if ups:
                break
            await asyncio.sleep(0.005)
        assert (await a.send(msg_cls())).success
        await a.disconnect()
        await b.disconnect()
        seqs = [pkg.fp.BufferReader(pkg.fp.PROFILE_NETWORK_CONFIG, f, pkg.hello.get_message_info, deliver_system_frames=True).next().sequence
                for f in ta.sent]
        return ups, seqs

    ups, seqs = asyncio.run(run())
    assert ups == [1]
    assert seqs == [i & 0xFF for i in range(len(seqs))] and len(seqs) >= 2


def test_sync_sdk_latency(pkg):
    ta, tb = _loopback_pair(pkg)
    a, b = _sdk(pkg, ta, 1), _sdk(pkg, tb, 2)
    with a, b:
        report = a.latency(count=5, interval_ms=5, padding=8, target=(2, 1))
    assert (report.sent, report.received, report.lost) == (5, 5, 0)
    assert report.min_us >= 0 and report.max_us < 1_000_000


def test_async_sdk_latency(pkg):
    class ALoop(pkg.BaseAsyncTransport):
        def __init__(self):
            super().__init__()
            self.peer = None

        async def connect(self):
            pass

        async def disconnect(self):
            pass

        async def send(self, data):
            if self.peer:
                self.peer._handle_data(bytes(data))
            return len(data)

    async def run():
        ta, tb = ALoop(), ALoop()
        ta.peer, tb.peer = tb, ta
        mk = lambda t, s: pkg.AsyncSdk(pkg.AsyncConfig(
            transport=t, profile=pkg.fp.PROFILE_NETWORK_CONFIG, get_message_info=pkg.hello.get_message_info,
            node=pkg.NodeConfig(sys_id=s, comp_id=1, poll_interval=0.005)))
        a, b = mk(ta, 1), mk(tb, 2)
        await a.connect()
        await b.connect()
        report = await a.latency(count=4, interval_ms=5, target=(2, 1))
        await a.disconnect()
        await b.disconnect()
        return report

    report = asyncio.run(run())
    assert (report.sent, report.received, report.lost) == (4, 4, 0)
