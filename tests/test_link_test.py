#!/usr/bin/env python3
"""Latency statistics, PRBS, the link-test counting algorithm and full sessions, in the Python
reference (conformance § 9.6-9.7). Every runtime is compared with it through the node scripts
(tests/test_node_cross_lang.py) and the relay (tests/test_relay_harness.py)."""
from __future__ import annotations

import importlib.util
import sys

import pytest
from hypothesis import given, settings, strategies as st

from test_known_answer import BOILERPLATE

_RUNTIME = ("frame_base", "frame_headers", "payload_types", "frame_profiles", "sf_system",
            "system_frames", "system_node", "latency", "link_test")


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


# --------------------------------------------------------------------------- PRBS

U32 = 0xFFFFFFFF


def _spec_prbs(seed, test_id, seq, n):
    """The PRBS straight from the plan text (section 9.1), independent of the runtime."""
    def mix(x):
        x = (x + 0x9E3779B9) & U32
        x ^= x >> 16
        x = (x * 0x85EBCA6B) & U32
        x ^= x >> 13
        x = (x * 0xC2B2AE35) & U32
        return x ^ (x >> 16)
    x = mix(mix(seed ^ test_id) ^ seq) or 0x9E3779B9
    out = []
    for _ in range(n):
        x ^= (x << 13) & U32
        x ^= x >> 17
        x ^= (x << 5) & U32
        out.append(x & 0xFF)
    return bytes(out)


PRBS_VECTORS = {
    (0, 0, 0, 16): "dfac41c2df607d66ece90e223cc18145",
    (1, 2, 3, 8): "5edd6fc35998a637",
    (0xFFFFFFFF, 255, 0xFFFFFFFF, 12): "923960fd8d134c82da0d00d5",
    (0x9E3779B9, 0, 0, 4): "fd00c131",
    (12345, 7, 1000, 33): "036572322e3b8051439a5e98c2a677ec2cec11aa95c518a50817b64aecdbcadc85",
}


@pytest.mark.parametrize("args", sorted(PRBS_VECTORS))
def test_prbs_vectors(rt, args):
    assert rt.link_test.prbs(*args).hex() == PRBS_VECTORS[args]
    assert _spec_prbs(*args).hex() == PRBS_VECTORS[args]


def test_prbs_differs_by_seed_test_and_seq(rt):
    p = rt.link_test.prbs
    assert len({p(1, 1, 1, 8), p(2, 1, 1, 8), p(1, 3, 1, 8), p(1, 1, 2, 8)}) == 4
    # seed and test id are XORed first (plan 9.1), so swapping them gives the same pattern.
    assert p(2, 1, 1, 8) == p(1, 2, 1, 8)
    assert p(5, 5, 5, 0) == b""


# --------------------------------------------------------------------------- latency statistics

def test_latency_statistics_hand_computed(rt):
    lat = rt.latency
    rtts = [(0, 300), (1, 250), (2, 400), (4, 1200), (5, 275)]
    r = lat.summarize(rtts, sent=6, lost=1, late=3)
    assert (r.sent, r.received, r.lost, r.late) == (6, 5, 1, 3)
    assert (r.min_us, r.max_us, r.mean_us) == (250, 1200, 485.0)
    # sorted 250 275 300 400 1200: ceil(.5*5)=3 -> 300, ceil(.95*5)=5 -> 1200
    assert (r.p50_us, r.p95_us, r.p99_us) == (300, 1200, 1200)
    # seq order 300 250 400 1200 275: |50| + |150| + |800| + |925| = 1925 over 4
    assert r.jitter_us == 481.25


def test_percentiles_nearest_rank(rt):
    pc = rt.latency.percentile
    values = list(range(1, 101))
    assert (pc(values, 50), pc(values, 95), pc(values, 99), pc(values, 100)) == (50, 95, 99, 100)
    assert pc([7], 50) == 7 and pc([], 50) == 0
    assert pc([1, 2], 50) == 1 and pc([1, 2], 51) == 2


