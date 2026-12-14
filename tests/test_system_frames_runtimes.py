#!/usr/bin/env python3
"""System-message known answers for the C, C++, JavaScript, C# and Rust runtimes.

Companion to ``test_system_frames.py``, which holds the spec encoder, the vectors and the
Python runtime tests. Each runtime here

* encodes every vector through its own system-message API (typed messages, tails, sequence
  and addressing) as an id-0 frame of the vector's profile and must produce the spec frame
  byte for byte, and
* decodes every spec frame byte by byte (stream mode) with system messages delivered and
  reports the system message id, header fields and payload (after the SYS_MSG_ID byte).

The vectors cover all five standard profiles and a custom Tiny + Default profile; minimal
profiles are read without any application message info.

TypeScript is covered through the checked-in JavaScript, which is compiled from it. Mixed
streams (hidden vs delivered, counters, chunking) are compared across runtimes in
``test_stream_cross_lang.py``.
"""
from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from test_known_answer import BOILERPLATE
from test_known_answer import fletcher16
from test_system_frames import EXPECTED, LAYOUT, VECTORS, spec_payload

EXPECTED_HEX = [frame.hex() for frame in EXPECTED]


def _expected_lines():
    lines = [f"E {h}" for h in EXPECTED_HEX]
    for v in VECTORS:
        msg_id = LAYOUT[v.message][0]
        seq, sys_id, comp_id = v.header_ids()
        lines.append(f"D {msg_id} {seq} {sys_id} {comp_id} {spec_payload(v).hex()}")
    return lines


EXPECTED_LINES = _expected_lines()


def _check(output: str, lang: str):
    got = [line.strip() for line in output.splitlines() if line.strip()]
    assert got == EXPECTED_LINES, f"{lang}: system frames differ from the spec\n" + "\n".join(
        f"  {'ok ' if g == w else 'BAD'} got {g}\n      want {w}" for g, w in zip(got, EXPECTED_LINES))


def _camel(name):
    head, *rest = name.split("_")
    return head + "".join(p.capitalize() for p in rest)


def _pascal(name):
    return "".join(p.capitalize() for p in name.split("_"))


def _bytes_list(data: bytes) -> str:
    return ", ".join(str(b) for b in data)


# A Standard frame of application message 5 (payload AA, zero magic) after a system message
# on a runtime built without system-message support: the id-0 frame takes the unknown-id
# path (CRC failure with zero magic) and the length keeps the reader in sync.
_APP_BODY = bytes([1, 5, 0xAA])
APP_FRAME = b"\x90\x71" + _APP_BODY + fletcher16(_APP_BODY, 0, 0)


# --------------------------------------------------------------------------- C

C_CONFIG = {"standard": "PROFILE_STANDARD_CONFIG", "sensor": "PROFILE_SENSOR_CONFIG",
            "ipc": "PROFILE_IPC_CONFIG", "bulk": "PROFILE_BULK_CONFIG",
            "network": "PROFILE_NETWORK_CONFIG", "tiny_default": "TINY_DEFAULT_CONFIG"}


def _c_source() -> str:
    enc = []
    for i, v in enumerate(VECTORS):
        msg_id, _fmt, _m, names = LAYOUT[v.message]
        sets = " ".join(f"m.{n} = {val}u;" for n, val in zip(names, v.fields))
        tail = f"static const uint8_t tail{i}[] = {{{_bytes_list(v.tail) or '0'}}};"
        enc.append(f"""  {{
    SfSystem{v.message} m; memset(&m, 0, sizeof m); {sets}
    {tail}
    uint8_t fixed[64]; size_t fl = SfSystem{v.message}_serialize(&m, fixed);
    uint8_t buf[2048];
    size_t n = profile_encode_system_frame(&{C_CONFIG[v.profile]}, buf, sizeof buf, {v.seq}, {v.sys_id}, {v.comp_id},
                                           {msg_id}, fixed, fl, tail{i}, {len(v.tail)});
    dump("E ", buf, n);
  }}""")
    dec = []
    for i, v in enumerate(VECTORS):
        dec.append(f"""  {{
    static const uint8_t frame[] = {{{_bytes_list(EXPECTED[i])}}};
    uint8_t internal[2048];
    accumulating_reader_t r;
    accumulating_reader_init(&r, &{C_CONFIG[v.profile]}, internal, sizeof internal, NULL);
    accumulating_reader_set_deliver_system_frames(&r, true);
    for (size_t k = 0; k < sizeof frame; k++) {{
      frame_msg_info_t f = accumulating_reader_push_byte(&r, frame[k]);
      if (f.valid && f.is_system) {{
        printf("D %u %u %u %u ", f.msg_id, f.sequence, f.system_id, f.component_id);
        dump("", f.msg_data, f.msg_len);
      }}
    }}
  }}""")
    return f"""#include <stdio.h>
#include <string.h>
#include "sf_system.structframe.h"
#include "frame_profiles.h"
static const profile_config_t TINY_DEFAULT_CONFIG = {{.header = HEADER_TINY_CONFIG, .payload = PAYLOAD_DEFAULT_CONFIG}};
static void dump(const char* prefix, const uint8_t* p, size_t n) {{
  printf("%s", prefix);
  for (size_t i = 0; i < n; i++) printf("%02x", p[i]);
  printf("\\n");
}}
int main(void) {{
{chr(10).join(enc)}
{chr(10).join(dec)}
  return 0;
}}
"""


