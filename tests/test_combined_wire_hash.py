#!/usr/bin/env python3
"""The combined ``WIRE_HASH``: one fingerprint for every package generated together.

A node whose schema spans several packages puts one wire hash in its heartbeats. The
generator emits that value at the root of each language's output (the C/C++ umbrella
header, the TS/JS barrel, the Python package, C#'s ``AllPackages`` and Rust's ``lib.rs``),
and every runtime has a helper that computes it from the packages' own ``WIRE_HASH``
values (conformance section 9.4). These tests pin the rule, check that every language
emits the same value, and run each runtime's helper against the generated value.
"""
from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from test_utils import REPO_ROOT, SRC_DIR, find_typescript, run_generator

SCHEMA = REPO_ROOT / "examples" / "package_ids" / "fleet.sf"   # imports sensor_data, actuator_control
# (package id, name, WIRE_HASH) of the three packages in SCHEMA, from their generated code.
PACKAGES = [(3, "fleet", 1033088600), (1, "sensor_data", 1757541289), (2, "actuator_control", 1336393183)]
COMBINED = 3639316964


def _spec_combine(entries) -> int:
    """FNV-1a-32 over each package's WIRE_HASH as a little-endian u32, ordered by package
    id (none counts as 0) and then by name; one package's is its own (conformance 9.4)."""
    if len(entries) == 1:
        return entries[0][2]
    data = b"".join(struct.pack("<I", h) for _id, _name, h in sorted(entries, key=lambda e: (e[0] or 0, e[1])))
    h = 0x811C9DC5
    for b in data:
        h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    return h


def _validate():
    if str(SRC_DIR) not in sys.path:
        sys.path.insert(0, str(SRC_DIR))
    from struct_frame.compiler import validate
    return validate


def _required(lang: str) -> bool:
    return lang in {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",")}


def _need(tool: str | None, lang: str, what: str) -> str:
    path = shutil.which(tool) if tool else None
    if path is None:
        if _required(lang):
            pytest.fail(f"{lang} required (SF_REQUIRE_LANGS) but {what} is not installed")
        pytest.skip(f"{what} not installed")
    return path


