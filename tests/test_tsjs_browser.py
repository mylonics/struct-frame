#!/usr/bin/env python3
"""The TypeScript/JavaScript runtime and generated code work without Node.js.

Messages and frames live in the runtime's ``Buffer`` (``bytes.ts``): Node's own ``Buffer``
under Node, and ``ByteBuffer``, a ``Uint8Array`` built on ``DataView``/``TextEncoder``,
where there is none (browsers, workers). These tests

* type-check the runtime, generated packages and the SDK core without ``@types/node``,
* run the generated round-trip programs with the global ``Buffer`` deleted, and
* compare ``ByteBuffer`` with Node's ``Buffer`` operation by operation (values and errors).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from test_utils import REPO_ROOT, find_typescript, run_generator

SCHEMAS = [
    REPO_ROOT / "tests" / "proto" / "test_messages.sf",
    REPO_ROOT / "tests" / "proto" / "extended_messages.sf",
    REPO_ROOT / "tests" / "proto" / "envelope_messages.sf",
    REPO_ROOT / "examples" / "package_ids" / "fleet.sf",
]
JS_RUNTIME = REPO_ROOT / "src" / "struct_frame" / "boilerplate" / "js"

# Deletes the global before anything loads, as in a browser; fails if anything brings it back.
NO_BUFFER_PRELOAD = """\
'use strict';
delete globalThis.Buffer;
if (typeof Buffer !== 'undefined') throw new Error('could not remove the global Buffer');
process.on('exit', (code) => {
  if (code === 0 && typeof globalThis.Buffer !== 'undefined') {
    console.error('something defined a global Buffer');
    process.exitCode = 1;
  }
});
"""


def _required(lang: str) -> bool:
    return lang in {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",")}


def _node(lang: str) -> str:
    node = shutil.which("node")
    if node is None:
        if _required(lang):
            pytest.fail(f"{lang} required (SF_REQUIRE_LANGS) but node is not installed")
        pytest.skip("node not installed")
    return node


def _typescript() -> tuple[Path, Path]:
    found = find_typescript()
    if found is None:
        if _required("ts"):
            pytest.fail("ts required (SF_REQUIRE_LANGS) but TypeScript is not installed (npm ci)")
        pytest.skip("TypeScript toolchain not installed (npm ci)")
    return found


@pytest.fixture(scope="module")
def generated(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("browser")
    for schema in SCHEMAS:
        r = run_generator(schema, "--lang", "ts,js", "--out", str(out), "--generate-tests", "--force")
        assert r.returncode == 0, r.stdout + r.stderr
    return out


def _packages(directory: Path, suffix: str) -> list[Path]:
    return sorted(p for p in directory.glob(f"*.structframe{suffix}"))


# --- types --------------------------------------------------------------------------------------

@pytest.mark.parametrize("lib", ["dom", "webworker"])
def test_type_checks_without_node_types(generated, lib):
    """Everything a browser app imports: the runtime index, every generated package and the
    SDK with its WebSocket transport (the TCP, UDP and serial transports need Node)."""
    _node("ts")
    tsc, _types = _typescript()
    ts = generated / "ts"
    lines = ["export * from './index';"]
    for i, pkg in enumerate(_packages(ts, ".ts")):
        lines.append(f"export * as pkg{i} from './{pkg.name[:-3]}';")
    lines.append("export { StructFrameSdk } from './struct-frame-sdk/struct-frame-sdk';")
    lines.append("export { WebSocketTransport } from './struct-frame-sdk/websocket-transport';")
    (ts / "browser_entry.ts").write_text("\n".join(lines) + "\n", encoding="utf-8")
    config = ts / f"tsconfig.{lib}.json"
    config.write_text(json.dumps({
        "compilerOptions": {
            "strict": True, "target": "es2020", "module": "es2020", "moduleResolution": "bundler",
            "lib": ["es2020", lib], "types": [], "typeRoots": [], "noEmit": True,
        },
        "files": ["browser_entry.ts"],
    }), encoding="utf-8")
    r = subprocess.run([str(tsc), "-p", str(config)], capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr


# --- round trips with no global Buffer -----------------------------------------------------------

def _run_round_trips(node: str, directory: Path, tmp_path: Path):
    preload = tmp_path / "no_buffer.js"
    preload.write_text(NO_BUFFER_PRELOAD, encoding="utf-8")
    programs = sorted(directory.glob("test_roundtrip_*.js"))
    assert programs, f"no round-trip programs in {directory}"
    for program in programs:
        r = subprocess.run([node, "--require", str(preload), str(program)], capture_output=True, text=True,
                           timeout=300, cwd=directory)
        assert r.returncode == 0, f"{program.name}:\n{r.stdout}{r.stderr}"


def test_javascript_round_trips_without_a_global_buffer(generated, tmp_path):
    node = _node("js")
    _run_round_trips(node, generated / "js", tmp_path)


def test_typescript_round_trips_without_a_global_buffer(generated, tmp_path):
    node = _node("ts")
    tsc, types = _typescript()
    ts = generated / "ts"
    dist = tmp_path / "dist"
    sources = [str(p) for p in sorted(ts.glob("test_roundtrip_*.ts"))]
    # The round-trip programs read process.argv, so they compile with Node's types; the
    # runtime they import is the same either way.
    r = subprocess.run(
        [str(tsc), "--target", "es2020", "--module", "commonjs", "--esModuleInterop", "--skipLibCheck",
         "--types", "node", "--typeRoots", str(types), "--outDir", str(dist), *sources],
        capture_output=True, text=True, timeout=600)
    assert r.returncode == 0, r.stdout + r.stderr
    _run_round_trips(node, dist, tmp_path)


# --- ByteBuffer against Node's Buffer --------------------------------------------------------------

BYTEBUFFER_CHECK = r"""
'use strict';
const { ByteBuffer, ByteBufferStatics } = require(process.argv[2]);
const N = Buffer;              // Node's
const B = ByteBufferStatics;   // the fallback
let checks = 0;