def test_empty_and_single_reports(rt):
    lat = rt.latency
    assert lat.summarize([], 3, 3, 0).received == 0
    one = lat.summarize([(0, 42)], 1, 0, 0)
    assert (one.min_us, one.max_us, one.p99_us, one.jitter_us) == (42, 42, 42, 0.0)


# --------------------------------------------------------------------------- counting

def _counter(rt, frame_count=0, size=4):
    return rt.link_test.LinkTestCounter(seed=3, test_id=1, payload_size=size, frame_count=frame_count)


def _feed(rt, c, seqs, size=4):
    """Feed data frames; a sequence written as the string "~n" is frame n corrupted."""
    for seq in seqs:
        corrupt = isinstance(seq, str)
        seq = int(seq[1:]) if corrupt else seq
        tail = bytearray(rt.link_test.prbs(3, 1, seq, size))
        if corrupt:
            tail[-1] ^= 1
        c.add(seq, bytes(tail), 20, seq)


def test_counting_received_lost_duplicate_reordered_corrupted(rt):
    c = _counter(rt, frame_count=10)
    _feed(rt, c, [0, 1, 3, 3, 2, "~4", 6])
    r = c.report()
    # 0 1 3 2 6 received; 3 again duplicate; 2 late -> reordered; 4 corrupted (not marked);
    # missing 4 and 5, plus 7..9 never sent within frame_count.
    assert (r.frames_received, r.frames_duplicate, r.frames_reordered, r.frames_corrupted) == (5, 1, 1, 1)
    assert r.frames_lost == 2 + 3
    assert r.bytes_received == 5 * 20 and r.first_to_last_us == 6 - 0


def test_window_edge(rt):
    W = rt.link_test.WINDOW
    c = _counter(rt)
    _feed(rt, c, [0, W + 10])                    # 1..W+9 missing
    assert c.missing == W + 9
    _feed(rt, c, [10])                           # highest - W == 10: older than the window
    assert (c.duplicate, c.reordered) == (1, 0)
    _feed(rt, c, [11, 11])                       # inside it: reordered, then duplicate
    assert (c.duplicate, c.reordered, c.missing) == (2, 1, W + 8)


def test_corrupted_frame_does_not_mark_its_sequence(rt):
    c = _counter(rt)
    _feed(rt, c, ["~0", 0])
    _feed(rt, c, ["~1"])
    _feed(rt, c, [1])
    assert (c.received, c.corrupted, c.reordered, c.duplicate) == (2, 2, 0, 0)


@settings(max_examples=150, deadline=None)
@given(order=st.permutations(list(range(60))), dups=st.lists(st.integers(0, 59), max_size=20),
       drops=st.sets(st.integers(0, 59), max_size=20))
def test_every_frame_is_counted_once(rt, order, dups, drops):
    """Any delivery order with drops and duplicates (all within the window): received + lost
    equals the frames sent, and the duplicates are exactly the extra copies."""
    c = _counter(rt, frame_count=60)
    stream = [s for s in order if s not in drops]
    delivered = set(stream)
    extra = [d for d in dups if d in delivered]
    _feed(rt, c, stream + extra)
    r = c.report()
    assert r.frames_received == len(delivered)
    assert r.frames_received + r.frames_lost == 60
    assert r.frames_duplicate == len(extra)


# --------------------------------------------------------------------------- whole sessions

class Pair:
    """Two nodes wired back to back through in-memory queues with an optional fault hook."""

    def __init__(self, rt, profile="PROFILE_NETWORK_CONFIG", fault=None):
        sn = rt.system_node
        cfg = getattr(rt.frame_profiles, profile)
        self.qa, self.qb = [], []
        self.fault = fault or (lambda frames: frames)
        self.a = sn.SystemNode(cfg, None, lambda f: self.qa.append(f) or True, sys_id=1, comp_id=1)
        self.b = sn.SystemNode(cfg, None, lambda f: self.qb.append(f) or True, sys_id=2, comp_id=1)
        self.ms = 0
        self.clock = lambda: self.ms * 1000

    def run(self, ms=1):
        for _ in range(ms):
            self.ms += 1
            self.a.poll(self.ms)
            self.b.poll(self.ms)
            for f in self.fault(self.qa):
                self.b.feed(f, self.ms)
            for f in self.qb:
                self.a.feed(f, self.ms)
            self.qa.clear()
            self.qb.clear()