@pytest.fixture(scope="module")
def generated(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("combined")
    r = run_generator(SCHEMA, "--lang", "all", "--out", str(out), "--force")
    assert r.returncode == 0, r.stdout + r.stderr
    return out


# --- the rule ------------------------------------------------------------------------------------

def test_known_answer():
    assert _spec_combine(PACKAGES) == COMBINED
    assert _validate().combine_wire_hashes(PACKAGES) == COMBINED


@pytest.mark.parametrize("entries", [
    [],
    [(None, "solo", 0xDEADBEEF)],
    [(None, "b", 1), (None, "a", 2)],                 # no ids: by name
    [(5, "a", 7), (4, "z", 9), (None, "m", 11)],       # no id counts as 0
    [(1, "ab", 3), (1, "a", 4), (1, "B", 5)],          # same id: by name, byte order
    [(0xFF, "x", 0xFFFFFFFF), (0, "y", 0)],
])
def test_generator_rule_matches_the_spec(entries):
    assert _validate().combine_wire_hashes(entries) == _spec_combine(entries)


def test_order_given_does_not_matter():
    validate = _validate()
    assert validate.combine_wire_hashes(reversed(PACKAGES)) == COMBINED
    assert validate.combine_wire_hashes(PACKAGES[1:] + PACKAGES[:1]) == COMBINED


def test_empty_is_the_fnv_offset_basis():
    assert _validate().combine_wire_hashes([]) == 0x811C9DC5


def test_one_package_is_its_own_hash():
    """A one-package node may give either its package's WIRE_HASH or the combined value:
    they are the same, so peers built before the combined value existed still match."""
    assert _validate().combine_wire_hashes([(3, "fleet", 1033088600)]) == 1033088600


def test_one_package_schema_emits_its_own_hash(tmp_path):
    out = tmp_path / "out"
    r = run_generator(REPO_ROOT / "examples" / "basic" / "hello.sf", "--lang", "c,py", "--out", str(out), "--force")
    assert r.returncode == 0, r.stdout + r.stderr
    own = re.search(r"^WIRE_HASH = (\d+)$", (out / "py" / "structframe" / "hello.py").read_text(encoding="utf-8"), re.M)
    combined = re.search(r"STRUCTFRAME_ALL_WIRE_HASH \(\(uint32_t\)(\d+)u\)",
                         (out / "c" / "structframe_all.h").read_text(encoding="utf-8"))
    assert own and combined and own.group(1) == combined.group(1)


# --- the generated value ------------------------------------------------------------------------

def test_package_hashes_are_the_pinned_ones(generated):
    py = generated / "py" / "structframe"
    for _id, name, wire_hash in PACKAGES:
        text = (py / f"{name}.py").read_text(encoding="utf-8")
        assert re.search(r"^WIRE_HASH = (\d+)$", text, re.M).group(1) == str(wire_hash), name


def test_every_language_emits_the_combined_value(generated):
    files = {
        "c": (generated / "c" / "structframe_all.h",
              r"#define STRUCTFRAME_ALL_WIRE_HASH \(\(uint32_t\)(\d+)u\)"),
        "cpp": (generated / "cpp" / "structframe_all.hpp", r"inline constexpr uint32_t WIRE_HASH = (\d+)u;"),
        "py": (generated / "py" / "structframe" / "__init__.py", r"^WIRE_HASH = (\d+)$"),
        "ts": (generated / "ts" / "index.ts", r"^export const WIRE_HASH = (\d+);"),
        "js": (generated / "js" / "index.js", r"^exports\.WIRE_HASH = (\d+);"),
        "csharp": (generated / "csharp" / "AllPackages.cs", r"public const uint WIRE_HASH = (\d+)U;"),
    }
    for lang, (path, pattern) in files.items():
        m = re.search(pattern, path.read_text(encoding="utf-8"), re.M)
        assert m and int(m.group(1)) == COMBINED, f"{lang}: {path.name} lacks WIRE_HASH = {COMBINED}"
    # Rust computes it at compile time (lib.rs also lists packages from earlier runs).
    lib = (generated / "rust" / "lib.rs").read_text(encoding="utf-8")
    listed = re.search(r"pub const WIRE_HASH: u32 = frame_base::combine_wire_hashes\(&\[(.*?)\]\);", lib, re.S)
    assert listed, "lib.rs lacks the combined WIRE_HASH"
    assert sorted(re.findall(r"(\w+)::WIRE_PACKAGE", listed.group(1))) == sorted(n for _i, n, _h in PACKAGES)


# --- each runtime's helper ----------------------------------------------------------------------
# Each program combines the generated per-package values (listed out of order) with its
# runtime's helper, prints the result and fails unless it equals the generated combined value.

def test_python_runtime(generated):
    code = (
        "import structframe as sf\n"
        "from structframe.system_node import combine_wire_hashes\n"
        "h = combine_wire_hashes([(3, 'fleet', sf.fleet.WIRE_HASH), (1, 'sensor_data', sf.sensor_data.WIRE_HASH),\n"
        "                         (2, 'actuator_control', sf.actuator_control.WIRE_HASH)])\n"
        "assert h == sf.WIRE_HASH, (h, sf.WIRE_HASH)\n"
        "print(h)\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, PYTHONPATH=str(generated / "py")))
    assert r.returncode == 0, r.stdout + r.stderr
    assert int(r.stdout) == COMBINED


def test_javascript_runtime(generated):
    node = _need("node", "js", "node")
    code = (
        "const sf = require('./index.js');\n"
        "const h = sf.combineWireHashes([\n"
        "  { packageId: 3, name: 'fleet', wireHash: sf.fleet.WIRE_HASH },\n"
        "  { name: 'sensor_data', packageId: 1, wireHash: sf.sensor_data.WIRE_HASH },\n"
        "  { packageId: 2, name: 'actuator_control', wireHash: sf.actuator_control.WIRE_HASH },\n"
        "]);\n"
        "if (h !== sf.WIRE_HASH) { console.error(h, sf.WIRE_HASH); process.exit(1); }\n"
        "if (sf.combineWireHashes([{ name: 'solo', wireHash: 0xdeadbeef }]) !== %d) process.exit(2);\n"
        "console.log(h);\n") % _spec_combine([(None, "solo", 0xDEADBEEF)])
    r = subprocess.run([node, "-e", code], capture_output=True, text=True, timeout=120, cwd=generated / "js")
    assert r.returncode == 0, r.stdout + r.stderr
    assert int(r.stdout) == COMBINED


TS_CHECK = """\
import { WIRE_HASH, combineWireHashes, WirePackage, fleet, sensor_data, actuator_control } from './index';

const packages: WirePackage[] = [
    { packageId: 3, name: 'fleet', wireHash: fleet.WIRE_HASH },
    { packageId: 1, name: 'sensor_data', wireHash: sensor_data.WIRE_HASH },
    { packageId: 2, name: 'actuator_control', wireHash: actuator_control.WIRE_HASH },
];
const h: number = combineWireHashes(packages);
if (h !== WIRE_HASH) { console.error(h, WIRE_HASH); process.exit(1); }
console.log(h);
"""


def test_typescript_runtime(generated):
    node = _need("node", "ts", "node")
    found = find_typescript()
    if found is None:
        if _required("ts"):
            pytest.fail("ts required (SF_REQUIRE_LANGS) but TypeScript is not installed (npm ci)")
        pytest.skip("TypeScript toolchain not installed (npm ci)")
    tsc, types = found
    ts = generated / "ts"
    (ts / "check_wire_hash.ts").write_text(TS_CHECK, encoding="utf-8")
    build = subprocess.run(
        [str(tsc), "--target", "es2020", "--module", "commonjs", "--esModuleInterop", "--strict",
         "--skipLibCheck", "--types", "node", "--typeRoots", str(types),
         "--outDir", str(ts / "dist"), str(ts / "check_wire_hash.ts")],
        capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stdout + build.stderr
    r = subprocess.run([node, str(ts / "dist" / "check_wire_hash.js")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert int(r.stdout) == COMBINED


C_CHECK = """\
#include <stdio.h>
#include "sf_node.h"
#include "structframe_all.h"

int main(void) {
    const sf_wire_package_t packages[] = {
        {3, "fleet", FLEET_WIRE_HASH},
        {1, "sensor_data", SENSOR_DATA_WIRE_HASH},
        {2, "actuator_control", ACTUATOR_CONTROL_WIRE_HASH},
    };
    uint32_t h = sf_combine_wire_hashes(packages, 3);
    if (h != STRUCTFRAME_ALL_WIRE_HASH) return 1;
    if (packages[0].package_id != 3) return 2; /* left as it was */
    printf("%lu\\n", (unsigned long)h);
    return 0;
}
"""

CPP_CHECK = """\
#include <cstdio>
#include "sf_node.hpp"
#include "structframe_all.hpp"

namespace sf = structframe;

// The helper is constexpr, so the combined value can be checked at compile time.
static_assert(sf::combine_wire_hashes({
                  {3, "fleet", sf::fleet::WIRE_HASH},
                  {1, "sensor_data", sf::sensor_data::WIRE_HASH},
                  {2, "actuator_control", sf::actuator_control::WIRE_HASH},
              }) == sf::WIRE_HASH);

int main() {
    const sf::WirePackage packages[] = {
        {2, "actuator_control", sf::actuator_control::WIRE_HASH},
        {3, "fleet", sf::fleet::WIRE_HASH},
        {1, "sensor_data", sf::sensor_data::WIRE_HASH},
    };
    uint32_t h = sf::combine_wire_hashes(packages, 3);
    if (h != sf::WIRE_HASH) return 1;
    std::printf("%lu\\n", static_cast<unsigned long>(h));
    return 0;
}
"""


def _build_and_run(cmd, exe) -> str:
    build = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stdout + build.stderr
    r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"exit {r.returncode}: {r.stdout}{r.stderr}"
    return r.stdout


def test_c_runtime(generated, tmp_path):
    cc = _need(os.environ.get("CC", "gcc"), "c", "a C compiler")
    c_dir = generated / "c"
    src = tmp_path / "check_wire_hash.c"
    src.write_text(C_CHECK, encoding="utf-8")
    exe = tmp_path / ("check.exe" if os.name == "nt" else "check")
    out = _build_and_run([cc, "-std=c11", "-Wall", "-Werror", f"-I{c_dir}", str(src), "-o", str(exe)], exe)
    assert int(out) == COMBINED


def test_cpp_runtime(generated, tmp_path):
    cxx = _need(os.environ.get("CXX", "g++"), "cpp", "a C++ compiler")
    cpp_dir = generated / "cpp"
    src = tmp_path / "check_wire_hash.cpp"
    src.write_text(CPP_CHECK, encoding="utf-8")
    exe = tmp_path / ("check.exe" if os.name == "nt" else "check")
    out = _build_and_run([cxx, "-std=c++20", "-Wall", "-Werror", f"-I{cpp_dir}", str(src), "-o", str(exe)], exe)
    assert int(out) == COMBINED


RUST_CHECK = """\
use structframe::{actuator_control, combine_wire_hashes, fleet, sensor_data, WirePackage, WIRE_HASH};

// A const fn: the crate's WIRE_HASH is computed at compile time, and so can this be.
const AGAIN: u32 = combine_wire_hashes(&[sensor_data::WIRE_PACKAGE, fleet::WIRE_PACKAGE,
                                         actuator_control::WIRE_PACKAGE]);

fn main() {
    assert_eq!(AGAIN, WIRE_HASH);
    let by_hand = [
        WirePackage { package_id: 3, name: "fleet", wire_hash: fleet::WIRE_HASH },
        WirePackage { package_id: 2, name: "actuator_control", wire_hash: actuator_control::WIRE_HASH },
        WirePackage { package_id: 1, name: "sensor_data", wire_hash: sensor_data::WIRE_HASH },
    ];
    assert_eq!(combine_wire_hashes(&by_hand), WIRE_HASH);
    assert_eq!(fleet::WIRE_PACKAGE, by_hand[0]);
    println!("{}", WIRE_HASH);
}
"""


def test_rust_runtime(generated):
    cargo = _need("cargo", "rust", "cargo")
    rust_dir = generated / "rust"
    toml = (rust_dir / "Cargo.toml").read_text(encoding="utf-8")
    name = next(line.split("=", 1)[1].strip().strip('"') for line in toml.splitlines()
                if line.strip().startswith("name"))
    (rust_dir / "examples").mkdir(exist_ok=True)
    (rust_dir / "examples" / "check_wire_hash.rs").write_text(RUST_CHECK.replace("structframe::", f"{name}::"),
                                                              encoding="utf-8")
    r = subprocess.run([cargo, "run", "--quiet", "--example", "check_wire_hash"], capture_output=True, text=True,
                       cwd=rust_dir, timeout=900,
                       env=dict(os.environ, CARGO_TARGET_DIR=str(rust_dir / "target")))
    assert r.returncode == 0, r.stdout + r.stderr
    assert int(r.stdout) == COMBINED


CSHARP_CHECK = """\
using System;
using StructFrame;
using StructFrame.Node;

static class Program {
    static int Main() {
        uint h = WireHash.Combine(new[] {
            new WirePackage(3, "fleet", StructFrame.Fleet.Constants.WIRE_HASH),
            new WirePackage(1, "sensor_data", StructFrame.SensorData.Constants.WIRE_HASH),
            new WirePackage(2, "actuator_control", StructFrame.ActuatorControl.Constants.WIRE_HASH),
        });
        if (h != AllPackages.WIRE_HASH) return 1;
        Console.WriteLine(h);
        return 0;
    }
}
"""


def test_csharp_runtime(generated, tmp_path):
    dotnet = _need("dotnet", "csharp", "dotnet")
    proj = tmp_path / "check"
    proj.mkdir()
    tfm = os.environ.get("SF_DOTNET_TFM", "net10.0")
    (proj / "Check.csproj").write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup><OutputType>Exe</OutputType><TargetFramework>{tfm}</TargetFramework>
  <Nullable>enable</Nullable></PropertyGroup>
  <ItemGroup><ProjectReference Include="{(generated / 'csharp' / 'StructFrame.csproj').as_posix()}" /></ItemGroup>
</Project>
""", encoding="utf-8")
    (proj / "Program.cs").write_text(CSHARP_CHECK, encoding="utf-8")
    r = subprocess.run([dotnet, "run", "--project", str(proj)], capture_output=True, text=True, timeout=1500)
    subprocess.run([dotnet, "build-server", "shutdown"], capture_output=True, timeout=120)
    if r.returncode != 0 and "NETSDK1045" in r.stdout + r.stderr and not _required("csharp"):
        pytest.skip(f"target framework {tfm} not installed")
    assert r.returncode == 0, r.stdout + r.stderr
    assert int(r.stdout.strip().splitlines()[-1]) == COMBINED