function outcome(fn) {
  try {
    const v = fn();
    if (typeof v === 'bigint') return 'big:' + v.toString();
    if (v instanceof Uint8Array) return 'bytes:' + Array.from(v).join(',');
    if (typeof v === 'number' && Number.isNaN(v)) return 'NaN';
    if (Object.is(v, -0)) return '-0';
    return JSON.stringify(v);
  } catch (e) {
    return 'throws ' + e.constructor.name;
  }
}

function same(what, fnNode, fnByte) {
  const a = outcome(fnNode), b = outcome(fnByte);
  checks++;
  if (a !== b) { console.error(`${what}: Node ${a}, ByteBuffer ${b}`); process.exit(1); }
}

function pair(bytes) { return [N.from(bytes), B.from(bytes)]; }

const sample = [0x00, 0x01, 0x7f, 0x80, 0xff, 0xfe, 0x12, 0x34, 0x56, 0x78, 0x9a, 0xbc, 0xde, 0xf0, 0x80, 0x3f, 0x00, 0x00, 0xc0, 0x7f];
const reads = ['readUInt8', 'readInt8', 'readUInt16LE', 'readInt16LE', 'readUInt32LE', 'readInt32LE',
               'readFloatLE', 'readDoubleLE', 'readBigUInt64LE', 'readBigInt64LE'];
for (const m of reads) {
  for (let off = -1; off <= sample.length; off++) {
    const [n, b] = pair(sample);
    same(`${m}(${off})`, () => n[m](off), () => b[m](off));
  }
  const [n, b] = pair(sample);
  same(`${m}()`, () => n[m](), () => b[m]());
}

const writes = [
  ['writeUInt8', [0, 1, 255, 256, -1, 1.5]], ['writeInt8', [0, -128, 127, 128, -129]],
  ['writeUInt16LE', [0, 65535, 65536, -1, 0x1234]], ['writeInt16LE', [-32768, 32767, 32768, -32769]],
  ['writeUInt32LE', [0, 0xffffffff, 0x100000000, -1, 0x12345678]],
  ['writeInt32LE', [-0x80000000, 0x7fffffff, 0x80000000, -0x80000001]],
  ['writeFloatLE', [0, -0, 1.5, 3.4e38, 1e39, NaN, Infinity, -Infinity, 1e-45]],
  ['writeDoubleLE', [0, -0, Math.PI, Number.MAX_VALUE, NaN, -Infinity]],
  ['writeBigUInt64LE', [0n, 1n, (1n << 64n) - 1n, 1n << 64n, -1n]],
  ['writeBigInt64LE', [-(1n << 63n), (1n << 63n) - 1n, 1n << 63n, -(1n << 63n) - 1n]],
];
for (const [m, values] of writes) {
  for (const v of values) {
    for (const off of [0, 3, 12, 13, 16, 19, 20, -1]) {
      const [n, b] = pair(new Array(20).fill(0xaa));
      same(`${m}(${v}, ${off}) result`, () => n[m](v, off), () => b[m](v, off));
      same(`${m}(${v}, ${off}) bytes`, () => n, () => b);
    }
  }
}
same('writeBigUInt64LE(number)', () => N.alloc(8).writeBigUInt64LE(1), () => B.alloc(8).writeBigUInt64LE(1));

