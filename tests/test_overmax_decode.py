#!/usr/bin/env python3
"""Decoding a count or length above max_size, in every runtime.

A sender whose schema allows more elements (or a newer revision of the schema) can send a
variable array or string with a count above the receiver's max_size. A frame that passed its
checksum must still decode: the receiver keeps the first max_size elements, skips the rest,
and reads every later field from the right place. Only a buffer too short for the stated
count is rejected. The decoded message re-encodes as the capped one.

The fixed (MAX_SIZE) layout has room for max_size elements only, so a count above it there is
capped too.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from test_utils import load_generated_module, run_generator

# `Plain` keeps the package's C/C++ structs packed: in a package whose messages are all
# variable they are not, and the C/C++ decoders of the fixed layout then misread it
# (docs/dev/ROADMAP.md).
SCHEMA = """package overmax;

message Base @1 [variable] {
  uint8 id;
  vector<uint16, 4> vals;
  string<4> name;
  vector<uint8, 300> blob;
  uint16 trailer;
}

message Plain @2 {
  uint8 x;
}
"""

BLOB = bytes(i & 0xFF for i in range(302))

# Variable encoding with every bounded field above its max_size: vals 6 of 4, name 6 of 4,
# blob 302 of 300 (a 2-byte count). The trailer must still read 0xBEEF.
OVER = (bytes([7, 6]) + b"".join(v.to_bytes(2, "little") for v in range(1, 7))
        + bytes([6]) + b"abcdef"
        + (302).to_bytes(2, "little") + BLOB
        + (0xBEEF).to_bytes(2, "little"))
# vals claims 6 elements but the buffer ends after 5.
TRUNCATED = OVER[:2 + 5 * 2]

CAPPED = dict(id=7, vals=[1, 2, 3, 4], name=b"abcd", blob=list(BLOB[:300]), trailer=0xBEEF)


def _fixed_over(mod) -> bytes:
    """The capped message in the fixed (MAX_SIZE) layout, with each count/length set above
    max_size: id | vals count, 4 x u16 | name length, 4 bytes | blob count (u16), 300 | trailer."""
    data = bytearray(mod.Base(**CAPPED).serialize_max_size())
    assert len(data) == mod.Base.MAX_SIZE == 319
    data[1] = 6
    data[10] = 6
    data[15:17] = (302).to_bytes(2, "little")
    return bytes(data)


def _inputs(mod) -> list[bytes]:
    return [OVER, _fixed_over(mod), TRUNCATED]


def _expected(mod) -> list[str]:
    capped = mod.Base(**CAPPED).serialize().hex()
    return [capped, capped, "rejected"]


def _tool(lang: str, *names: str) -> str:
    for name in names:
        if name and shutil.which(name):
            return shutil.which(name)
    if lang in {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",")}:
        pytest.fail(f"{lang} required (SF_REQUIRE_LANGS) but {names[-1]} is not installed")
    pytest.skip(f"{names[-1]} not installed")


@pytest.fixture
def generated(tmp_path):
    sf = tmp_path / "overmax.sf"
    sf.write_text(SCHEMA, encoding="utf-8")

    def gen(lang: str) -> Path:
        out = tmp_path / lang
        r = run_generator(sf, f"--build_{lang}", f"--{lang}_path", str(out))
        assert r.returncode == 0, r.stdout + r.stderr
        return out

    py = gen("py")
    mod = load_generated_module(py / "structframe" / "overmax.py", f"overmax_{tmp_path.name}")
    return gen, mod


def _c_array(data: bytes) -> str:
    return "{" + ", ".join(f"0x{b:02x}" for b in data) + "}"


def test_python(generated):
    _, mod = generated
    got = []
    for data in _inputs(mod):
        try:
            m = mod.Base.deserialize(data)
        except (ValueError, IndexError):
            m = None
        got.append("rejected" if m is None else m.serialize().hex())
    assert got == _expected(mod)
    m = mod.Base.deserialize(OVER)
    assert (m.vals, m.name, m.trailer) == ([1, 2, 3, 4], b"abcd", 0xBEEF)


C_API = {
    "c": ('#include "overmax.structframe.h"\n'
          "#define DECL(m) OvermaxBase m; OvermaxBase_init(&m);\n"
          "#define DESER(m, in, n) OvermaxBase_deserialize(in, n, &m)\n"
          "#define SER(m, b) OvermaxBase_serialize(&m, b)\n"),
    "cpp": ('#include "overmax.structframe.hpp"\n'
            "using structframe::overmax::Base;\n"
            "#define DECL(m) Base m{};\n"
            "#define DESER(m, in, n) m.deserialize(in, n)\n"
            "#define SER(m, b) m.serialize(b)\n"),
}


@pytest.mark.parametrize("lang", ["c", "cpp"])
def test_c_family(generated, tmp_path, lang):
    compiler = (_tool("c", os.environ.get("CC", ""), "gcc", "clang", "cc") if lang == "c"
                else _tool("cpp", os.environ.get("CXX", ""), "g++", "clang++", "c++"))
    gen, mod = generated
    out = gen(lang)
    cases = "\n".join(
        f"  {{ static const uint8_t in[] = {_c_array(data)}; DECL(m)\n"
        "    if (DESER(m, in, sizeof in) == 0) puts(\"rejected\"); else dump(buf, SER(m, buf)); }"
        for data in _inputs(mod))
    src = tmp_path / f"main.{lang}"
    src.write_text("#include <stdio.h>\n" + C_API[lang] +
                   "static void dump(const uint8_t* b, size_t n) {\n"
                   '  for (size_t i = 0; i < n; i++) printf("%02x", b[i]);\n  printf("\\n");\n}\n'
                   "int main(void) {\n  static uint8_t buf[1024];\n" + cases + "\n  return 0;\n}\n",
                   encoding="utf-8")
    exe = tmp_path / ("app.exe" if sys.platform == "win32" else "app.out")
    std = "-std=c11" if lang == "c" else "-std=c++20"
    build = subprocess.run([compiler, std, "-Wall", "-Wextra", f"-I{out}", str(src), "-o", str(exe)],
                           capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr[-3000:]
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.split() == _expected(mod)


def test_rust(generated, tmp_path):
    cargo = _tool("rust", "cargo")
    gen, mod = generated
    lib = gen("rust")
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / "Cargo.toml").write_text(
        '[package]\nname = "overmax_app"\nversion = "0.1.0"\nedition = "2021"\n\n'
        f'[dependencies]\nstruct_frame_sdk = {{ path = "{lib.as_posix()}" }}\n', encoding="utf-8")
    inputs = ", ".join(f"&{list(data)}[..]" for data in _inputs(mod))
    (app / "src" / "main.rs").write_text(
        "use struct_frame_sdk::overmax::*;\n"
        "fn main() {\n"
        f"    let inputs: [&[u8]; 3] = [{inputs}];\n"
        "    let mut buf = [0u8; 1024];\n"
        "    for data in inputs {\n"
        "        match Base::unpack(data) {\n"
        "            Some(m) => { let n = m.pack(&mut buf); println!(\"{}\", buf[..n].iter().map(|b| format!(\"{:02x}\", b)).collect::<String>()); }\n"
        "            None => println!(\"rejected\"),\n"
        "        }\n"
        "    }\n"
        "}\n", encoding="utf-8")
    run = subprocess.run([cargo, "run", "-q", "--manifest-path", str(app / "Cargo.toml")],
                         capture_output=True, text=True, timeout=900,
                         env=dict(os.environ, CARGO_TARGET_DIR=str(tmp_path / "target")))
    assert run.returncode == 0, run.stderr[-3000:]
    assert run.stdout.split() == _expected(mod)


def test_csharp(generated, tmp_path):
    dotnet = _tool("csharp", "dotnet")
    gen, mod = generated
    lib = gen("csharp")
    app = tmp_path / "app"
    app.mkdir()
    (app / "app.csproj").write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>net10.0</TargetFramework>
    <Nullable>enable</Nullable>
  </PropertyGroup>
  <ItemGroup><ProjectReference Include="{(lib / 'StructFrame.csproj').as_posix()}" /></ItemGroup>
</Project>
""", encoding="utf-8")
    inputs = ",\n            ".join("new byte[] { " + ", ".join(str(b) for b in data) + " }"
                                    for data in _inputs(mod))
    (app / "Program.cs").write_text("""using System;
using StructFrame.Overmax;

internal static class Program
{
    static void Main()
    {
        byte[][] inputs = {
            """ + inputs + """
        };
        foreach (var data in inputs)
        {
            try
            {
                Console.WriteLine(Convert.ToHexString(Base.Deserialize(data).Serialize()).ToLowerInvariant());
            }
            catch (Exception e) when (e is System.IO.InvalidDataException or ArgumentException)
            {
                Console.WriteLine("rejected");
            }
        }
    }
}
""", encoding="utf-8")
    run = subprocess.run([dotnet, "run", "--project", str(app / "app.csproj")],
                         capture_output=True, text=True, timeout=1500)
    subprocess.run([dotnet, "build-server", "shutdown"], capture_output=True, timeout=120)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
    assert run.stdout.split() == _expected(mod)


def test_javascript(generated, tmp_path):
    """JavaScript and TypeScript come from the same generator (ts_js_gen)."""
    node = _tool("js", "node")
    gen, mod = generated
    out = gen("js")
    script = tmp_path / "t.js"
    script.write_text(f"""
const m = require({json.dumps(str(out / 'overmax.structframe.js'))});
const inputs = {json.dumps([list(data) for data in _inputs(mod)])};
for (const data of inputs) {{
  try {{
    const msg = m.Base.deserialize(Buffer.from(data));
    console.log(Buffer.from(msg.serialize()).toString("hex"));
  }} catch (e) {{
    if (!(e instanceof RangeError)) throw e;
    console.log("rejected");
  }}
}}
""", encoding="utf-8")
    run = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-3000:]
    assert run.stdout.split() == _expected(mod)
