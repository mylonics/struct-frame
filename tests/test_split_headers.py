#!/usr/bin/env python3
"""C and C++ output: one header per type, included by the package header.

``<package>.structframe.h(pp)`` includes ``<package>/<Type>.h(pp)`` for every enum, struct and
message of the package and keeps the package-wide declarations (package ID, constants,
``WIRE_HASH``, ``get_message_info``). Each per-type header includes only the headers of the
types it uses, so a source file that includes just the messages it needs is not rebuilt when
other messages change. Covered here:

* the file layout and the includes of each header;
* every per-type header compiles on its own (C99 and C++20, ``-Werror -pedantic``);
* editing one message rewrites only its own header (and the package-wide files);
* types whose names differ only in case are rejected for C and C++.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_utils import run_generator

GEO = """\
package geo @2;

enum Unit {
  METERS = 0;
  FEET = 1;
}

struct Point {
  double x;
  double y;
  Unit unit;
}
"""

NAV = """\
package nav @3;

import "geo.sf";

const uint8 NAME_LEN = 8;

enum Mode {
  IDLE = 0;
  FOLLOW = 1;
}

struct Waypoint {
  geo.Point at;
  float speed = inf;
}

message Route @1 {
  enum Kind {
    LOOP = 0;
    ONCE = 1;
  }
  Kind kind;
  Mode mode;
  vector<Waypoint, 4> points;
  fixed_string<NAME_LEN> name;
}

message Ping @2 {
  uint32 seq;
}

message Choice @3 [variable] {
  oneof body [discriminator = field_order] {
    Ping ping;
    uint16 code;
  }
}

message Envelope @4 [envelope] {
  uint8 priority;
  oneof payload {
    Route route;
    Ping ping;
  }
}
"""

EXT = {"c": "h", "cpp": "hpp"}


def _generate(tmp_path: Path, nav: str = NAV, *flags: str) -> Path:
    (tmp_path / "geo.sf").write_text(GEO, encoding="utf-8")
    (tmp_path / "nav.sf").write_text(nav, encoding="utf-8")
    out = tmp_path / "out"
    r = run_generator(tmp_path / "nav.sf", "--lang", "c,cpp", "--out", str(out), "--equality", *flags)
    assert r.returncode == 0, r.stdout + r.stderr
    return out


def _includes(path: Path) -> list[str]:
    return re.findall(r'^#include "([^"]+)"', path.read_text(encoding="utf-8"), re.M)


@pytest.mark.parametrize("lang", ["c", "cpp"])
def test_one_header_per_type(tmp_path, lang):
    ext = EXT[lang]
    root = _generate(tmp_path) / lang
    assert sorted(p.name for p in (root / "nav").iterdir()) == sorted(
        f"{name}.{ext}" for name in ("Mode", "Waypoint", "Route", "Ping", "Choice", "Envelope"))
    assert sorted(p.name for p in (root / "geo").iterdir()) == [f"Point.{ext}", f"Unit.{ext}"]

    # The package header includes its imports and every type of its own package.
    package = _includes(root / f"nav.structframe.{ext}")
    assert f"geo.structframe.{ext}" in package
    assert {f"nav/{n}.{ext}" for n in ("Mode", "Waypoint", "Route", "Ping", "Choice",
                                       "Envelope")} <= set(package)

    # Per-type headers include exactly the types they use (relative paths, no -I needed).
    def own(name):
        return [inc for inc in _includes(root / "nav" / f"{name}.{ext}")
                if not inc.startswith("../frame_")]
    assert own("Ping") == []
    assert own("Waypoint") == [f"../geo/Point.{ext}"]
    assert own("Route") == [f"Mode.{ext}", f"Waypoint.{ext}"]   # Kind is declared inside Route
    assert own("Choice") == [f"Ping.{ext}"]
    assert own("Envelope") == [f"Ping.{ext}", f"Route.{ext}"]
    assert [inc for inc in _includes(root / "geo" / f"Point.{ext}")
            if not inc.startswith("../frame_")] == [f"Unit.{ext}"]

    # Package-wide declarations stay in the package header, not in the type headers.
    route = (root / "nav" / f"Route.{ext}").read_text(encoding="utf-8")
    assert "WIRE_HASH" not in route and "get_message_info" not in route
    assert "WIRE_HASH" in (root / f"nav.structframe.{ext}").read_text(encoding="utf-8")


def _compiler(lang: str) -> str:
    names = ("CC", "gcc", "clang", "cc") if lang == "c" else ("CXX", "g++", "clang++", "c++")
    for name in (os.environ.get(names[0]),) + names[1:]:
        if name and shutil.which(name):
            return shutil.which(name)
    if lang in {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",")}:
        pytest.fail(f"{lang} required (SF_REQUIRE_LANGS) but no compiler is installed")
    pytest.skip(f"no {lang} compiler installed")


@pytest.mark.parametrize("lang", ["c", "cpp"])
def test_every_type_header_compiles_on_its_own(tmp_path, lang):
    compiler = _compiler(lang)
    root = _generate(tmp_path) / lang
    flags = (["-std=c99"] if lang == "c" else ["-std=c++20"]) + [
        "-Wall", "-Wextra", "-Werror", "-pedantic", "-fsyntax-only", f"-I{root}"]
    headers = sorted(p for pkg in ("geo", "nav") for p in (root / pkg).iterdir())
    assert headers
    for header in headers:
        src = tmp_path / ("one.c" if lang == "c" else "one.cpp")
        src.write_text(f'#include "{header.relative_to(root).as_posix()}"\n', encoding="utf-8")
        r = subprocess.run([compiler, *flags, str(src)], capture_output=True, text=True)
        assert r.returncode == 0, f"{header.name} does not compile on its own:\n{r.stderr}"


@pytest.mark.parametrize("lang", ["c", "cpp"])
def test_editing_one_message_rewrites_only_its_header(tmp_path, lang):
    ext = EXT[lang]
    root = _generate(tmp_path) / lang
    old = 1_000_000_000
    files = [p for p in root.rglob(f"*.{ext}")]
    for path in files:
        os.utime(path, (old, old))

    # Ping gets a field. Its header changes, and so does Choice's (its oneof grows) and the
    # package-wide files (wire hash, message table). Envelope also embeds Ping, but its oneof
    # is sized by Route, so nothing in its header changes; the runtime headers stay as well.
    _generate(tmp_path, NAV.replace("  uint32 seq;\n", "  uint32 seq;\n  uint8 flags;\n"))
    rewritten = sorted(p.relative_to(root).as_posix() for p in files if p.stat().st_mtime != old)
    assert rewritten == sorted([f"nav/Ping.{ext}", f"nav/Choice.{ext}",
                                f"nav.structframe.{ext}", f"structframe_all.{ext}"])


@pytest.mark.parametrize("lang", ["c", "cpp"])
def test_type_names_differing_only_in_case_are_rejected(tmp_path, lang):
    (tmp_path / "s.sf").write_text("package s;\nstruct Pose { uint8 a; }\n"
                                   "message POSE @1 { Pose p; }\n", encoding="utf-8")
    r = run_generator(tmp_path / "s.sf", "--lang", lang, "--out", str(tmp_path / "out"))
    assert r.returncode != 0
    assert "differ only in case" in r.stderr
    # Languages without one file per type are unaffected.
    r = run_generator(tmp_path / "s.sf", "--lang", "py", "--out", str(tmp_path / "out"))
    assert r.returncode == 0, r.stdout + r.stderr