// Text: ASCII, multi-byte, 4-byte, BOM, lone surrogates; truncation never splits a character.
const texts = ['', 'abc', 'héllo', '€€', '😀x', '﻿bom', 'a\ud800b', '\udc00', 'x'.repeat(40)];
for (const t of texts) {
  for (const len of [0, 1, 2, 3, 4, 5, 7, 16]) {
    for (const off of [0, 2]) {
      const [n, b] = pair(new Array(16).fill(0));
      same(`write(${JSON.stringify(t)}, ${off}, ${len})`, () => n.write(t, off, len, 'utf8'), () => b.write(t, off, len, 'utf8'));
      same(`write(${JSON.stringify(t)}, ${off}, ${len}) bytes`, () => n, () => b);
      same(`toString after write`, () => n.toString('utf8'), () => b.toString('utf8'));
    }
  }
  same(`byteLength(${JSON.stringify(t)})`, () => N.byteLength(t), () => B.byteLength(t));
  same(`from(${JSON.stringify(t)})`, () => N.from(t), () => B.from(t));
  same(`from(${JSON.stringify(t)}).toString('hex')`, () => N.from(t).toString('hex'), () => B.from(t).toString('hex'));
}
const invalid = [[0xff], [0xc3], [0xe2, 0x82], [0xed, 0xa0, 0x80], [0xf0, 0x9f, 0x98], [0x61, 0x00, 0x62], [0xef, 0xbb, 0xbf, 0x61]];
for (const bytes of invalid) {
  const [n, b] = pair(bytes);
  same(`toString(${bytes})`, () => n.toString('utf8'), () => b.toString('utf8'));
  same(`toString(${bytes}, 1)`, () => n.toString('utf8', 1), () => b.toString('utf8', 1));
}
same('from(hex)', () => N.from('00ff10Ab', 'hex'), () => B.from('00ff10Ab', 'hex'));
same('from(bad hex)', () => N.from('0g11', 'hex'), () => B.from('0g11', 'hex'));

// Copies, views and comparisons.
for (const [ts, ss, se] of [[0, 0, 4], [2, 1, 3], [5, 0, 10], [0, 3, 2], [7, 0, 4], [0, 0, 99], [-1, 0, 1], [0, -1, 1]]) {
  const [n, b] = pair([1, 2, 3, 4, 5, 6]);
  const [tn, tb] = pair(new Array(6).fill(9));
  same(`copy(${ts}, ${ss}, ${se})`, () => n.copy(tn, ts, ss, se), () => b.copy(tb, ts, ss, se));
  same(`copy(${ts}, ${ss}, ${se}) target`, () => tn, () => tb);
}
{
  const [n, b] = pair([1, 2, 3, 4, 5, 6]);
  same('overlapping copy', () => { n.copy(n, 2, 0, 4); return n; }, () => { b.copy(b, 2, 0, 4); return b; });
  same('copy into Uint8Array', () => { const t = new Uint8Array(3); n.copy(t); return t; },
       () => { const t = new Uint8Array(3); b.copy(t); return t; });
}
{
  const [n, b] = pair([1, 2, 3, 4]);
  n.slice(1, 3)[0] = 99; b.slice(1, 3)[0] = 99;
  same('slice is a view', () => n, () => b);
  n.subarray(2).fill(7); b.subarray(2).fill(7);
  same('subarray is a view', () => n, () => b);
  same('equals', () => n.equals(N.from([1, 99, 7, 7])), () => b.equals(B.from([1, 99, 7, 7])));
  same('not equals', () => n.equals(N.from([1, 99, 7])), () => b.equals(B.from([1, 99, 7])));
  same('equals Uint8Array', () => n.equals(new Uint8Array([1, 99, 7, 7])), () => b.equals(new Uint8Array([1, 99, 7, 7])));
}
same('from(array) wraps', () => N.from([256, -1, 1.7, 300]), () => B.from([256, -1, 1.7, 300]));
same('alloc', () => N.alloc(5), () => B.alloc(5));
same('concat', () => N.concat([N.from([1, 2]), new Uint8Array([3])]), () => B.concat([B.from([1, 2]), new Uint8Array([3])]));
same('concat total', () => N.concat([N.from([1, 2]), N.from([3, 4])], 3), () => B.concat([B.from([1, 2]), B.from([3, 4])], 3));
{
  const ab = new ArrayBuffer(8);
  const n = N.from(ab, 2, 4), b = B.from(ab, 2, 4);
  n[0] = 5; b[1] = 6;
  same('from(ArrayBuffer) shares memory', () => new Uint8Array(ab), () => new Uint8Array(ab));
  same('from(ArrayBuffer) length', () => n.length, () => b.length);
}
same('isBuffer', () => [N.isBuffer(N.alloc(1)), N.isBuffer(new Uint8Array(1)), N.isBuffer(null)],
     () => [B.isBuffer(B.alloc(1)), B.isBuffer(new Uint8Array(1)), B.isBuffer(null)]);
if (!(B.alloc(2) instanceof ByteBuffer) || !(B.alloc(4).subarray(1) instanceof ByteBuffer)) {
  console.error('views must stay ByteBuffers'); process.exit(1);
}
console.log(checks);
"""


def test_bytebuffer_matches_node_buffer(tmp_path):
    node = _node("js")
    script = tmp_path / "check_bytebuffer.js"
    script.write_text(BYTEBUFFER_CHECK, encoding="utf-8")
    r = subprocess.run([node, str(script), str(JS_RUNTIME / "bytes.js")], capture_output=True, text=True,
                       timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert int(r.stdout) > 1000


def test_node_keeps_its_own_buffer():
    """Under Node the runtime's Buffer is Node's (fast, and what Node APIs expect)."""
    node = _node("js")
    code = ("const b = require(process.argv[1]);"
            "if (b.Buffer !== Buffer) process.exit(1);"
            "if (!Buffer.isBuffer(b.Buffer.alloc(1))) process.exit(2);")
    r = subprocess.run([node, "-e", code, str(JS_RUNTIME / "bytes.js")], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