def test_c_runtime_system_frames(tmp_path):
    cc = shutil.which(os.environ.get("CC", "gcc"))
    if cc is None:
        pytest.skip("no C compiler")
    src = tmp_path / "sys.c"
    src.write_text(_c_source(), encoding="utf-8")
    exe = tmp_path / ("sys_c.exe" if os.name == "nt" else "sys_c")
    build = subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic",
                            f"-I{BOILERPLATE / 'c'}", str(src), "-o", str(exe)],
                           capture_output=True, text=True, timeout=600)
    assert build.returncode == 0, build.stdout + build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    _check(run.stdout, "C")


def test_c_runtime_compiles_without_system_frames(tmp_path):
    """SF_DISABLE_SYSTEM_FRAMES compiles the reader support out: an id-0 frame then takes the
    unknown-id path, and the length field keeps the reader in sync for the next frame."""
    cc = shutil.which(os.environ.get("CC", "gcc"))
    if cc is None:
        pytest.skip("no C compiler")
    src = tmp_path / "off.c"
    src.write_text(f"""#include <stdio.h>
#include "frame_parsers.h"
int main(void) {{
  static const uint8_t frame[] = {{{_bytes_list(EXPECTED[0] + APP_FRAME)}}};
  uint8_t internal[256];
  accumulating_reader_t r;
  accumulating_reader_init(&r, &PROFILE_STANDARD_CONFIG, internal, sizeof internal, NULL);
  accumulating_reader_set_deliver_system_frames(&r, true);
  accumulating_reader_add_data(&r, frame, sizeof frame);
  frame_msg_info_t f; int valid = 0; unsigned id = 0;
  while (accumulating_reader_try_next(&r, &f)) if (f.valid) {{ valid++; id = f.msg_id + (f.is_system ? 1000u : 0u); }}
  printf("%d %u %u %u\\n", valid, id, r.diagnostics.cnt_system_frames, r.diagnostics.cnt_crc_failures);
  return 0;
}}
""", encoding="utf-8")
    exe = tmp_path / ("off.exe" if os.name == "nt" else "off")
    build = subprocess.run([cc, "-std=c99", "-Wall", "-DSF_DISABLE_SYSTEM_FRAMES", f"-I{BOILERPLATE / 'c'}",
                            str(src), "-o", str(exe)], capture_output=True, text=True, timeout=600)
    assert build.returncode == 0, build.stdout + build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.stdout.split() == ["1", "5", "0", "1"]


# --------------------------------------------------------------------------- C++

CPP_CONFIG = {"standard": "ProfileStandardConfig", "sensor": "ProfileSensorConfig",
              "ipc": "ProfileIPCConfig", "bulk": "ProfileBulkConfig",
              "network": "ProfileNetworkConfig", "tiny_default": "TinyDefaultConfig"}


