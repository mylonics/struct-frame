#!/usr/bin/env python3
"""SystemNode (Python reference): heartbeat cadence, peer tracking, events and wrap-safe
arithmetic on a simulated clock (conformance § 9.5). The other runtimes are compared with
this one in tests/test_node_cross_lang.py."""
from __future__ import annotations

import importlib.util
import sys

import pytest
from hypothesis import given, settings, strategies as st

from test_known_answer import BOILERPLATE

_RUNTIME = ("frame_base", "frame_headers", "payload_types", "frame_profiles", "sf_system",
            "system_frames", "system_node")


@pytest.fixture(scope="module")
def rt():
    saved = {name: sys.modules.get(name) for name in _RUNTIME}
    added = str(BOILERPLATE / "py")
    sys.path.insert(0, added)
    try:
        for name in _RUNTIME:
            sys.modules.pop(name, None)
        for name in _RUNTIME:
            if name in sys.modules:
                continue
            spec = importlib.util.spec_from_file_location(name, BOILERPLATE / "py" / f"{name}.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
        mods = {name: sys.modules[name] for name in _RUNTIME}
    finally:
        sys.path.remove(added)
    yield type("Runtime", (), mods)
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


class Link:
    """A node with a recording write callback and an event log."""

    def __init__(self, rt, profile="PROFILE_NETWORK_CONFIG", **kwargs):
        self.rt = rt
        self.config = getattr(rt.frame_profiles, profile)
        self.sent = []
        self.block = 0
        self.events = []
        hb = kwargs.pop("heartbeat", None)
        self.node = rt.system_node.SystemNode(self.config, None, self._write, heartbeat=hb, **kwargs)
        e = self.node.events
        e.on_peer_up = lambda p: self.events.append(("up", p.sys_id))
        e.on_peer_down = lambda p: self.events.append(("down", p.sys_id))
        e.on_restart = lambda p: self.events.append(("restart", p.sys_id))
        e.on_state_change = lambda p, old: self.events.append(("state", p.sys_id, old, p.state))
        e.on_schema_mismatch = lambda p, h: self.events.append(("mismatch", p.sys_id, h))
        e.on_link_stats = lambda p, s: self.events.append(("stats", p.sys_id, s.rx_frames))

    def _write(self, frame):
        if self.block:
            self.block -= 1
            return False
        self.sent.append(frame)
        return True

    def heartbeats(self):
        """The heartbeats this node sent, decoded."""
        fp, sysf = self.rt.frame_profiles, self.rt.system_frames
        out = []
        for frame in self.sent:
            f = fp.BufferReader(self.config, frame, deliver_system_frames=True).next()
            if f.valid and f.is_system and f.msg_id == self.rt.sf_system.Heartbeat.MSG_ID:
                out.append((f.sequence, sysf.decode(f)[0]))
        return out

    def hb(self, now, sys_id=2, comp_id=1, seq=0, **fields):
        fields.setdefault("interval_ms", 100)
        frame = self.rt.system_frames.encode(self.config, self.rt.sf_system.Heartbeat(**fields),
                                             seq=seq, sys_id=sys_id, comp_id=comp_id)
        return self.node.feed(frame, now)


def _hbcfg(rt, **kw):
    kw.setdefault("enabled", True)
    kw.setdefault("interval_ms", 100)
    return rt.system_node.HeartbeatConfig(**kw)


def test_u32_diff(rt):
    d = rt.system_node.u32_diff
    assert d(5, 3) == 2 and d(3, 5) == -2
    assert d(0, 0xFFFFFFFF) == 1 and d(0xFFFFFFFF, 0) == -1
    assert d(0x80000000, 0) == -0x80000000


def test_heartbeat_cadence_without_drift_or_burst(rt):
    link = Link(rt, heartbeat=_hbcfg(rt), sys_id=1, comp_id=1)
    sent_at = []
    for t in (1000, 1099, 1100, 1230, 1299, 1300, 1650, 1749, 1750):
        before = len(link.sent)
        link.node.poll(t)
        if len(link.sent) > before:
            sent_at.append(t)
    assert sent_at == [1000, 1100, 1230, 1300, 1650, 1750]
    hbs = link.heartbeats()
    assert [h.counter for _, h in hbs] == list(range(6))
    assert [h.uptime_ms for _, h in hbs] == [0, 100, 230, 300, 650, 750]
    assert [seq for seq, _ in hbs] == list(range(6))
    first = hbs[0][1]
    assert (first.interval_ms, first.protocol_version, first.state) == (100, 1, 0)


def test_heartbeat_disabled_by_default_but_peers_tracked(rt):
    link = Link(rt)
    link.node.poll(0)
    assert link.sent == []
    link.hb(10, counter=0, uptime_ms=0)
    assert link.events == [("up", 2)] and len(link.node.peers) == 1


def test_timeout_boundary_is_strict(rt):
    link = Link(rt)
    link.hb(1000, counter=0, uptime_ms=0)
    link.node.poll(1300)
    assert link.node.peers[0].up
    link.node.poll(1301)
    assert not link.node.peers[0].up and link.events[-1] == ("down", 2)
    link.hb(2000, seq=1, counter=1, uptime_ms=1000)
    assert link.events[-1] == ("up", 2)


def test_interval_zero_never_times_out(rt):
    link = Link(rt)
    link.hb(0, counter=0, uptime_ms=0, interval_ms=0)
    link.node.poll(1_000_000)
    assert link.node.peers[0].up


def test_restart_by_counter_and_by_uptime_and_lost(rt):
    link = Link(rt)
    link.hb(0, seq=0, counter=5, uptime_ms=500)
    link.hb(100, seq=1, counter=8, uptime_ms=800)
    assert link.node.peers[0].lost == 2
    link.hb(200, seq=2, counter=0, uptime_ms=0)
    link.hb(300, seq=3, counter=1, uptime_ms=100)
    link.hb(400, seq=4, counter=2, uptime_ms=50)
    assert [e for e in link.events if e[0] == "restart"] == [("restart", 2)] * 2
    assert link.node.peers[0].lost == 2


def test_counter_and_clock_wrap(rt):
    link = Link(rt)
    top = 1 << 32
    link.hb(top - 100, seq=0, counter=top - 1, uptime_ms=top - 50)
    link.hb(0, seq=1, counter=0, uptime_ms=50)
    link.node.poll(200)
    assert link.events == [("up", 2)] and link.node.peers[0].lost == 0 and link.node.peers[0].up


def test_state_change_and_schema_mismatch_once_per_hash(rt):
    link = Link(rt, wire_hash=0xAAAA)
    link.hb(0, seq=0, counter=0, uptime_ms=0, wire_hash=0xBBBB)
    link.hb(100, seq=1, counter=1, uptime_ms=100, wire_hash=0xBBBB, state=1)
    link.hb(200, seq=2, counter=2, uptime_ms=200, wire_hash=0, state=1)
    link.hb(300, seq=3, counter=3, uptime_ms=300, wire_hash=0xCCCC, state=1)
    assert link.events == [("up", 2), ("mismatch", 2, 0xBBBB), ("state", 2, 0, 1),
                           ("mismatch", 2, 0xCCCC)]


def test_no_mismatch_when_the_node_hash_is_unknown(rt):
    link = Link(rt)
    link.hb(0, counter=0, uptime_ms=0, wire_hash=0x1234)
    assert link.events == [("up", 2)]


def test_link_stats_every_n_and_received(rt):
    link = Link(rt, heartbeat=_hbcfg(rt, stats_every=2))
    for t in (0, 100, 200):
        link.node.poll(t)
    names = []
    for frame in link.sent:
        f = rt.frame_profiles.BufferReader(link.config, frame, deliver_system_frames=True).next()
        names.append(rt.system_frames.message_class(f.msg_id).__name__)
    assert names == ["Heartbeat", "LinkStats", "Heartbeat", "Heartbeat", "LinkStats"]
    assert link.heartbeats()[0][1].flags == rt.sf_system.Capability.LINK_STATS
    link.hb(300, counter=0, uptime_ms=0)
    stats = rt.system_frames.encode(link.config, rt.sf_system.LinkStats(rx_frames=42), sys_id=2, comp_id=1)
    link.node.feed(stats, 310)
    assert link.events[-1] == ("stats", 2, 42) and link.node.peers[0].last_link_stats.rx_frames == 42


def test_full_peer_table(rt):
    link = Link(rt, max_peers=2)
    for sys_id in (2, 3, 4):
        link.hb(0, sys_id=sys_id, counter=0, uptime_ms=0)
    assert [p.sys_id for p in link.node.peers] == [2, 3]
    assert link.node.diagnostics.peers_dropped == 1


def test_write_failure_skips_the_heartbeat_and_keeps_the_sequence(rt):
    link = Link(rt, heartbeat=_hbcfg(rt))
    link.node.poll(0)
    link.block = 1
    link.node.poll(100)
    link.node.poll(200)
    hbs = link.heartbeats()
    assert [(seq, h.counter) for seq, h in hbs] == [(0, 0), (1, 2)]
    assert link.node.diagnostics.tx_frames == 2


def test_profile_without_ids_keys_peers_by_zero(rt):
    link = Link(rt, profile="PROFILE_STANDARD_CONFIG", sys_id=5, comp_id=6)
    link.hb(0, sys_id=9, comp_id=9, counter=0, uptime_ms=0)
    assert [(p.sys_id, p.comp_id) for p in link.node.peers] == [(0, 0)]


def test_application_frames_pass_through_and_share_the_sequence(rt):
    link = Link(rt, heartbeat=_hbcfg(rt))

    class Msg:
        MSG_ID = 4
        MAGIC1 = MAGIC2 = 0

        def serialize(self):
            return b"\x01"

    link.node.poll(0)
    assert link.node.send(Msg())
    link.node.poll(100)
    seqs = [rt.frame_profiles.BufferReader(link.config, f, deliver_system_frames=True).next().sequence
            for f in link.sent]
    assert seqs == [0, 1, 2]
    app = rt.frame_profiles.encode_message(link.config, Msg(), seq=0)
    frames = link.node.feed(app + rt.system_frames.encode(link.config, rt.sf_system.Ping()), 0)
    assert [f.msg_id for f in frames] == [4]


def test_addressed_to_me(rt):
    node = Link(rt, sys_id=3, comp_id=4).node
    assert node.addressed_to_me(0, 0) and node.addressed_to_me(3, 0) and node.addressed_to_me(3, 4)
    assert not node.addressed_to_me(2, 0) and not node.addressed_to_me(3, 5)


@settings(max_examples=60, deadline=None)
@given(interval=st.integers(10, 2000), k=st.integers(1, 5),
       start=st.integers(0, (1 << 32) - 1),
       gaps=st.lists(st.integers(1, 1 << 30), min_size=1, max_size=40))
def test_no_peer_down_while_heartbeats_arrive_in_time(rt, interval, k, start, gaps):
    """Heartbeats at most k x interval apart (any jitter) never time out, wraps included,
    whenever the node polls in between."""
    link = Link(rt)
    now = start
    for i, gap in enumerate(gaps):
        link.hb(now, seq=i & 0xFF, counter=i, uptime_ms=(i * interval) & 0xFFFFFFFF,
                interval_ms=interval)
        step = 1 + gap % (k * interval)
        link.node.heartbeat.timeout_factor = k
        link.node.poll((now + step // 2) & 0xFFFFFFFF)
        now = (now + step) & 0xFFFFFFFF
        link.node.poll(now)
    assert ("down", 2) not in link.events


@settings(max_examples=100, deadline=None)
@given(prev=st.tuples(st.integers(0, (1 << 32) - 1), st.integers(0, (1 << 32) - 1)),
       delta=st.tuples(st.integers(-(1 << 31), (1 << 31) - 1), st.integers(-(1 << 31), (1 << 31) - 1)))
def test_restart_iff_counter_or_uptime_went_backwards(rt, prev, delta):
    link = Link(rt)
    counter, uptime = prev
    link.hb(0, seq=0, counter=counter, uptime_ms=uptime)
    nc, nu = (counter + delta[0]) & 0xFFFFFFFF, (uptime + delta[1]) & 0xFFFFFFFF
    link.hb(1, seq=1, counter=nc, uptime_ms=nu)
    assert (("restart", 2) in link.events) == (delta[0] < 0 or delta[1] < 0)
