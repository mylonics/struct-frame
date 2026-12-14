#!/usr/bin/env python3
"""Nodes in real processes, connected through a fault-injecting relay (tests/harness/).

Each language's node harness runs a SystemNode with heartbeats over binary stdin/stdout and
the real clock. Pairs of harnesses (each language against the Python one, and against itself)
are connected through ``tests/harness/relay.py`` and checked for:

* total drop -> ``peer_down``, then recovery -> ``peer_up``;
* a restarted process -> ``restart``;
* a seeded mix of dropped, duplicated, reordered, delayed and corrupted frames -> peers stay up.

A harness whose toolchain is missing is skipped unless ``SF_REQUIRE_LANGS`` lists it.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import List

import pytest

REPO = Path(__file__).resolve().parents[1]
HARNESS = REPO / "tests" / "harness"
BOILER = REPO / "src" / "struct_frame" / "boilerplate"
EXE = ".exe" if sys.platform == "win32" else ""

sys.path.insert(0, str(HARNESS))
from relay import Relay  # noqa: E402

INTERVAL = 100     # ms
K = 5              # down after 500 ms of silence


def _required() -> set:
    return {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",") if x.strip()}


def _unavailable(lang: str, why: str):
    if lang in _required():
        pytest.fail(f"{lang} node harness required but unavailable: {why}")
    pytest.skip(f"{lang}: {why}")


def _build(cmd: List[str]) -> None:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, cmd))} failed:\n{r.stdout}\n{r.stderr}")


def _source(lang: str, name: str) -> Path:
    path = HARNESS / lang / name
    if not path.exists():
        _unavailable(lang, f"{path.relative_to(REPO)} not written yet")
    return path


def _build_py(tmp: Path):
    return [sys.executable, str(HARNESS / "py" / "sf_node_harness.py")]


def _build_c(tmp: Path):
    src = _source("c", "sf_node_harness.c")
    cc = os.environ.get("CC", "gcc")
    if not shutil.which(cc):
        _unavailable("c", f"{cc} not found")
    exe = tmp / f"harness_c{EXE}"
    _build([cc, "-std=c11", "-O1", "-I", str(BOILER / "c"), str(src), "-o", str(exe)])
    return [str(exe)]


def _build_cpp(tmp: Path):
    src = _source("cpp", "sf_node_harness.cpp")
    cxx = os.environ.get("CXX", "g++")
    if not shutil.which(cxx):
        _unavailable("cpp", f"{cxx} not found")
    exe = tmp / f"harness_cpp{EXE}"
    _build([cxx, "-std=c++20", "-O1", "-I", str(BOILER / "cpp"), str(src), "-o", str(exe)])
    return [str(exe)]


def _build_js(tmp: Path):
    src = _source("js", "sf_node_harness.js")
    if not shutil.which("node"):
        _unavailable("js", "node not found")
    return ["node", str(src)]


def _build_rust(tmp: Path):
    manifest = _source("rust", "Cargo.toml")
    if not shutil.which("cargo"):
        _unavailable("rust", "cargo not found")
    target = tmp / "rust_target"
    _build(["cargo", "build", "--quiet", "--release", "--manifest-path", str(manifest), "--target-dir", str(target)])
    return [str(target / "release" / f"sf_node_harness{EXE}")]


def _build_csharp(tmp: Path):
    proj = _source("csharp", "NodeHarness.csproj")
    if not shutil.which("dotnet"):
        _unavailable("csharp", "dotnet not found")
    out = tmp / "cs_out"
    _build(["dotnet", "build", "-c", "Release", "-o", str(out), "--nologo", "-v", "q", str(proj)])
    return ["dotnet", str(out / "NodeHarness.dll")]


BUILDERS = {"py": _build_py, "c": _build_c, "cpp": _build_cpp, "js": _build_js,
            "rust": _build_rust, "csharp": _build_csharp}
PAIRS = sorted({tuple(sorted((lang, "py"))) for lang in BUILDERS} | {(lang, lang) for lang in BUILDERS})


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    cache = {}

    def get(lang):
        if lang not in cache:
            cache[lang] = BUILDERS[lang](tmp_path_factory.mktemp(f"harness_{lang}"))
        return cache[lang]
    return get


def _pair(built, a: str, b: str, seed: int = 1) -> Relay:
    cmd_a = built(a) + ["1", "1", str(INTERVAL), str(K)]
    cmd_b = built(b) + ["2", "1", str(INTERVAL), str(K)]
    relay = Relay(cmd_a, cmd_b, seed=seed)
    ok = relay.wait_for("a", "event peer_up 2 1", 15) and relay.wait_for("b", "event peer_up 1 1", 15)
    if not ok:
        relay.close()
        pytest.fail(f"{a}/{b}: peers did not come up\n a: {relay.lines('a')}\n b: {relay.lines('b')}")
    return relay


@pytest.mark.parametrize("a,b", PAIRS, ids=lambda p: p if isinstance(p, str) else None)
def test_total_drop_then_recovery(built, a, b):
    with _pair(built, a, b) as relay:
        mark = relay.mark("b")
        relay.faults["a"].blackhole = True
        assert relay.wait_for("b", "event peer_down 1 1", 5, after=mark), relay.lines("b")
        assert not any("peer_down" in line for line in relay.lines("a")), "a still hears b"
        mark = relay.mark("b")
        relay.faults["a"].blackhole = False
        assert relay.wait_for("b", "event peer_up 1 1", 5, after=mark), relay.lines("b")


@pytest.mark.parametrize("a,b", PAIRS, ids=lambda p: p if isinstance(p, str) else None)
def test_restart_is_reported(built, a, b):
    with _pair(built, a, b) as relay:
        time.sleep(3 * INTERVAL / 1000)   # let a's counter and uptime grow
        mark = relay.mark("b")
        relay.restart("a")
        assert relay.wait_for("b", "event restart 1 1", 15, after=mark), relay.lines("b")


@pytest.mark.parametrize("a,b", PAIRS, ids=lambda p: p if isinstance(p, str) else None)
def test_peers_stay_up_through_a_faulty_link(built, a, b):
    with _pair(built, a, b, seed=7) as relay:
        for side in "ab":
            f = relay.faults[side]
            f.drop, f.duplicate, f.reorder, f.corrupt, f.delay_ms = 0.1, 0.1, 0.1, 0.05, 30
        time.sleep(2.0)
        for side in "ab":
            down = [line for line in relay.lines(side) if "peer_down" in line]
            assert not down, f"{side}: {down}"
        assert min(relay.forwarded.values()) > 5


# ---- latency and link tests through the relay (plan F1/F2) -------------------------------------

# Initiators exist in the host languages, responders in all of them. Every initiator runs
# against the Python and C responders; every other responder runs against the Python
# initiator and against its own language's initiator. (The full cross product would add
# about 50 more relay sessions for no new code paths.)
INITIATORS = ["py", "cpp", "js", "rust", "csharp"]
RESPONDERS = ["py", "c", "cpp", "js", "rust", "csharp"]
INIT_PAIRS = ([(i, r) for i in INITIATORS for r in ("py", "c")]
              + [(i, r) for r in RESPONDERS if r not in ("py", "c") for i in ("py", r)])


def _session(built, initiator: str, responder: str, args: List[str], seed: int = 1,
             faults: dict = None) -> str:
    """Run an initiator harness (sys 1) against a responder harness (sys 2) through the relay
    and return the initiator's result line."""
    cmd_a = built(initiator) + ["1", "1", str(INTERVAL), str(K)] + args
    cmd_b = built(responder) + ["2", "1", str(INTERVAL), str(K)]
    with Relay(cmd_a, cmd_b, seed=seed) as relay:
        for side in "ab":
            for name, value in (faults or {}).items():
                setattr(relay.faults[side], name, value)
        word = "latency " if args[0] == "latency" else "event linktest_done"
        ok = relay.wait_for("a", word, 40)
        lines = relay.lines("a")
        assert ok, f"{initiator}->{responder}: no result\n a: {lines}\n b: {relay.lines('b')}"
        return next(line for line in lines if line.startswith(word))