def _cpp_source() -> str:
    enc, dec = [], []
    for i, v in enumerate(VECTORS):
        _msg_id, _fmt, _m, names = LAYOUT[v.message]
        sets = " ".join(f"m.{n} = {val}u;" for n, val in zip(names, v.fields))
        enc.append(f"""  {{
    sf_system::{v.message} m{{}}; {sets}
    const uint8_t tail[] = {{{_bytes_list(v.tail) or '0'}}};
    uint8_t buf[2048];
    size_t n = system_frames::encode<{CPP_CONFIG[v.profile]}>(buf, sizeof buf, m, tail, {len(v.tail)}, {v.seq},
                                                             {v.sys_id}, {v.comp_id});
    dump("E ", buf, n);
  }}""")
        dec.append(f"""  {{
    const uint8_t frame[] = {{{_bytes_list(EXPECTED[i])}}};
    AccumulatingReader<{CPP_CONFIG[v.profile]}, 2048, MessageInfoFn> r(no_info);
    r.set_deliver_system_frames(true);
    for (uint8_t b : frame) {{
      FrameMsgInfo f = r.push_byte(b);
      if (f.valid && f.is_system) {{
        std::printf("D %u %u %u %u ", f.msg_id, f.sequence, f.system_id, f.component_id);
        dump("", f.msg_data, f.msg_len);
      }}
    }}
  }}""")
    return f"""#include <cstdio>
#include "frame_profiles.hpp"
#include "sf_system.structframe.hpp"
using namespace structframe;
using TinyDefaultConfig = ProfileConfig<headers::HEADER_TINY_CONFIG, payloads::PAYLOAD_DEFAULT_CONFIG>;
static MessageInfo no_info(uint16_t) {{ return MessageInfo(); }}
static void dump(const char* prefix, const uint8_t* p, size_t n) {{
  std::printf("%s", prefix);
  for (size_t i = 0; i < n; i++) std::printf("%02x", p[i]);
  std::printf("\\n");
}}
int main() {{
{chr(10).join(enc)}
{chr(10).join(dec)}
  return 0;
}}
"""


def test_cpp_runtime_system_frames(tmp_path):
    cxx = shutil.which(os.environ.get("CXX", "g++"))
    if cxx is None:
        pytest.skip("no C++ compiler")
    src = tmp_path / "sys.cpp"
    src.write_text(_cpp_source(), encoding="utf-8")
    exe = tmp_path / ("sys_cpp.exe" if os.name == "nt" else "sys_cpp")
    build = subprocess.run([cxx, "-std=c++20", "-Wall", "-Wextra", "-Wno-class-memaccess", f"-I{BOILERPLATE / 'cpp'}",
                            str(src), "-o", str(exe)], capture_output=True, text=True, timeout=600)
    assert build.returncode == 0, build.stdout + build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    _check(run.stdout, "C++")



def test_cpp_runtime_compiles_without_system_frames(tmp_path):
    """SF_DISABLE_SYSTEM_FRAMES compiles the reader support out (see the C test)."""
    cxx = shutil.which(os.environ.get("CXX", "g++"))
    if cxx is None:
        pytest.skip("no C++ compiler")
    src = tmp_path / "off.cpp"
    src.write_text(f"""#include <cstdio>
#include "frame_profiles.hpp"
using namespace structframe;
static MessageInfo no_info(uint16_t) {{ return MessageInfo(); }}
int main() {{
  const uint8_t frame[] = {{{_bytes_list(EXPECTED[0] + APP_FRAME)}}};
  AccumulatingReader<ProfileStandardConfig, 256, MessageInfoFn> r(no_info);
  r.set_deliver_system_frames(true);
  r.add_data(frame, sizeof frame);
  FrameMsgInfo f; int valid = 0; unsigned id = 0;
  while (r.try_next(f)) if (f.valid) {{ valid++; id = f.msg_id + (f.is_system ? 1000u : 0u); }}
  std::printf("%d %u %u %u\\n", valid, id, r.diagnostics().cnt_system_frames, r.diagnostics().cnt_crc_failures);
  return 0;
}}
""", encoding="utf-8")
    exe = tmp_path / ("off_cpp.exe" if os.name == "nt" else "off_cpp")
    build = subprocess.run([cxx, "-std=c++20", "-Wall", "-DSF_DISABLE_SYSTEM_FRAMES", f"-I{BOILERPLATE / 'cpp'}",
                            str(src), "-o", str(exe)], capture_output=True, text=True, timeout=600)
    assert build.returncode == 0, build.stdout + build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.stdout.split() == ["1", "5", "0", "1"]

