#!/usr/bin/env python3
"""Cross-language SystemNode differential (heartbeat, peers, events, shared sequence).

Every language's node driver (``tests/node/drivers``) replays every script in
``tests/node/scripts`` and must print exactly the Python driver's transcript. The script and
transcript formats are in ``tests/node/README.md``; the node's behaviour is conformance § 9.5.
A driver whose toolchain is missing is skipped unless ``SF_REQUIRE_LANGS`` lists it.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

import pytest

REPO = Path(__file__).resolve().parents[1]
NODE = REPO / "tests" / "node"
DRIVERS = NODE / "drivers"
BOILER = REPO / "src" / "struct_frame" / "boilerplate"
EXE = ".exe" if sys.platform == "win32" else ""
SCRIPTS = sorted((NODE / "scripts").glob("*.txt"))

sys.path.insert(0, str(NODE))
import scripts as node_scripts  # noqa: E402


def _required() -> set:
    return {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",") if x.strip()}


def _unavailable(lang: str, why: str):
    if lang in _required():
        pytest.fail(f"{lang} node driver required but unavailable: {why}")
    pytest.skip(f"{lang}: {why}")


def _run(cmd: List[str], stdin: str = "", cwd: Optional[Path] = None) -> str:
    r = subprocess.run(cmd, input=stdin, cwd=cwd, capture_output=True, text=True, timeout=600,
                       encoding="utf-8")
    if r.returncode != 0:
        raise RuntimeError(f"{' '.join(map(str, cmd))} failed ({r.returncode}):\n{r.stdout}\n{r.stderr}")
    return r.stdout


def _build_py(tmp: Path):
    return [sys.executable, str(DRIVERS / "node_driver.py")]


def _build_c(tmp: Path):
    cc = os.environ.get("CC", "gcc")
    if not shutil.which(cc):
        _unavailable("c", f"{cc} not found")
    exe = tmp / f"node_c{EXE}"
    _run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", "-I", str(BOILER / "c"),
          str(DRIVERS / "node_driver.c"), "-o", str(exe)])
    return [str(exe)]


def _build_cpp(tmp: Path):
    cxx = os.environ.get("CXX", "g++")
    if not shutil.which(cxx):
        _unavailable("cpp", f"{cxx} not found")
    exe = tmp / f"node_cpp{EXE}"
    _run([cxx, "-std=c++20", "-Wall", "-Wextra", "-I", str(BOILER / "cpp"), str(DRIVERS / "node_driver.cpp"),
          "-o", str(exe)])
    return [str(exe)]


def _build_js(tmp: Path):
    if not shutil.which("node"):
        _unavailable("js", "node not found")
    return ["node", str(DRIVERS / "node_driver.js")]


def _build_rust(tmp: Path):
    if not shutil.which("cargo"):
        _unavailable("rust", "cargo not found")
    target = tmp / "rust_target"
    _run(["cargo", "build", "--quiet", "--release", "--manifest-path", str(DRIVERS / "rust" / "Cargo.toml"),
          "--target-dir", str(target)])
    return [str(target / "release" / f"node_driver{EXE}")]


def _build_csharp(tmp: Path):
    if not shutil.which("dotnet"):
        _unavailable("csharp", "dotnet not found")
    out = tmp / "cs_out"
    _run(["dotnet", "build", "-c", "Release", "-o", str(out), "--nologo", "-v", "q",
          str(DRIVERS / "csharp" / "NodeDriver.csproj")])
    return ["dotnet", str(out / "NodeDriver.dll")]


BUILDERS = {"py": _build_py, "c": _build_c, "cpp": _build_cpp, "js": _build_js,
            "rust": _build_rust, "csharp": _build_csharp}
# Features a script may require (its first line: ``# requires: <feature>``) and the drivers
# that lack them. C has responders but no initiators (latency probe, link-test runner).
LACKS = {"initiator": {"c"}}


def _requires(script: Path) -> str:
    first = script.read_text(encoding="utf-8").split("\n", 1)[0]
    return first.split(":", 1)[1].strip() if first.startswith("# requires:") else ""


def test_scripts_are_current():
    assert not node_scripts.stale(), "run python tests/node/scripts.py --write"


@pytest.fixture(scope="module")
def reference():
    cmd = _build_py(Path("."))
    return {s.name: _run(cmd, s.read_text(encoding="utf-8")) for s in SCRIPTS}


@pytest.fixture(scope="module", params=sorted(BUILDERS))
def driver(request, tmp_path_factory):
    return request.param, BUILDERS[request.param](tmp_path_factory.mktemp(f"node_{request.param}"))


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.stem)
def test_node_transcripts_match_python(driver, reference, script):
    lang, cmd = driver
    feature = _requires(script)
    if feature and lang in LACKS.get(feature, ()):
        pytest.skip(f"{lang} has no {feature}")
    got = _run(cmd, script.read_text(encoding="utf-8"))
    want = reference[script.name]
    if got != want:
        g, w = got.splitlines(), want.splitlines()
        first = next((i for i, (a, b) in enumerate(zip(g, w)) if a != b), min(len(g), len(w)))
        pytest.fail(f"{lang}/{script.stem}: transcript differs at line {first + 1}\n"
                    f"  got : {g[first] if first < len(g) else '<end>'}\n"
                    f"  want: {w[first] if first < len(w) else '<end>'}")