@pytest.mark.parametrize("initiator,responder", INIT_PAIRS)
def test_latency_through_the_relay(built, initiator, responder):
    line = _session(built, initiator, responder, ["latency", "20", "2", "1", "16"])
    sent, received, lost, late = (int(x) for x in line.split()[1:5])
    assert (sent, received, lost, late) == (20, 20, 0, 0), line
    p50 = int(line.split()[8])
    assert 0 < p50 < 1_000_000, line


@pytest.mark.parametrize("mode", [0, 1, 2], ids=["uplink", "downlink", "echo"])
@pytest.mark.parametrize("initiator,responder", INIT_PAIRS)
def test_link_test_through_the_relay(built, initiator, responder, mode):
    line = _session(built, initiator, responder, ["linktest", str(mode), "200", "32", "2", "1"])
    words = line.split()
    assert words[2] == "done" and words[3] == "0", line
    received, corrupted, lost, duplicate = (int(x) for x in words[4:8])
    assert (received, corrupted, lost, duplicate) == (200, 0, 0, 0), line


@pytest.mark.parametrize("initiator,responder", [("py", r) for r in RESPONDERS])
def test_link_test_counts_a_faulty_link(built, initiator, responder):
    """Dropped, duplicated and reordered frames: every frame sent is accounted for exactly
    once as received or lost (UPLINK, so only the data direction matters; corruption on the
    link is caught by the CRC and shows as loss)."""
    line = _session(built, initiator, responder, ["linktest", "0", "300", "16", "2", "1"], seed=5,
                    faults={"drop": 0.05, "duplicate": 0.05, "reorder": 0.05})
    words = line.split()
    assert words[2] == "done", line
    received, corrupted, lost, duplicate, reordered = (int(x) for x in words[4:9])
    assert received + lost == 300 and corrupted == 0, line
    assert duplicate > 0 or reordered > 0 or lost > 0, line