# --------------------------------------------------------------------------- JavaScript

JS_CONFIG = {"standard": "rt.ProfileStandardConfig", "sensor": "rt.ProfileSensorConfig",
             "ipc": "rt.ProfileIPCConfig", "bulk": "rt.ProfileBulkConfig",
             "network": "rt.ProfileNetworkConfig", "tiny_default": "tinyDefault"}


def _js_value(fmt_char, value):
    return f"{value}n" if fmt_char == "Q" else str(value)


def test_javascript_runtime_system_frames(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    runtime = (BOILERPLATE / "js" / "index.js").as_posix()
    enc, dec = [], []
    for i, v in enumerate(VECTORS):
        _msg_id, fmt, _m, names = LAYOUT[v.message]
        init = ", ".join(f"{_camel(n)}: {_js_value(c, val)}" for n, c, val in zip(names, fmt[1:], v.fields))
        enc.append(f"""out.push('E ' + hex(rt.encodeSystemMessage({JS_CONFIG[v.profile]}, new rt.sfSystem.{v.message}({{{init}}}),
    {{ tail: Uint8Array.from([{_bytes_list(v.tail)}]), seq: {v.seq}, sysId: {v.sys_id}, compId: {v.comp_id} }})));""")
        dec.append(f"""{{
  const r = new rt.AccumulatingReader({JS_CONFIG[v.profile]}, undefined, 2048, true);
  for (const b of [{_bytes_list(EXPECTED[i])}]) {{
    const f = r.pushByte(b);
    if (f.valid && f.isSystem) out.push(`D ${{f.msgId}} ${{f.sequence}} ${{f.systemId}} ${{f.componentId}} ${{hex(f.msgData.subarray(0, f.msgLen))}}`);
  }}
}}""")
    script = tmp_path / "sys.js"
    script.write_text(f"""const rt = require({runtime!r});
const hex = (b) => Buffer.from(b).toString('hex');
const tinyDefault = rt.createProfileConfig('TinyDefault', rt.HEADER_TINY_CONFIG, rt.PAYLOAD_DEFAULT_CONFIG);
const out = [];
{chr(10).join(enc)}
{chr(10).join(dec)}
console.log(out.join('\\n'));
""", encoding="utf-8")
    run = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    _check(run.stdout, "JavaScript")


# --------------------------------------------------------------------------- C#

CS_CONFIG = {"standard": "Profiles.Standard", "sensor": "Profiles.Sensor", "ipc": "Profiles.IPC",
             "bulk": "Profiles.Bulk", "network": "Profiles.Network", "tiny_default": "tinyDefault"}
CS_TYPES = {"I": "uint", "H": "ushort", "B": "byte", "Q": "ulong"}


def test_csharp_runtime_system_frames(tmp_path):
    dotnet = shutil.which("dotnet")
    if dotnet is None:
        pytest.skip("dotnet not installed")
    enc, dec = [], []
    for i, v in enumerate(VECTORS):
        _msg_id, fmt, _m, names = LAYOUT[v.message]
        init = ", ".join(f"{_pascal(n)} = ({CS_TYPES[c]}){val}" for n, c, val in zip(names, fmt[1:], v.fields))
        enc.append(f"""Console.WriteLine("E " + Hex(SystemFrames.Encode({CS_CONFIG[v.profile]}, new Sf.{v.message} {{ {init} }},
    new byte[] {{ {_bytes_list(v.tail)} }}, {v.seq}, {v.sys_id}, {v.comp_id})));""")
        dec.append(f"""{{
    var r = new AccumulatingReader({CS_CONFIG[v.profile]}, 2048) {{ DeliverSystemFrames = true }};
    foreach (byte b in new byte[] {{ {_bytes_list(EXPECTED[i])} }})
    {{
        var f = r.PushByte(b);
        if (f.Valid && f.IsSystem)
            Console.WriteLine($"D {{f.MsgId}} {{f.Seq}} {{f.SysId}} {{f.CompId}} {{Hex(f.GetPayloadSpan().ToArray())}}");
    }}
}}""")
    fw = (BOILERPLATE / "csharp" / "Framework").as_posix()
    proj = tmp_path / "sys"
    proj.mkdir()
    (proj / "sys.csproj").write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>net10.0</TargetFramework>
    <Nullable>enable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
    <AllowUnsafeBlocks>true</AllowUnsafeBlocks>
  </PropertyGroup>
  <ItemGroup>
    <Compile Include="{fw}/Types/**/*.cs;{fw}/Framing/**/*.cs;{fw}/Profiles/**/*.cs;{fw}/SfSystem/**/*.cs" />
  </ItemGroup>
</Project>
""", encoding="utf-8")
    (proj / "Program.cs").write_text(f"""using System;
using StructFrame;
using StructFrame.Framing;
using StructFrame.Profiles;
using Sf = StructFrame.SfSystem;

static string Hex(byte[] b) => Convert.ToHexString(b).ToLowerInvariant();
var tinyDefault = new ProfileConfig("TinyDefault", HeaderConfigs.Tiny, PayloadConfigs.Default);
{chr(10).join(enc)}
{chr(10).join(dec)}
""", encoding="utf-8")
    run = subprocess.run([dotnet, "run", "--project", str(proj / "sys.csproj")],
                         capture_output=True, text=True, timeout=1500)
    subprocess.run([dotnet, "build-server", "shutdown"], capture_output=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    _check(run.stdout, "C#")


# --------------------------------------------------------------------------- Rust

RUST_CONFIG = {"standard": "PROFILE_STANDARD_CONFIG", "sensor": "PROFILE_SENSOR_CONFIG",
               "ipc": "PROFILE_IPC_CONFIG", "bulk": "PROFILE_BULK_CONFIG",
               "network": "PROFILE_NETWORK_CONFIG", "tiny_default": "TINY_DEFAULT_CONFIG"}


def test_rust_runtime_system_frames(tmp_path):
    cargo = shutil.which("cargo")
    if cargo is None:
        pytest.skip("cargo not installed")
    enc, dec = [], []
    for i, v in enumerate(VECTORS):
        _msg_id, _fmt, _m, names = LAYOUT[v.message]
        init = ", ".join(f"{n}: {val}" for n, val in zip(names, v.fields))
        enc.append(f"""    {{
        let m = sf::{v.message} {{ {init}, ..Default::default() }};
        let mut buf = vec![0u8; 2048];
        let n = system_frames::encode(&{RUST_CONFIG[v.profile]}, &mut buf, &m, &[{_bytes_list(v.tail)}], {v.seq}, {v.sys_id}, {v.comp_id});
        println!("E {{}}", hex(&buf[..n]));
    }}""")
        dec.append(f"""    {{
        let mut r = AccumulatingReader::new({RUST_CONFIG[v.profile]}, 2048);
        r.set_deliver_system_frames(true);
        for &b in [{_bytes_list(EXPECTED[i])}u8].iter() {{
            if let Some(f) = r.push_byte(b, &|_| None) {{
                if f.valid && f.is_system {{
                    println!("D {{}} {{}} {{}} {{}} {{}}", f.msg_id, f.sequence, f.system_id, f.component_id, hex(&f.msg_data));
                }}
            }}
        }}
    }}""")
    crate = tmp_path / "sysrs"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text(
        '[package]\nname = "sysrs"\nversion = "0.0.0"\nedition = "2021"\n\n'
        f'[lib]\nname = "struct_frame_sdk"\npath = "{(BOILERPLATE / "rust" / "lib.rs").as_posix()}"\n\n'
        '[features]\ndefault = ["std"]\nstd = []\n\n'
        '[[bin]]\nname = "sysrs"\npath = "src/main.rs"\n\n[workspace]\n', encoding="utf-8")
    (crate / "src" / "main.rs").write_text(f"""#![allow(clippy::all)]
use struct_frame_sdk::frame_profiles::*;
use struct_frame_sdk::frame_headers::HEADER_TINY_CONFIG;
use struct_frame_sdk::payload_types::PAYLOAD_DEFAULT_CONFIG;
use struct_frame_sdk::sf_system as sf;
use struct_frame_sdk::system_frames;

fn hex(b: &[u8]) -> String {{ b.iter().map(|x| format!("{{:02x}}", x)).collect() }}

const TINY_DEFAULT_CONFIG: ProfileConfig = ProfileConfig::new(HEADER_TINY_CONFIG, PAYLOAD_DEFAULT_CONFIG);

fn main() {{
{chr(10).join(enc)}
{chr(10).join(dec)}
}}
""", encoding="utf-8")
    run = subprocess.run([cargo, "run", "--quiet", "--manifest-path", str(crate / "Cargo.toml")],
                         capture_output=True, text=True, timeout=1500,
                         env=dict(os.environ, CARGO_TARGET_DIR=str(tmp_path / "target")))
    assert run.returncode == 0, run.stdout + run.stderr
    _check(run.stdout, "Rust")


# --------------------------------------------------------------------------- encode refusals

# Every runtime prints, on one line: the tail limits of (Standard, Ping), (Bulk, Ping),
# (Standard, Heartbeat), (IPC, Ping); then the frame length of six encodes, 0 meaning refused
# (or thrown): a Heartbeat with a tail, a Ping with a tail on Sensor (no length field), a
# Standard Ping with 241 tail bytes (limit 240), a Bulk Ping with 1025 (MAX_TAIL 1024), a
# Standard Ping at its 240-byte limit (2 + 1 + 1 + 1 + 14 + 240 + 2 bytes) and a Sensor Ping
# without a tail (1 + 1 + 1 + 14).
REFUSALS = "R 240 1024 0 0 0 0 0 0 261 17"


def _build_run(cmd_build, exe, lang):
    build = subprocess.run(cmd_build, capture_output=True, text=True, timeout=600)
    assert build.returncode == 0, build.stdout + build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == REFUSALS, f"{lang}: {run.stdout.strip()}"


def test_c_runtime_encode_refusals(tmp_path):
    cc = shutil.which(os.environ.get("CC", "gcc"))
    if cc is None:
        pytest.skip("no C compiler")
    src = tmp_path / "refuse.c"
    src.write_text("""#include <stdio.h>
#include <string.h>
#include "sf_system.structframe.h"
#include "frame_profiles.h"
static uint8_t tail[1100];
static uint8_t buf[2048];
int main(void) {
  SfSystemPing ping; memset(&ping, 0, sizeof ping);
  SfSystemHeartbeat hb; memset(&hb, 0, sizeof hb);
  uint8_t pf[64], hf[64];
  size_t pl = SfSystemPing_serialize(&ping, pf), hl = SfSystemHeartbeat_serialize(&hb, hf);
  printf("R %zu %zu %zu %zu", profile_system_tail_limit(&PROFILE_STANDARD_CONFIG, SF_SYSTEM_PING_MSG_ID),
         profile_system_tail_limit(&PROFILE_BULK_CONFIG, SF_SYSTEM_PING_MSG_ID),
         profile_system_tail_limit(&PROFILE_STANDARD_CONFIG, SF_SYSTEM_HEARTBEAT_MSG_ID),
         profile_system_tail_limit(&PROFILE_IPC_CONFIG, SF_SYSTEM_PING_MSG_ID));
#define ENC(cfg, id, f, fl, n) printf(" %zu", profile_encode_system_frame(&cfg, buf, sizeof buf, 0, 0, 0, id, f, fl, tail, n))
  ENC(PROFILE_STANDARD_CONFIG, SF_SYSTEM_HEARTBEAT_MSG_ID, hf, hl, 1);
  ENC(PROFILE_SENSOR_CONFIG, SF_SYSTEM_PING_MSG_ID, pf, pl, 1);
  ENC(PROFILE_STANDARD_CONFIG, SF_SYSTEM_PING_MSG_ID, pf, pl, 241);
  ENC(PROFILE_BULK_CONFIG, SF_SYSTEM_PING_MSG_ID, pf, pl, 1025);
  ENC(PROFILE_STANDARD_CONFIG, SF_SYSTEM_PING_MSG_ID, pf, pl, 240);
  ENC(PROFILE_SENSOR_CONFIG, SF_SYSTEM_PING_MSG_ID, pf, pl, 0);
  printf("\\n");
  return 0;
}
""", encoding="utf-8")
    exe = tmp_path / ("refuse_c.exe" if os.name == "nt" else "refuse_c")
    _build_run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic", f"-I{BOILERPLATE / 'c'}",
                str(src), "-o", str(exe)], exe, "C")


def test_cpp_runtime_encode_refusals(tmp_path):
    cxx = shutil.which(os.environ.get("CXX", "g++"))
    if cxx is None:
        pytest.skip("no C++ compiler")
    src = tmp_path / "refuse.cpp"
    src.write_text("""#include <cstdio>
#include "frame_profiles.hpp"
#include "sf_system.structframe.hpp"
using namespace structframe;
static uint8_t tail[1100];
static uint8_t buf[2048];
int main() {
  sf_system::Ping ping{};
  sf_system::Heartbeat hb{};
  std::printf("R %zu %zu %zu %zu", system_frames::tail_limit<ProfileStandardConfig>(sf_system::Ping::MSG_ID),
              system_frames::tail_limit<ProfileBulkConfig>(sf_system::Ping::MSG_ID),
              system_frames::tail_limit<ProfileStandardConfig>(sf_system::Heartbeat::MSG_ID),
              system_frames::tail_limit<ProfileIPCConfig>(sf_system::Ping::MSG_ID));
  std::printf(" %zu", system_frames::encode<ProfileStandardConfig>(buf, sizeof buf, hb, tail, 1));
  std::printf(" %zu", system_frames::encode<ProfileSensorConfig>(buf, sizeof buf, ping, tail, 1));
  std::printf(" %zu", system_frames::encode<ProfileStandardConfig>(buf, sizeof buf, ping, tail, 241));
  std::printf(" %zu", system_frames::encode<ProfileBulkConfig>(buf, sizeof buf, ping, tail, 1025));
  std::printf(" %zu", system_frames::encode<ProfileStandardConfig>(buf, sizeof buf, ping, tail, 240));
  std::printf(" %zu\\n", system_frames::encode<ProfileSensorConfig>(buf, sizeof buf, ping, tail, 0));
  return 0;
}
""", encoding="utf-8")
    exe = tmp_path / ("refuse_cpp.exe" if os.name == "nt" else "refuse_cpp")
    _build_run([cxx, "-std=c++20", "-Wall", "-Wextra", f"-I{BOILERPLATE / 'cpp'}", str(src), "-o", str(exe)],
               exe, "C++")


def test_javascript_runtime_encode_refusals(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    runtime = (BOILERPLATE / "js" / "index.js").as_posix()
    script = tmp_path / "refuse.js"
    script.write_text(f"""const rt = require({runtime!r});
const enc = (cfg, msg, n) => {{
  try {{ return rt.encodeSystemMessage(cfg, msg, {{ tail: new Uint8Array(n) }}).length; }} catch (e) {{ return 0; }}
}};
const ping = new rt.sfSystem.Ping({{}});
const hb = new rt.sfSystem.Heartbeat({{}});
const out = ['R',
  rt.systemTailLimit(rt.ProfileStandardConfig, rt.sfSystem.Ping._msgid ?? 0x10),
  rt.systemTailLimit(rt.ProfileBulkConfig, 0x10),
  rt.systemTailLimit(rt.ProfileStandardConfig, 0x01),
  rt.systemTailLimit(rt.ProfileIPCConfig, 0x10),
  enc(rt.ProfileStandardConfig, hb, 1), enc(rt.ProfileSensorConfig, ping, 1),
  enc(rt.ProfileStandardConfig, ping, 241), enc(rt.ProfileBulkConfig, ping, 1025),
  enc(rt.ProfileStandardConfig, ping, 240), enc(rt.ProfileSensorConfig, ping, 0)];
console.log(out.join(' '));
""", encoding="utf-8")
    run = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.strip() == REFUSALS, run.stdout


def test_rust_runtime_encode_refusals(tmp_path):
    cargo = shutil.which("cargo")
    if cargo is None:
        pytest.skip("cargo not installed")
    crate = tmp_path / "refusers"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text(
        '[package]\nname = "refusers"\nversion = "0.0.0"\nedition = "2021"\n\n'
        f'[lib]\nname = "struct_frame_sdk"\npath = "{(BOILERPLATE / "rust" / "lib.rs").as_posix()}"\n\n'
        '[features]\ndefault = ["std"]\nstd = []\n\n'
        '[[bin]]\nname = "refusers"\npath = "src/main.rs"\n\n[workspace]\n', encoding="utf-8")
    (crate / "src" / "main.rs").write_text("""#![allow(clippy::all)]
use struct_frame_sdk::frame_profiles::*;
use struct_frame_sdk::sf_system as sf;
use struct_frame_sdk::system_frames;

fn main() {
    let ping = sf::Ping::default();
    let hb = sf::Heartbeat::default();
    let mut buf = vec![0u8; 2048];
    let mut out = vec![
        system_frames::tail_limit(&PROFILE_STANDARD_CONFIG, 0x10),
        system_frames::tail_limit(&PROFILE_BULK_CONFIG, 0x10),
        system_frames::tail_limit(&PROFILE_STANDARD_CONFIG, 0x01),
        system_frames::tail_limit(&PROFILE_IPC_CONFIG, 0x10),
    ];
    out.push(system_frames::encode(&PROFILE_STANDARD_CONFIG, &mut buf, &hb, &vec![0u8; 1], 0, 0, 0));
    out.push(system_frames::encode(&PROFILE_SENSOR_CONFIG, &mut buf, &ping, &vec![0u8; 1], 0, 0, 0));
    out.push(system_frames::encode(&PROFILE_STANDARD_CONFIG, &mut buf, &ping, &vec![0u8; 241], 0, 0, 0));
    out.push(system_frames::encode(&PROFILE_BULK_CONFIG, &mut buf, &ping, &vec![0u8; 1025], 0, 0, 0));
    out.push(system_frames::encode(&PROFILE_STANDARD_CONFIG, &mut buf, &ping, &vec![0u8; 240], 0, 0, 0));
    out.push(system_frames::encode(&PROFILE_SENSOR_CONFIG, &mut buf, &ping, &[], 0, 0, 0));
    let text: Vec<String> = out.iter().map(|n| n.to_string()).collect();
    println!("R {}", text.join(" "));
}
""", encoding="utf-8")
    run = subprocess.run([cargo, "run", "--quiet", "--manifest-path", str(crate / "Cargo.toml")],
                         capture_output=True, text=True, timeout=1500,
                         env=dict(os.environ, CARGO_TARGET_DIR=str(tmp_path / "target")))
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.strip() == REFUSALS, run.stdout


def test_csharp_runtime_encode_refusals(tmp_path):
    dotnet = shutil.which("dotnet")
    if dotnet is None:
        pytest.skip("dotnet not installed")
    fw = (BOILERPLATE / "csharp" / "Framework").as_posix()
    proj = tmp_path / "refuse"
    proj.mkdir()
    (proj / "refuse.csproj").write_text(f"""<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>net10.0</TargetFramework>
    <Nullable>enable</Nullable>
    <ImplicitUsings>disable</ImplicitUsings>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
    <AllowUnsafeBlocks>true</AllowUnsafeBlocks>
  </PropertyGroup>
  <ItemGroup>
    <Compile Include="{fw}/Types/**/*.cs;{fw}/Framing/**/*.cs;{fw}/Profiles/**/*.cs;{fw}/SfSystem/**/*.cs" />
  </ItemGroup>
</Project>
""", encoding="utf-8")
    (proj / "Program.cs").write_text("""using System;
using StructFrame;
using StructFrame.Framing;
using StructFrame.Profiles;
using Sf = StructFrame.SfSystem;

static int Enc(ProfileConfig cfg, IStructFrameMessage msg, int n)
{
    try { return SystemFrames.Encode(cfg, msg, new byte[n], 0, 0, 0).Length; }
    catch (ArgumentException) { return 0; }
}
var ping = new Sf.Ping();
var hb = new Sf.Heartbeat();
Console.WriteLine(string.Join(" ", "R",
    SystemFrames.TailLimit(Profiles.Standard, 0x10), SystemFrames.TailLimit(Profiles.Bulk, 0x10),
    SystemFrames.TailLimit(Profiles.Standard, 0x01), SystemFrames.TailLimit(Profiles.IPC, 0x10),
    Enc(Profiles.Standard, hb, 1), Enc(Profiles.Sensor, ping, 1), Enc(Profiles.Standard, ping, 241),
    Enc(Profiles.Bulk, ping, 1025), Enc(Profiles.Standard, ping, 240), Enc(Profiles.Sensor, ping, 0)));
""", encoding="utf-8")
    run = subprocess.run([dotnet, "run", "--project", str(proj / "refuse.csproj")],
                         capture_output=True, text=True, timeout=1500)
    subprocess.run([dotnet, "build-server", "shutdown"], capture_output=True, timeout=120)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.strip() == REFUSALS, run.stdout