@pytest.mark.parametrize("mode", [0, 1, 2])
@pytest.mark.parametrize("profile", ["PROFILE_NETWORK_CONFIG", "PROFILE_STANDARD_CONFIG",
                                     "PROFILE_SENSOR_CONFIG", "PROFILE_IPC_CONFIG"])
def test_session_on_every_profile(rt, mode, profile):
    lt = rt.link_test
    p = Pair(rt, profile)
    lt.LinkTestResponder(p.b)
    runner = lt.LinkTestRunner(p.a, p.clock)
    # A tail needs a length field: on Sensor/IPC the payload must be 0.
    size = 0 if "SENSOR" in profile or "IPC" in profile else 24
    runner.start(mode, test_id=3, seed=99, payload_size=size, frame_count=100, rate_hz=1000)
    p.run(300)
    runner.stop()
    p.run(5)
    assert runner.state == "done", runner.state
    r = runner.result.report
    assert (r.frames_received, r.frames_lost, r.frames_duplicate, r.frames_corrupted) == (100, 0, 0, 0)
    assert runner.result.passed and runner.result.bytes_per_s > 0
    assert p.b.capabilities & rt.sf_system.Capability.LINK_TEST


def test_uplink_through_dropping_and_duplicating_link(rt):
    lt = rt.link_test
    seen = [0]

    def fault(frames):
        out = []
        for f in frames:
            seen[0] += 1
            if seen[0] % 7 == 0:
                continue                    # drop
            out.append(f)
            if seen[0] % 11 == 0:
                out.append(f)               # duplicate
        return out

    p = Pair(rt, fault=fault)
    lt.LinkTestResponder(p.b)
    runner = lt.LinkTestRunner(p.a, p.clock)
    runner.start(0, test_id=1, payload_size=8, frame_count=200)
    while runner.state == "starting":
        runner.start(0, test_id=1, payload_size=8, frame_count=200)   # the Start may be dropped
        p.run(1)
    p.run(50)
    for _ in range(20):
        if runner.state == "done":
            break
        runner.stop()                       # the Stop (or the Report) may be dropped
        p.run(1)
    r = runner.result.report
    assert r.frames_received + r.frames_lost == 200
    assert r.frames_duplicate > 0 and r.frames_lost > 0 and not runner.result.passed


def test_downlink_honours_the_rate(rt):
    lt = rt.link_test
    p = Pair(rt)
    lt.LinkTestResponder(p.b)
    runner = lt.LinkTestRunner(p.a, p.clock)
    runner.start(1, payload_size=4, frame_count=1000, rate_hz=200)
    p.run(101)                              # ack at 1-2 ms, then 200 Hz for ~100 ms
    got = runner._counter.received
    assert 18 <= got <= 22, got


def test_long_ping_padding_is_not_echoed_when_it_does_not_fit(rt):
    sn, sf = rt.system_node, rt.sf_system
    sent = []
    node = sn.SystemNode(rt.frame_profiles.PROFILE_STANDARD_CONFIG, None, lambda f: sent.append(f) or True)
    node._answer_ping(sf.Ping(t_send_us=1, seq=2), bytes(500))      # e.g. from a Bulk peer
    f = rt.frame_profiles.BufferReader(node.config, sent[0], deliver_system_frames=True).next()
    pong, tail = rt.system_frames.decode(f)
    assert tail == b"" and pong.max_tail == 240 and pong.seq == 2


def test_probe_rejects_padding_over_the_limit(rt):
    node = rt.system_node.SystemNode(rt.frame_profiles.PROFILE_STANDARD_CONFIG, None, lambda f: True)
    with pytest.raises(ValueError):
        rt.latency.LatencyProbe(node, lambda: 0, padding=241)
    rt.latency.LatencyProbe(node, lambda: 0, padding=240)
