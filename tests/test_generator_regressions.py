#!/usr/bin/env python3
"""Regression tests for generator front-end bugs found in the Oct 2026 review.

Every test here asserts the *correct* behaviour. Tests covering bugs that are
still open are expected to FAIL until the bug is fixed; a failure is the
signal that the bug is still present. Where several fixes are acceptable
(e.g. "reject at generate time" vs "reject at write time") the test accepts
any of them. Each docstring names the review item it pins down (see
``memory/project-full-review-oct2026.md`` / the review plan, section numbers
B*, G*, R*, T*).

Run with ``pytest tests/test_generator_regressions.py``.
"""
from __future__ import annotations

import json
import os
import shutil
import re
import subprocess
import sys
from pathlib import Path

import pytest

from test_utils import REPO_ROOT, SRC_DIR, load_generated_module, read_package_header, run_generator


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def write(tmp: Path, name: str, text: str) -> Path:
    path = tmp / name
    path.write_text(text, encoding="utf-8")
    return path


def gen(tmp: Path, main: Path, *flags: str) -> subprocess.CompletedProcess:
    return run_generator(main, *flags)


def validate(main: Path, *flags: str) -> subprocess.CompletedProcess:
    return run_generator(main, "--validate", *flags)


def out(r: subprocess.CompletedProcess) -> str:
    return (r.stdout or "") + "\n" + (r.stderr or "")


def no_traceback(r: subprocess.CompletedProcess) -> bool:
    return "Traceback" not in out(r)


def read_all(directory: Path, pattern: str) -> str:
    return "\n".join(p.read_text(encoding="utf-8", errors="replace")
                     for p in sorted(directory.rglob(pattern)))


# ---------------------------------------------------------------------------
# #2  parse failures must not exit 0
# ---------------------------------------------------------------------------

def test_missing_schema_file_fails(tmp_path):
    r = gen(tmp_path, tmp_path / "does_not_exist.sf",
            "--build_py", "--py_path", str(tmp_path / "o"))
    assert r.returncode != 0, out(r)
    assert "successfully completed" not in out(r).lower()
    assert not (tmp_path / "o").exists(), "boilerplate written despite failure"


def test_syntax_error_fails(tmp_path):
    sf = write(tmp_path, "bad.sf",
               "package bad;\nmessage A @1 {\n  uint8 x\n}\n")
    r = gen(tmp_path, sf, "--build_py", "--py_path", str(tmp_path / "o"))
    assert r.returncode != 0, out(r)
    assert "successfully completed" not in out(r).lower()


@pytest.mark.parametrize("body,label", [
    ("""\
message A @1 {
  uint8 x;
}

message A @2 {
  uint8 y;
}
""", "duplicate message"),
    ("""\
message A @1 {
  uint8 x;
  uint16 x;
}
""",
     "duplicate field"),
    ("""\
enum E {
  A = 0;
}

enum E {
  B = 0;
}

message M @1 {
  uint8 x;
}
""", "duplicate enum"),
    ("""\
message M @1 {
  uint8 x;
  oneof o {
    uint8 a;
  }
  oneof o {
    uint8 b;
  }
}
""", "duplicate oneof"),
])
def test_redeclarations_are_validation_errors(tmp_path, body, label):
    sf = write(tmp_path, "dup.sf", "package dup;\n" + body)
    r = validate(sf)
    assert r.returncode != 0, f"{label}: {out(r)}"
    assert "validation successful" not in out(r).lower()


# ---------------------------------------------------------------------------
# #3  message ids that do not fit the wire id byte
# ---------------------------------------------------------------------------

def test_msgid_above_255_never_silently_truncated(tmp_path):
    """Accept either: rejected at generate time, or rejected when encoding with
    a profile that only has a 1-byte message id."""
    sf = write(tmp_path, "big.sf",
               """\
package big;

message M @300 {
  uint8 x;
}
""")
    o = tmp_path / "py"
    r = gen(tmp_path, sf, "--build_py", "--py_path", str(o))
    if r.returncode != 0:
        return  # rejected at generate time: fine
    mod = load_generated_module(o / "structframe" / "big.py", "big_msgid")
    frames = load_generated_module(o / "structframe" / "frame_profiles.py", "big_frame_profiles")
    msg = mod.M()
    try:
        frame = frames.encode_message(frames.PROFILE_STANDARD_CONFIG, msg)
    except (ValueError, OverflowError):
        return  # rejected at write time: fine
    # Standard frame: [0x90][0x71][LEN][MSG_ID][payload][CRC1][CRC2]
    assert frame[3] != 300 & 0xFF, "msgid 300 was silently truncated to 44 on the wire"


# ---------------------------------------------------------------------------
# #4  reserved words
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("word", ["class", "self", "fn", "delete", "def", "None"])
def test_reserved_word_field_is_rejected_or_escaped_in_python(tmp_path, word):
    sf = write(tmp_path, "kw.sf",
               f"""\
package kw;

message M @1 {{
  uint8 {word};
}}
""")
    o = tmp_path / "py"
    r = gen(tmp_path, sf, "--build_py", "--py_path", str(o))
    if r.returncode != 0:
        assert no_traceback(r)
        return
    src = (o / "structframe" / "kw.py").read_text(encoding="utf-8")
    compile(src, "kw.py", "exec")  # must at least be valid Python


def test_reserved_word_rejected_for_c_family(tmp_path):
    """A C header with a member called ``class`` cannot be included from C++."""
    sf = write(tmp_path, "kw.sf",
               """\
package kw;

message M @1 {
  uint8 class;
}
""")
    r = gen(tmp_path, sf, "--build_c", "--c_path", str(tmp_path / "c"))
    if r.returncode != 0:
        return
    hdr = read_all(tmp_path / "c", "kw.structframe.h")
    assert not re.search(r"\buint8_t\s+class\s*;", hdr), \
        "C header declares a member named 'class' (breaks C++ includers)"


def test_validate_runs_name_validation_without_build_flags(tmp_path):
    """--validate must report the same name collisions generation would."""
    sf = write(tmp_path, "col.sf",
               """\
package col;

message M @1 {
  uint8 fooBar;
  uint8 foo_bar;
}
""")
    gen_r = gen(tmp_path, sf, "--build_csharp", "--csharp_path", str(tmp_path / "cs"), "--force")
    assert gen_r.returncode != 0, "premise: C# generation rejects this schema"
    assert validate(sf).returncode != 0, \
        "--validate without --build_* accepted a schema that generation rejects"


# ---------------------------------------------------------------------------
# #5  enums
# ---------------------------------------------------------------------------

def test_enum_value_out_of_storage_range_rejected(tmp_path):
    sf = write(tmp_path, "en.sf",
               """\
package en;

enum E {
  A = 0;
  C = 300;
}

message M @1 {
  E e;
}
""")
    assert validate(sf).returncode != 0


def test_negative_enum_value_rejected(tmp_path):
    sf = write(tmp_path, "en.sf",
               """\
package en;

enum E {
  A = 0;
  D = -5;
}

message M @1 {
  E e;
}
""")
    assert validate(sf).returncode != 0


def test_duplicate_enum_values_rejected(tmp_path):
    sf = write(tmp_path, "en.sf",
               """\
package en;

enum E {
  A = 0;
  B = 0;
}

message M @1 {
  E e;
}
""")
    assert validate(sf).returncode != 0


# ---------------------------------------------------------------------------
# crashes -> clean errors
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("decl,label", [
    ("float f = 1e40;", "float32 overflow default"),
    ("E e = Big;", "enum default outside 0..255"),
])
def test_bad_defaults_give_clean_error_not_traceback(tmp_path, decl, label):
    sf = write(tmp_path, "d.sf",
               "package d;\nenum E { Zero = 0; Big = 300; }\n"
               f"message M @1 {{ {decl} }}\n")
    r = validate(sf)
    assert no_traceback(r), f"{label}: {out(r)}"
    assert r.returncode != 0, label


@pytest.mark.parametrize("opt", ['"5"', "1.5"])
def test_non_integer_msgid_is_clean_error(tmp_path, opt):
    sf = write(tmp_path, "d.sf", f"package d;\nmessage M @{opt} {{ uint8 x; }}\n")
    r = validate(sf)
    assert no_traceback(r), out(r)
    assert r.returncode != 0, out(r)


def test_non_integer_pkgid_is_clean_error(tmp_path):
    sf = write(tmp_path, "d.sf",
               """\
package d @"5";

message M @1 {
  uint8 x;
}
""")
    r = validate(sf)
    assert no_traceback(r), out(r)
    assert r.returncode != 0


def test_msgid_redefinition_rejected(tmp_path):
    sf = write(tmp_path, "d.sf",
               """\
package d;

message M @0 @7 {
  uint8 x;
}
""")
    assert validate(sf).returncode != 0


# ---------------------------------------------------------------------------
# B7  unknown attributes (a typo is an error, not a silently ignored option)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("decl, name", [
    ("uint8 x [flaten];", "flaten"),
    ("vector<uint8, 4> x [max_sise = 4];", "max_sise"),
])
def test_unknown_field_attribute_is_an_error(tmp_path, decl, name):
    sf = write(tmp_path, "o.sf", f"package o;\nmessage M @1 {{ {decl} }}\n")
    r = validate(sf)
    assert r.returncode != 0, r.stderr
    assert f"unknown attribute '{name}'" in r.stderr and "o.sf" in r.stderr, r.stderr


def test_unknown_message_attribute_is_an_error(tmp_path):
    sf = write(tmp_path, "o.sf", """\
package o;

message M @1 [varible] {
  uint8 x;
}
""")
    r = validate(sf)
    assert r.returncode != 0, r.stderr
    assert "unknown attribute 'varible'" in r.stderr and "did you mean 'variable'" in r.stderr, r.stderr


# ---------------------------------------------------------------------------
# #1 / #6  cross-package type resolution
# ---------------------------------------------------------------------------

def _two_pkg_with_clashing_inner(tmp: Path) -> Path:
    write(tmp, "b3.sf",
          """\
package pb @2;

struct Inner {
  uint64 a;
  uint64 b;
}

message Outer @1 {
  Inner x;
}
""")
    return write(tmp, "a3.sf",
                 """\
package pa @1;

import "b3.sf";

struct Inner {
  uint8 z;
}

message Use @1 {
  pb.Outer o;
}
""")


def test_imported_type_resolves_in_owning_package(tmp_path):
    a = _two_pkg_with_clashing_inner(tmp_path)
    o = tmp_path / "c"
    r = gen(tmp_path, a, "--build_c", "--c_path", str(o))
    assert r.returncode == 0, out(r)
    pb = read_package_header(o / "pb.structframe.h")
    m = re.search(r"#define\s+PB_OUTER_MAX_SIZE\s+(\d+)", pb)
    assert m, "PB_OUTER_MAX_SIZE missing"
    assert m.group(1) == "16", f"pb.Outer sized {m.group(1)}: Inner resolved in the wrong package"
    assert "PaInner x" not in pb


def test_ambiguous_unqualified_type_is_rejected(tmp_path):
    write(tmp_path, "pa.sf", """\
package pa @1;

struct Pos {
  uint8 x;
}
""")
    write(tmp_path, "pb.sf",
          """\
package pb @2;

struct Pos {
  uint32 x;
  uint32 y;
}
""")
    main = write(tmp_path, "main.sf",
                 """\
package main @3;

import "pa.sf";
import "pb.sf";

message M @1 {
  Pos p;
}
""")
    assert validate(main).returncode != 0, "ambiguous 'Pos' silently resolved"


def test_type_from_non_imported_package_is_rejected(tmp_path):
    write(tmp_path, "pb.sf", """\
package pb @2;

struct B {
  uint8 x;
}
""")
    write(tmp_path, "pc.sf", """\
package pc @4;

struct C {
  uint8 y;
}
""")
    main = write(tmp_path, "top.sf",
                 """\
package top @5;

import "pb.sf";

message T @1 {
  C c;
}
""")
    # pc.sf is only loaded if something imports it
    write(tmp_path, "pb.sf",
          """\
package pb @2;

import "pc.sf";

message B @1 {
  uint8 x;
}
""")
    assert validate(main).returncode != 0, "'C' resolved through a transitive, un-imported package"


# ---------------------------------------------------------------------------
# #8  discriminators and cross-package id collisions (the repo TODO item)
# ---------------------------------------------------------------------------

def test_cross_package_effective_id_collision_rejected(tmp_path):
    write(tmp_path, "pb.sf", """\
package pb;

message Y @5 {
  uint8 y;
}
""")
    main = write(tmp_path, "pa.sf",
                 """\
package pa @1;

import "pb.sf";

message X @5 {
  uint8 x;
}
""")
    r = validate(main)
    assert r.returncode != 0, "pa.X and (inherited-pkgid) pb.Y both have id 0x0105"


def test_duplicate_msgid_discriminator_values_rejected(tmp_path):
    sf = write(tmp_path, "d.sf",
               """\
package d;

message Foo @3 {
  uint8 v;
}

message Holder @4 {
  oneof body {
    Foo x;
    Foo y;
  }
}
""")
    assert validate(sf).returncode != 0, "two variants share discriminator value 3"


# ---------------------------------------------------------------------------
# #7  msgid = 0 was once treated as "no id"; it is now reserved for system messages
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("flag,ext", [("--build_ts", "ts"), ("--build_js", "js"), ("--build_csharp", "cs")])
def test_msgid_zero_is_rejected(tmp_path, flag, ext):
    """Message id 0 carries struct-frame system messages, so no language may generate an
    application message with it (it used to be generated as a message without an id)."""
    sf = write(tmp_path, "z.sf",
               """\
package z;

message Zero @0 {
  uint8 x;
}

message One @1 {
  uint8 y;
}
""")
    o = tmp_path / "o"
    path_flag = "--csharp_path" if ext == "cs" else f"--{ext}_path"
    r = gen(tmp_path, sf, flag, path_flag, str(o))
    assert r.returncode != 0 and "SF0349" in out(r), out(r)


# ---------------------------------------------------------------------------
# misc validation gaps
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("body,label,words", [
    ("oneof v { }", "empty oneof", "has no variants"),
    ("oneof v [max_size = 4, min_size = 16] { uint8 a; uint16 b; }",
     "oneof min_size > max_size", "greater than max_size"),
    ("vector<string<4>, 2> a;", "bounded string elements", "cannot be bounded"),
])
def test_contradictory_options_rejected(tmp_path, body, label, words):
    sf = write(tmp_path, "c.sf", f"package c;\nmessage M @1 {{ {body} }}\n")
    r = validate(sf)
    assert r.returncode != 0, label
    assert words in out(r), out(r)


def test_extension_marker_in_trailing_comment_does_not_change_layout(tmp_path):
    """Prose mentioning ``Extension::`` must not move ``extensions_start``.
    The magic bytes are derived from the base layout, so they must be identical
    with and without the comment."""
    def magic(comment: str) -> list[str]:
        sub = tmp_path / ("with" if comment else "without")
        sub.mkdir()
        lines = ["package ext;", "message M @1 {",
                 f"  uint8 a;{comment}", "  uint8 b;", "  uint8 c;", "}"]
        sf = write(sub, "ext.sf", "\n".join(lines) + "\n")
        o = sub / "c"
        r = gen(sub, sf, "--build_c", "--c_path", str(o))
        assert r.returncode == 0, out(r)
        hdr = read_package_header(o / "ext.structframe.h")
        found = re.findall(r"#define\s+EXT_M_MAGIC\w*\s+(\S+)", hdr)
        assert found, "no magic defines found in generated header"
        return found

    assert magic("") == magic(" // see Extension:: docs"), \
        "'Extension::' in a trailing comment changed the wire layout"


# ---------------------------------------------------------------------------
# B10  UTF-8 schemas on any platform
# ---------------------------------------------------------------------------

def test_utf8_comments_survive_generation(tmp_path):
    sf = tmp_path / "u.sf"
    sf.write_bytes("""\
package u;

/// Temperature in °C — range ≤ 100
message M @1 {
  uint8 t;
}
""".encode("utf-8"))
    o = tmp_path / "c"
    r = gen(tmp_path, sf, "--build_c", "--c_path", str(o))
    assert r.returncode == 0, out(r)
    hdr = read_package_header(o / "u.structframe.h")
    assert "°C — range ≤ 100" in hdr, "UTF-8 comment mangled (schema read with locale encoding)"


# ---------------------------------------------------------------------------
# generation cache
# ---------------------------------------------------------------------------

def test_cache_key_includes_import_graph(tmp_path):
    write(tmp_path, "pc.sf", """\
package pc @3;

message C @1 {
  uint8 c;
}
""")
    a = write(tmp_path, "pa.sf",
              """\
package pa @1;

import "pc.sf";

message A @1 {
  uint8 x;
}
""")
    o = tmp_path / "py"
    flags = ("--build_py", "--py_path", str(o))
    assert gen(tmp_path, a, *flags).returncode == 0
    write(tmp_path, "pa.sf",
          """\
package pa @1;

message A @1 {
  uint8 x;
}
""")
    assert gen(tmp_path, a, *flags).returncode == 0
    src = (o / "structframe" / "pa.py").read_text(encoding="utf-8")
    assert "pc" not in src, "stale output: removed import still present (cache key ignores import graph)"


def test_cache_hit_regenerates_missing_outputs(tmp_path):
    sf = write(tmp_path, "c.sf", """\
package c;

message M @1 {
  uint8 x;
}
""")
    c_out, py_out = tmp_path / "c", tmp_path / "py"
    flags = ("--build_c", "--c_path", str(c_out), "--build_py", "--py_path", str(py_out))
    assert gen(tmp_path, sf, *flags).returncode == 0
    import shutil
    shutil.rmtree(py_out)
    assert gen(tmp_path, sf, *flags).returncode == 0
    assert (py_out / "structframe" / "c.py").exists(), \
        "generation skipped on hash match although the Python output was deleted"


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------

def _diff(old: Path, new: Path):
    return run_generator_diff(old, new)


def run_generator_diff(old: Path, new: Path):
    import os
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run([sys.executable, str(SRC_DIR / "main.py"), "diff",
                           str(old), str(new), "--format", "json"],
                          capture_output=True, text=True, env=env)


def test_diff_syntax_error_is_a_parse_error_not_a_diff(tmp_path):
    good = write(tmp_path, "v1.sf", """\
package d;

message M @1 {
  uint8 a;
}
""")
    bad = write(tmp_path, "v2.sf", "package d;\nmessage M @1 { uint8 a }\n")
    r = _diff(good, bad)
    assert r.returncode == 2, f"expected parse-error exit 2, got {r.returncode}:\n{out(r)}"


TRIMMED = """package d;
struct Small {{ uint8 a; }}
struct Big {{ uint8 a; uint64 b; }}
message M @1 [variable] {{
  uint8 tag;
  oneof v{opts} {{
    Small s;
    Big b;
  }}
}}
"""


def test_diff_raising_trimmed_oneof_min_size_is_breaking(tmp_path):
    old = write(tmp_path, "v1.sf", TRIMMED.format(opts=""))
    new = write(tmp_path, "v2.sf", TRIMMED.format(opts=" [min_size = 16]"))
    r = _diff(old, new)
    if r.returncode == 2:
        pytest.skip("premise broken: schema does not parse")
    assert r.returncode == 1, \
        "min_size raised on a trimmed oneof: receivers now reject short payloads, but diff says compatible"


def test_diff_enum_moved_between_scopes_is_not_breaking(tmp_path):
    old = write(tmp_path, "v1.sf",
                """\
package d;

message M @1 {
  enum K {
    A = 0;
    B = 1;
  }
  K k;
}
""")
    new = write(tmp_path, "v2.sf",
                """\
package d;

enum K {
  A = 0;
  B = 1;
}

message M @1 {
  K k;
}
""")
    r = _diff(old, new)
    assert r.returncode == 0, f"wire-identical scope move reported breaking:\n{out(r)}"


# ---------------------------------------------------------------------------
# GraphQL (no graphql-core dependency: structural reference check)
# ---------------------------------------------------------------------------

GQL_SCALARS = {"Int", "Float", "String", "Boolean", "ID"}


def _gql_defined_and_used(text: str):
    text = re.sub(r'""".*?"""', "", text, flags=re.S)
    text = re.sub(r'"[^"\n]*"', "", text)
    text = re.sub(r"#[^\n]*", "", text)
    defined = set(re.findall(r"^\s*(?:type|enum|input|scalar|union|interface)\s+(\w+)", text, re.M))
    used = set()
    for body in re.findall(r"^\s*type\s+\w+[^{]*\{(.*?)^\}", text, re.M | re.S):
        used |= set(re.findall(r":\s*\[?\s*(\w+)", body))
    return defined, used


GQL_SCHEMA_A = ("""\
package ga @1;

enum Mode {
  Idle = 0;
  Run = 1;
}

struct Stamp {
  uint32 secs;
  int64 ns;
}
""")
GQL_SCHEMA_B = ("""\
package gb @2;

import "ga.sf";

message Event @1 {
  enum Kind {
    K0 = 0;
    K1 = 1;
  }
  Stamp when;
  Mode mode;
  Kind kind;
  uint64 id;
}
""")


def _gql(tmp: Path) -> Path:
    write(tmp, "ga.sf", GQL_SCHEMA_A)
    b = write(tmp, "gb.sf", GQL_SCHEMA_B)
    o = tmp / "gql"
    r = gen(tmp, b, "--build_gql", "--gql_path", str(o))
    assert r.returncode == 0, out(r)
    return o


def test_graphql_per_package_references_resolve_across_files(tmp_path):
    o = _gql(tmp_path)
    defined, used = set(), set()
    for f in o.glob("*.graphql"):
        if f.name == "schema.graphql":
            continue
        d, u = _gql_defined_and_used(f.read_text(encoding="utf-8"))
        defined |= d
        used |= u
    missing = used - defined - GQL_SCALARS
    assert not missing, f"undefined GraphQL types referenced: {sorted(missing)}"


def test_graphql_stitched_schema_is_self_contained(tmp_path):
    o = _gql(tmp_path)
    defined, used = _gql_defined_and_used((o / "schema.graphql").read_text(encoding="utf-8"))
    missing = used - defined - GQL_SCALARS
    assert not missing, f"stitched schema references undefined types: {sorted(missing)}"


def test_graphql_query_fields_unique(tmp_path):
    write(tmp_path, "ga.sf", """\
package ga @1;

message Ping @1 {
  uint8 x;
}
""")
    b = write(tmp_path, "gb.sf",
              """\
package gb @2;

import "ga.sf";

message Ping @1 {
  uint8 y;
}
""")
    o = tmp_path / "gql"
    assert gen(tmp_path, b, "--build_gql", "--gql_path", str(o)).returncode == 0
    text = (o / "schema.graphql").read_text(encoding="utf-8")
    q = re.search(r"type Query \{(.*?)\}", text, re.S).group(1)
    names = [l.split(":")[0].strip() for l in q.strip().splitlines() if l.strip()]
    assert len(names) == len(set(names)), f"duplicate Query fields: {names}"


def test_graphql_wide_integers_do_not_use_32bit_int(tmp_path):
    """GraphQL Int is signed 32-bit; uint32/int64/uint64 values overflow it."""
    o = _gql(tmp_path)
    text = (o / "ga.graphql").read_text(encoding="utf-8")
    for fld in ("secs", "ns"):
        m = re.search(rf"^\s*{fld}:\s*(\w+)", text, re.M)
        assert m and m.group(1) != "Int", f"field {fld} maps to 32-bit Int"


# ---------------------------------------------------------------------------
# examples must stay valid
# ---------------------------------------------------------------------------

EXAMPLE_SFS = sorted((REPO_ROOT / "examples").rglob("*.sf"))


@pytest.mark.parametrize("sf", EXAMPLE_SFS, ids=lambda p: p.relative_to(REPO_ROOT / "examples").as_posix())
def test_example_schemas_validate(sf):
    r = validate(sf)
    assert r.returncode == 0, out(r)


# ---------------------------------------------------------------------------
# runtime / tooling drift
# ---------------------------------------------------------------------------

def test_js_sdk_twin_has_everything_ts_sdk_has():
    base = SRC_DIR / "struct_frame" / "boilerplate"
    ts = (base / "ts" / "struct-frame-sdk" / "struct-frame-sdk.ts").read_text(encoding="utf-8")
    js = (base / "js" / "struct-frame-sdk" / "struct-frame-sdk.js").read_text(encoding="utf-8")
    members = set(re.findall(r"^\s{2}(?:public\s+|async\s+)?([a-zA-Z_]\w*)\s*\(", ts, re.M))
    members -= {"constructor", "if", "for", "while", "switch", "catch", "function"}
    missing = sorted(m for m in members if not re.search(rf"\b{m}\b", js))
    assert not missing, f"compiled JS SDK lacks members present in the TS SDK: {missing}"
    assert js.count("onError") >= ts.count("onError") // 2, "JS SDK is missing onError support"


def test_cpp_sdk_asio_is_not_a_git_symlink():
    """A git symlink becomes a 27-byte text file on Windows checkouts."""
    rel = "src/struct_frame/boilerplate/cpp/struct_frame_sdk/asio"
    try:
        r = subprocess.run(["git", "ls-files", "-s", rel], cwd=REPO_ROOT,
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("git not available")
    if r.returncode != 0:
        pytest.skip("not a git checkout")
    # An empty listing means the path is not tracked at all, which is fine: the
    # generator copies the headers from asio-repo/asio/include/asio instead.
    assert not r.stdout.startswith("120000"), f"{rel} is a symlink in git"


def test_wireshark_dissector_seeds_checksum_with_magic_bytes():
    """Every runtime appends MAGIC1/MAGIC2 to the Fletcher sum; the dissector
    must too, or real frames always show an invalid CRC."""
    lua = (REPO_ROOT / "wireshark" / "struct_frame.lua").read_text(encoding="utf-8")
    assert re.search(r"magic", lua, re.I), "dissector never references the message magic bytes"


# ---------------------------------------------------------------------------
# repo / CI hygiene (the tests that police the tests)
# ---------------------------------------------------------------------------

def _tracked():
    try:
        r = subprocess.run(["git", "ls-files"], cwd=REPO_ROOT, capture_output=True,
                           text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("git not available")
    if r.returncode != 0:
        pytest.skip("not a git checkout")
    return r.stdout.splitlines()


def test_no_binaries_or_logs_tracked():
    bad = [f for f in _tracked()
           if re.search(r"(\.exe|\.log|\.obj|\.pdb)$|(^|/)\.coverage$|_codeql_detected", f)
           and not f.startswith(("node_modules/",))]
    assert not bad, f"stray artifacts tracked by git: {bad}"


def test_workflows_do_not_run_main_less_test_files_as_scripts():
    """Running a pytest-style file as ``python file.py`` executes nothing when it
    has no ``__main__`` block (this silently disabled two coverage steps)."""
    wf_dir = REPO_ROOT / ".github" / "workflows"
    offenders = []
    for wf in wf_dir.glob("*.yml"):
        for line in wf.read_text(encoding="utf-8").splitlines():
            # A path given to pytest's --ignore=/--deselect= is excluded, not executed.
            m = re.search(r"(tests/test_\w+\.py)", re.sub(r"--(?:ignore|deselect)=\S+", "", line))
            if not m or "pytest" in line:
                continue
            # find the logical command (line may continue from previous with '\')
            text = wf.read_text(encoding="utf-8")
            idx = text.find(line)
            window = text[max(0, idx - 200): idx + len(line)]
            if "pytest" in window.split("coverage run")[-1]:
                continue
            f = REPO_ROOT / m.group(1)
            if f.exists() and "__main__" not in f.read_text(encoding="utf-8"):
                offenders.append(f"{wf.name}: {m.group(1)}")
    assert not offenders, offenders


def test_validate_tests_that_check_for_no_output_pass_build_flags():
    """A 'no files written' assertion is vacuous unless a --build_* flag is given."""
    src = (REPO_ROOT / "tests" / "test_validate_flag.py").read_text(encoding="utf-8")
    block = src.split("def test_validate_no_output_files", 1)[1].split("\ndef ", 1)[0]
    assert "--build_" in block


# ---------------------------------------------------------------------------
# docs vs CLI drift
# ---------------------------------------------------------------------------

def _argparse_flags() -> set[str]:
    import os
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    r = subprocess.run([sys.executable, str(SRC_DIR / "main.py"), "--help"],
                       capture_output=True, text=True, env=env)
    return set(re.findall(r"(--[a-z][a-z0-9_-]*[a-z0-9])", r.stdout)) - {"--help"}


def _with_snake_spellings(flags: set[str]) -> set[str]:
    """--help lists the kebab-case spelling; the historical snake_case one is still accepted."""
    return flags | {"--" + f[2:].replace("-", "_") for f in flags}


def test_cli_reference_documents_only_real_flags():
    doc = (REPO_ROOT / "docs" / "src" / "content" / "docs" / "reference" / "cli-reference.md"
           ).read_text(encoding="utf-8")
    documented = set(re.findall(r"`(--[a-z][a-z0-9_-]*)", doc))
    # flags owned by `diff`, `fmt` and `migrate` are documented in the same page
    documented -= {"--format", "--fail-on", "--write-snapshot"}
    import sys as _sys
    _sys.path.insert(0, str(SRC_DIR))
    from struct_frame.schema.cli import build_fmt_parser, build_migrate_parser
    from struct_frame.link_cli import build_link_parser
    import argparse as _argparse
    parsers = [build_fmt_parser(), build_migrate_parser()]
    link = build_link_parser()
    parsers.append(link)
    for action in link._actions:
        if isinstance(action, _argparse._SubParsersAction):
            parsers.extend(action.choices.values())
    for sub in parsers:
        documented -= {o for a in sub._actions for o in a.option_strings}
    unknown = sorted(documented - _with_snake_spellings(_argparse_flags()))
    assert not unknown, f"cli-reference.md documents flags that do not exist: {unknown}"


def test_every_cli_flag_is_documented():
    doc = (REPO_ROOT / "docs" / "src" / "content" / "docs" / "reference" / "cli-reference.md"
           ).read_text(encoding="utf-8")
    missing = sorted(f for f in _argparse_flags() if f not in doc)
    assert not missing, f"undocumented CLI flags: {missing}"


def test_name_overrides_flag_is_listed_in_help():
    assert "--name-overrides" in _argparse_flags()


def test_cpp_sdk_docs_do_not_claim_websocket_without_a_transport():
    """Every mention of WebSocket on the C++ SDK page must say it is NOT available,
    for as long as the C++ SDK has no such transport."""
    docs = (REPO_ROOT / "docs" / "src" / "content" / "docs" / "extended-features" / "cpp-sdk.md"
            ).read_text(encoding="utf-8")
    sdk = SRC_DIR / "struct_frame" / "boilerplate" / "cpp" / "struct_frame_sdk"
    has_ws = any("websocket" in p.read_text(encoding="utf-8", errors="ignore").lower()
                 for p in sdk.glob("*.hpp"))
    if has_ws:
        return
    claims = [line for line in docs.splitlines()
              if "websocket" in line.lower() and "no websocket" not in line.lower()]
    assert not claims, f"cpp-sdk.md claims WebSocket support the SDK lacks: {claims}"


def test_docs_do_not_reference_removed_cpp_namespace():
    docs_dir = REPO_ROOT / "docs" / "src" / "content" / "docs"
    hits = [str(p.relative_to(REPO_ROOT)) for p in docs_dir.rglob("*.md*")
            if "FrameParsers::" in p.read_text(encoding="utf-8")]
    assert not hits, f"docs use the removed FrameParsers:: namespace: {hits}"


def test_changelog_documents_unreleased_or_current_changes():
    """The released-version entry (or an Unreleased section) must list real changes
    under a ### heading, not just the compare link the release tool emits."""
    version = re.search(r'^version\s*=\s*"([^"]+)"',
                        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)
    log = (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    sections = re.split(r"(?m)^## ", log)
    wanted = [sec for sec in sections
              if sec.startswith("Unreleased") or sec.startswith(f"[{version}]") or sec.startswith(f"[v{version}]")]
    assert wanted, f"no Unreleased or {version} section in CHANGELOG.md"
    assert any(re.search(r"(?m)^### \w+", sec) and re.search(r"(?m)^- \S", sec) for sec in wanted),         f"CHANGELOG sections for {version}/Unreleased list no changes"


def test_console_script_entry_point_declared():
    py = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "[project.scripts]" in py, "no console script: `struct-frame` command does not exist"


# ---------------------------------------------------------------------------
# flatten collisions
# ---------------------------------------------------------------------------

def test_flatten_collision_with_imported_type_is_rejected(tmp_path):
    write(tmp_path, "inner.sf",
          """\
package inner @2;

struct Pos {
  uint8 x;
  uint8 mac_id;
}
""")
    main = write(tmp_path, "outer.sf",
                 """\
package outer @1;

import "inner.sf";

message M @1 {
  uint32 mac_id;
  inner.Pos p [flatten];
}
""")
    r = validate(main)
    assert r.returncode != 0, "flattened child 'mac_id' collides with the parent field but was accepted"


def test_two_flattened_fields_of_the_same_type_collide(tmp_path):
    sf = write(tmp_path, "f.sf",
               """\
package f;

struct Pos {
  uint8 x;
}

message M @1 {
  Pos a [flatten];
  Pos b [flatten];
}
""")
    assert validate(sf).returncode != 0, "both flattened fields expose a child named 'x'"


ONEOF_FLATTEN = ("package fz;\nstruct Pos {{ uint8 {child}; uint8 y; }}\n"
                 "message A @2 {{ uint8 v; }}\nmessage B @3 {{ uint8 w; }}\n"
                 "message M @1 {{\n  Pos p [flatten];\n"
                 "  oneof choice {{\n    A a;\n    B b;\n  }}\n}}\n")


def test_flattened_child_colliding_with_oneof_member_is_rejected(tmp_path):
    # GraphQL emits oneof members as fields of the same type, so 'a' would be declared twice.
    bad = write(tmp_path, "bad.sf", ONEOF_FLATTEN.format(child="a"))
    assert validate(bad).returncode != 0, "flattened child 'a' collides with oneof member 'a'"
    ok = write(tmp_path, "ok.sf", ONEOF_FLATTEN.format(child="q"))
    assert validate(ok).returncode == 0, out(validate(ok))


# ---------------------------------------------------------------------------
# error routing, diff argument order, --sdk_embedded
# ---------------------------------------------------------------------------

def test_validation_errors_go_to_stderr_and_name_the_file(tmp_path):
    sf = write(tmp_path, "bad.sf",
               """\
package e;

message M @1 {
  uint8 x;
  uint8 x;
}
""")
    r = validate(sf)
    assert r.returncode != 0
    assert "declared twice" in r.stderr and "bad.sf" in r.stderr, r.stderr
    assert "declared twice" not in r.stdout, "error text leaked to stdout"


def test_validation_success_output_stays_on_stdout(tmp_path):
    sf = write(tmp_path, "ok.sf", """\
package ok;

message M @1 {
  uint8 x;
}
""")
    r = validate(sf)
    assert r.returncode == 0
    assert "Validation successful" in r.stdout


def test_diff_accepts_leading_debug_flag(tmp_path):
    old = write(tmp_path, "v1.sf", """\
package d;

message M @1 {
  uint8 a;
}
""")
    new = write(tmp_path, "v2.sf", """\
package d;

message M @1 {
  uint8 a;
}
""")
    import os
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    r = subprocess.run([sys.executable, str(SRC_DIR / "main.py"), "--debug", "diff", str(old), str(new)],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, out(r)
    assert "no differences" in r.stdout.lower()


def test_sdk_embedded_outside_cpp_says_it_has_no_effect(tmp_path):
    sf = write(tmp_path, "s.sf", """\
package s;

message M @1 {
  uint8 x;
}
""")
    r = gen(tmp_path, sf, "--build_py", "--py_path", str(tmp_path / "py"), "--sdk_embedded")
    assert r.returncode == 0, out(r)
    assert "only trims the C++ SDK" in r.stderr, r.stderr


# ---------------------------------------------------------------------------
# cache behaviour for every output language (previously only py and cpp)
# ---------------------------------------------------------------------------

ALL_LANG_FLAGS = [("c", "--build_c", "--c_path"), ("cpp", "--build_cpp", "--cpp_path"),
                  ("ts", "--build_ts", "--ts_path"), ("js", "--build_js", "--js_path"),
                  ("py", "--build_py", "--py_path"), ("gql", "--build_gql", "--gql_path"),
                  ("csharp", "--build_csharp", "--csharp_path"), ("rust", "--build_rust", "--rust_path")]


@pytest.mark.parametrize("lang,build,path", ALL_LANG_FLAGS, ids=[x[0] for x in ALL_LANG_FLAGS])
def test_cache_skips_unchanged_and_regenerates_deleted_output(tmp_path, lang, build, path):
    import shutil
    sf = write(tmp_path, "c.sf", """\
package c;

message M @1 {
  uint8 x;
}
""")
    o = tmp_path / lang
    flags = (build, path, str(o))
    first = gen(tmp_path, sf, *flags)
    assert first.returncode == 0, out(first)
    assert any(o.rglob("*")), "nothing generated"

    again = gen(tmp_path, sf, *flags)
    assert again.returncode == 0, out(again)
    assert "Generation skipped" in again.stdout, f"{lang}: unchanged schema was regenerated"

    shutil.rmtree(o)
    redo = gen(tmp_path, sf, *flags)
    assert redo.returncode == 0, out(redo)
    assert "Generation skipped" not in redo.stdout and any(o.rglob("*")), \
        f"{lang}: output deleted but generation was skipped"


# ---------------------------------------------------------------------------
# C++: a field or oneof named `data` must not break the encoder
# ---------------------------------------------------------------------------

def test_cpp_message_with_field_and_oneof_named_data_encodes(tmp_path):
    """The encoder used to call msg.data(); a member named `data` hides that method, so any
    message with a `data` field or oneof failed to compile when written to a profile."""
    import os
    import shutil
    gxx = shutil.which(os.environ.get("CXX", "g++"))
    if gxx is None:
        pytest.skip("no C++ compiler")
    sf = write(tmp_path, "d.sf",
               """\
package d;

message Inner @2 {
  uint8 a;
}

message Plain @1 {
  uint8 data;
}

message Holder @3 {
  uint8 kind;
  oneof data {
    Inner inner;
    uint8 raw;
  }
}
""")
    o = tmp_path / "cpp"
    r = gen(tmp_path, sf, "--build_cpp", "--cpp_path", str(o))
    assert r.returncode == 0, out(r)
    src = write(tmp_path, "t.cpp", r'''
#include <cstdio>
#include "d.structframe.hpp"
#include "frame_profiles.hpp"
using namespace structframe;
int main() {
  d::Plain p{}; p.data = 7;
  d::Holder h{}; h.kind = 1;
  uint8_t buf[512];
  ProfileStandardWriter w(buf, sizeof(buf));
  if (w.write(p) == 0) return 1;
  if (w.write(h) == 0) return 2;
  ProfileSensorWriter s(buf, sizeof(buf));
  if (s.write(p) == 0) return 3;
  std::printf("ok\n");
  return 0;
}
''')
    exe = tmp_path / ("t.exe" if os.name == "nt" else "t")
    build = subprocess.run([gxx, "-std=c++20", f"-I{o}", str(src), "-o", str(exe)],
                           capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr[-1500:]
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and "ok" in run.stdout, f"exit {run.returncode}"


# ---------------------------------------------------------------------------
# error locations (path:line:)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("schema, line, words", [
    # duplicate field: the second declaration
    ("""\
package a;

message M @1 {
  uint8 x;
  uint8 x;
}
""", 5, "declared twice"),
    # unresolvable type
    ("""\
package a;

message M @1 {
  uint8 x;
  Nope y;
}
""", 5, "Failed To validate Field: y"),
    # enum value out of range: reported at the enum
    ("""\
package a;

enum E {
  A = 0;
  B = 300;
}

message M @1 {
  E e;
}
""", 5, "out of range"),
    # reserved word (per-language name validation)
    ("""\
package a;

message M @1 {
  uint8 class;
}
""", 4, "reserved word"),
], ids=["duplicate-field", "unknown-type", "enum-range", "reserved-word"])
def test_errors_carry_file_and_line(tmp_path, schema, line, words):
    sf = write(tmp_path, "loc.sf", schema)
    r = validate(sf)
    assert r.returncode != 0
    text = out(r)
    assert re.search(rf"loc\.sf:{line}:(\d+:)? ", text), f"expected loc.sf:{line}: in\n{text}"
    assert words in text, text


# ---------------------------------------------------------------------------
# stale generated files are removed (per root schema), others are kept
# ---------------------------------------------------------------------------

def test_renamed_outputs_are_pruned_without_touching_other_schemas(tmp_path):
    out_dir = tmp_path / "out"
    flags = ("--build_csharp", "--csharp_path", str(out_dir / "cs"),
             "--build_rust", "--rust_path", str(out_dir / "rs"),
             "--build_c", "--c_path", str(out_dir / "c"))
    a = write(tmp_path, "a.sf", """\
package pa;

message Alpha @1 {
  uint8 x;
}

message Beta @2 {
  uint8 y;
}
""")
    b = write(tmp_path, "b.sf", """\
package pb;

message Other @1 {
  uint8 z;
}
""")
    for schema in (a, b):
        r = gen(tmp_path, schema, *flags)
        assert r.returncode == 0, out(r)
    assert (out_dir / "cs" / "Pa" / "Messages" / "Beta.cs").exists()

    # Rename a message and the package: the old files must go, b.sf's files must stay.
    write(tmp_path, "a.sf", """\
package pc;

message Alpha @1 {
  uint8 x;
}

message Gamma @3 {
  uint8 y;
}
""")
    r = gen(tmp_path, a, *flags)
    assert r.returncode == 0, out(r)
    assert not (out_dir / "cs" / "Pa").exists(), "stale C# package folder left behind"
    assert not (out_dir / "rs" / "pa.structframe.rs").exists()
    assert not (out_dir / "c" / "pa.structframe.h").exists()
    assert (out_dir / "cs" / "Pc" / "Messages" / "Gamma.cs").exists()
    assert (out_dir / "cs" / "Pb" / "Messages" / "Other.cs").exists(), "another schema's output was deleted"
    assert (out_dir / "c" / "pb.structframe.h").exists()
    lib_rs = (out_dir / "rs" / "lib.rs").read_text(encoding="utf-8")
    assert "pub mod pa;" not in lib_rs and "pub mod pb;" in lib_rs and "pub mod pc;" in lib_rs, lib_rs


# ---------------------------------------------------------------------------
# Review of branch `fixes` vs develop (Oct 2026): regressions it introduced
# ---------------------------------------------------------------------------

def _gcc():
    import os
    import shutil
    exe = shutil.which(os.environ.get("CC", "gcc")) or shutil.which("cc")
    if exe is None:
        pytest.skip("no C compiler")
    return exe


def test_c_encoder_accepts_package_qualified_id_on_pkgid_profiles(tmp_path):
    """C used to reject any msg_id > 0xFF, even on Bulk/Network where the high byte is
    carried as the package id. Standard/Sensor/IPC must still refuse (no silent truncation)."""
    import os
    sf = write(tmp_path, "p.sf",
               """\
package pk @3;

message M @7 {
  uint8 x;
}
""")
    o = tmp_path / "c"
    r = gen(tmp_path, sf, "--build_c", "--c_path", str(o))
    assert r.returncode == 0, out(r)
    src = write(tmp_path, "t.c", r'''
#include <stdio.h>
#include "pk.structframe.h"
#include "frame_profiles.h"
int main(void) {
  uint8_t buf[256];
  PkM m; m.x = 9;
  buffer_writer_t w;
  buffer_writer_init(&w, &PROFILE_NETWORK_CONFIG, buf, sizeof(buf));
  /* The documented call: the generated, package-qualified (16-bit) id. */
  if (buffer_writer_write(&w, PK_M_MSG_ID, (const uint8_t*)&m, sizeof(m), 0, 0, 0, 3, 0, 0) == 0) return 1;
  buffer_writer_t b;
  buffer_writer_init(&b, &PROFILE_BULK_CONFIG, buf, sizeof(buf));
  if (buffer_writer_write(&b, PK_M_MSG_ID, (const uint8_t*)&m, sizeof(m), 0, 0, 0, 3, 0, 0) == 0) return 2;
  buffer_writer_t s;
  buffer_writer_init(&s, &PROFILE_STANDARD_CONFIG, buf, sizeof(buf));
  if (buffer_writer_write(&s, PK_M_MSG_ID, (const uint8_t*)&m, sizeof(m), 0, 0, 0, 0, 0, 0) != 0) return 3;
  printf("ok\n");
  return 0;
}
''')
    exe = tmp_path / ("t.exe" if os.name == "nt" else "t")
    build = subprocess.run([_gcc(), "-std=c11", f"-I{o}", str(src), "-o", str(exe)],
                           capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr[-1500:]
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0 and "ok" in run.stdout, f"exit {run.returncode}"


def test_per_language_runs_into_one_directory_do_not_prune_each_other(tmp_path):
    """The prune manifest was keyed by schema only, so a C run and a later C++ run into the same
    directory each deleted the other's files."""
    shared = tmp_path / "shared"
    sf = write(tmp_path, "s.sf", """\
package s;

message M @1 {
  uint8 x;
}
""")
    built = set()
    for build, path, name in (("--build_c", "--c_path", "s.structframe.h"),
                              ("--build_cpp", "--cpp_path", "s.structframe.hpp")) * 2:
        r = gen(tmp_path, sf, build, path, str(shared), "--force")
        assert r.returncode == 0, out(r)
        built.add(name)
        for expected in sorted(built):
            assert (shared / expected).exists(), f"{expected} pruned after {build}"


def test_same_run_sharing_a_directory_does_not_poison_a_later_single_language_run(tmp_path):
    shared = tmp_path / "shared"
    sf = write(tmp_path, "s.sf", """\
package s;

message M @1 {
  uint8 x;
}
""")
    r = gen(tmp_path, sf, "--build_c", "--c_path", str(shared),
            "--build_cpp", "--cpp_path", str(shared))
    assert r.returncode == 0, out(r)
    r = gen(tmp_path, sf, "--build_c", "--c_path", str(shared), "--force")
    assert r.returncode == 0, out(r)
    assert (shared / "s.structframe.hpp").exists(), "C++ file deleted by a C-only run"


_VARIABLE_PLAIN = """\
package v;

message V @1 [variable] {
  uint8 a;
  string<6> name;
  vector<uint16, 3> vals;
}
"""


def test_python_layout_hint_does_not_misdecode_fixed_payload_without_variable_oneof(tmp_path):
    """variable_encoding=True made a fixed-layout MAX_SIZE payload on a length profile decode with
    the wire decoder, which silently dropped the array. Only variable oneofs need the hint."""
    sf = write(tmp_path, "v.sf", _VARIABLE_PLAIN)
    o = tmp_path / "py"
    r = gen(tmp_path, sf, "--build_py", "--py_path", str(o))
    assert r.returncode == 0, out(r)
    mod = load_generated_module(o / "structframe" / "v.py", "v_hint_plain")
    from types import SimpleNamespace
    m = mod.V()
    m.a, m.name, m.vals = 7, b"hi", [1, 2]
    fixed = m.serialize_max_size()
    assert len(fixed) == mod.V.MAX_SIZE
    for hint in (None, True, False):
        got = mod.V.deserialize(SimpleNamespace(msg_data=fixed, variable_encoding=hint))
        assert (got.a, got.name, list(got.vals)) == (7, b"hi", [1, 2]), f"hint={hint}"


@pytest.mark.parametrize("lang,ext,needle", [
    ("py", "py", "variable_encoding is True"),
    ("csharp", "cs", "VariableEncoding == true"),
])
def test_layout_hint_is_emitted_only_for_variable_oneof_messages(tmp_path, lang, ext, needle):
    plain = write(tmp_path, "plain.sf", _VARIABLE_PLAIN)
    oneof = write(tmp_path, "oneof.sf", """\
package w;

message A @2 {
  uint8 x;
}

message B @3 {
  uint16 y;
}

message W @1 [variable] {
  uint8 k;
  oneof body [variable] {
    A a;
    B b;
  }
}
""")
    texts = {}
    for name, schema in (("plain", plain), ("oneof", oneof)):
        o = tmp_path / f"{name}_{lang}"
        r = gen(tmp_path, schema, f"--build_{lang}", f"--{lang}_path", str(o))
        assert r.returncode == 0, out(r)
        texts[name] = read_all(o, f"*.{ext}")
    assert needle not in texts["plain"], "hint applied to a message without a variable oneof"
    assert needle in texts["oneof"], "hint missing for a variable-oneof message"


@pytest.mark.parametrize("word", ["default", "new", "delete", "in", "static", "package",
                                  "interface", "enum", "this", "null", "class"])
def test_js_and_ts_accept_reserved_word_field_names(tmp_path, word):
    """Reserved words are legal property names in JS/TS and the generators only emit field names
    as properties, so they must not be rejected (and --validate must not reject them for
    projects that never build TS)."""
    sf = write(tmp_path, "rw.sf",
               f"""\
package rw;

message M @1 {{
  uint8 {word};
}}
""")
    for lang in ("ts", "js"):
        r = gen(tmp_path, sf, f"--build_{lang}", f"--{lang}_path", str(tmp_path / lang))
        assert r.returncode == 0, out(r)


def test_js_reserved_word_fields_roundtrip(tmp_path):
    import shutil
    node = shutil.which("node")
    if node is None:
        pytest.skip("no node")
    sf = write(tmp_path, "rw.sf",
               """\
package rw;

message M @1 {
  uint8 default;
  uint8 new;
  uint8 delete;
}
""")
    o = tmp_path / "js"
    r = gen(tmp_path, sf, "--build_js", "--js_path", str(o))
    assert r.returncode == 0, out(r)
    script = write(tmp_path, "t.js", f"""
const m = require({json.dumps(str(o / 'rw.structframe.js'))});
const x = new m.M(); x.default = 5; x.new = 6; x.delete = 7;
const y = m.M.deserialize(x.serialize());
if (y.default !== 5 || y.new !== 6 || y.delete !== 7) process.exit(1);
""")
    run = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr


def test_cpp_plain_oneof_message_stays_an_aggregate_and_defaulted_one_constructs(tmp_path):
    """Giving every message-typed oneof a constructor broke brace/designated initialisation of
    messages with plain nested variants. Only variants carrying member initialisers need it."""
    import os
    import shutil
    gxx = shutil.which(os.environ.get("CXX", "g++"))
    if gxx is None:
        pytest.skip("no C++ compiler")
    sf = write(tmp_path, "a.sf", """\
package a;

message Plain @1 {
  uint8 x;
}

message Other @2 {
  uint16 y;
}

message Defaulted @3 {
  uint8 z = 0;
}

message Holder @4 {
  uint8 k;
  oneof body {
    Plain p;
    Other o;
  }
}

message HolderD @5 {
  uint8 k;
  oneof body {
    Plain p;
    Defaulted d;
  }
}
""")
    o = tmp_path / "cpp"
    r = gen(tmp_path, sf, "--build_cpp", "--cpp_path", str(o))
    assert r.returncode == 0, out(r)
    src = write(tmp_path, "t.cpp", r'''
#include <type_traits>
#include "a.structframe.hpp"
// Plain nested variants: the message's oneof is an unnamed union, so no user constructor.
static_assert(std::is_trivially_default_constructible_v<structframe::a::Holder>);
// A variant with a default member initialiser still needs a constructible union.
static_assert(std::is_default_constructible_v<structframe::a::HolderD>);
int main() {
  structframe::a::Holder h{};
  structframe::a::HolderD d{};
  return (h.k == 0 && d.k == 0) ? 0 : 1;
}
''')
    exe = tmp_path / ("t.exe" if os.name == "nt" else "t")
    build = subprocess.run([gxx, "-std=c++20", f"-I{o}", str(src), "-o", str(exe)],
                           capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr[-2000:]
    assert subprocess.run([str(exe)], timeout=60).returncode == 0


# ---------------------------------------------------------------------------
# A message with no fields must still generate an importable Python module
# ---------------------------------------------------------------------------

def test_fieldless_message_generates_valid_python(tmp_path):
    """``message Empty @1 {}`` used to emit ``def __init__(self):`` with no body,
    an IndentationError on import (examples/generic_robot.sf hit it)."""
    sf = write(tmp_path, "empty.sf", "package empty;\n\nmessage Empty @1 {\n}\n")
    o = tmp_path / "py"
    r = gen(tmp_path, sf, "--build_py", "--py_path", str(o))
    assert r.returncode == 0, out(r)
    mod = load_generated_module(o / "structframe" / "empty.py", "empty_fieldless")
    msg = mod.Empty()
    assert msg.serialize() == b""
    assert mod.Empty.deserialize(b"").serialize() == b""
    assert msg.is_default()


# ---------------------------------------------------------------------------
# Interpreter caches in the installed boilerplate never reach the output
# ---------------------------------------------------------------------------

def test_runtime_copy_skips_pycache_and_bytecode(tmp_path):
    """Importing the Python runtime from site-packages leaves ``__pycache__`` folders in
    the boilerplate; the generator used to copy them into every Python output (and its
    SDK subfolder) along with the runtime."""
    sys.path.insert(0, str(SRC_DIR))
    try:
        from struct_frame.generate import copy_all_files, copy_sdk_files
    finally:
        sys.path.remove(str(SRC_DIR))

    src = tmp_path / "boilerplate"
    for d in ("", "struct_frame_sdk", "sub"):
        (src / d / "__pycache__").mkdir(parents=True, exist_ok=True)
        (src / d / "__pycache__" / "m.cpython-311.pyc").write_bytes(b"\0")
        (src / d / "m.py").write_text("x = 1\n")
        (src / d / "stray.pyc").write_bytes(b"\0")

    dst = tmp_path / "out"
    copy_all_files(str(src), str(dst), exclude_dirs=["struct_frame_sdk"])
    copy_sdk_files("py", str(src), str(dst))

    copied = sorted(p.relative_to(dst).as_posix() for p in dst.rglob("*") if p.is_file())
    assert copied == ["m.py", "struct_frame_sdk/m.py", "sub/m.py"], copied


# ---------------------------------------------------------------------------
# Python oneofs with primitive, enum and fixed-string variants
# ---------------------------------------------------------------------------

PRIMITIVE_ONEOF_SF = """package prim_oneof;

enum Mode { A = 0; B = 1; }

message Reading @10 {
  uint32 timestamp;
  oneof value {
    float  temperature;
    int32  pressure;
    uint16 humidity;
    Mode   mode;
  }
}

message Trimmed @11 [variable] {
  uint8 x;
  oneof payload [discriminator = field_order] {
    fixed_string<16> name;
    uint32 code;
  }
}

message Prefixed @12 [variable] {
  uint32 timestamp;
  oneof value [discriminator = field_order, variable] {
    double big;
    uint8 small;
    fixed_string<6> tag;
  }
}

message VarBytes @13 [variable] {
  uint8 head;
  bytes<8> raw;
  string<6> s;
}
"""

# (message, oneof, variant, Python value, C statements setting the message `m`)
PRIMITIVE_ONEOF_CASES = [
    ("Reading", "value", "temperature", 21.5, "m.timestamp = 3; m.value.temperature = 21.5f;"),
    ("Reading", "value", "pressure", -7, "m.timestamp = 3; m.value.pressure = -7;"),
    ("Reading", "value", "humidity", 60000, "m.timestamp = 3; m.value.humidity = 60000;"),
    ("Reading", "value", "mode", 1, "m.timestamp = 3; m.value.mode = PRIM_ONEOF_MODE_B;"),
    ("Trimmed", "payload", "code", 5, "m.x = 1; m.payload.code = 5;"),
    ("Trimmed", "payload", "name", b"hi", 'm.x = 1; memcpy(m.payload.name, "hi", 2);'),
    ("Prefixed", "value", "big", 1.25, "m.timestamp = 4; m.value.big = 1.25;"),
    ("Prefixed", "value", "small", 9, "m.timestamp = 4; m.value.small = 9;"),
    ("Prefixed", "value", "tag", b"abc", 'm.timestamp = 4; memcpy(m.value.tag, "abc", 3);'),
]


def _py_kwargs(msg, oneof, variant, value):
    base = {"Reading": {"timestamp": 3}, "Trimmed": {"x": 1}, "Prefixed": {"timestamp": 4}}[msg]
    return dict(base, **{oneof: {variant: value}, f"{oneof}_which": variant})


def test_python_oneof_primitive_variants_roundtrip_and_match_c(tmp_path):
    """The documented ``oneof value { float temperature; int32 pressure; ... }`` could not
    be encoded or decoded in Python: every path called ``.serialize()`` on the int/float
    (AttributeError), and trimmed reads called ``uint32._deserialize_fixed`` (NameError).
    Variants that are primitives, enums or fixed strings now round-trip and produce the
    same bytes as the C runtime."""
    import shutil
    sf = write(tmp_path, "prim_oneof.sf", PRIMITIVE_ONEOF_SF)
    py = tmp_path / "py"
    r = gen(tmp_path, sf, "--build_py", "--py_path", str(py))
    assert r.returncode == 0, out(r)
    mod = load_generated_module(py / "structframe" / "prim_oneof.py", "prim_oneof_variants")

    py_hex = {}
    for msg, oneof, variant, value, _ in PRIMITIVE_ONEOF_CASES:
        cls = getattr(mod, msg)
        m = cls(**_py_kwargs(msg, oneof, variant, value))
        data = m.serialize()
        back = cls._deserialize_variable(data) if msg == "Prefixed" else cls.deserialize(data)
        got = getattr(back, oneof)[variant]
        if isinstance(value, bytes):
            got = got.rstrip(b"\x00")
        assert getattr(back, f"{oneof}_which") == variant and got == value, (msg, variant, got)
        py_hex[(msg, variant)] = data.hex()

    gcc = shutil.which("gcc") or shutil.which("cc")
    if gcc is None:
        return
    c = tmp_path / "c"
    r = gen(tmp_path, sf, "--build_c", "--c_path", str(c))
    assert r.returncode == 0, out(r)
    body = []
    for msg, oneof, variant, _, init in PRIMITIVE_ONEOF_CASES:
        disc = f"PRIM_ONEOF_{camel_upper(msg)}_{oneof.upper()}_FIELD_{variant.upper()}"
        # Zero the whole message first: a designated initializer such as
        # {.value.humidity = 60000} leaves the rest of the union unspecified, and the
        # encoder copies the full union (MinGW left stack bytes there).
        body.append(f"  {{ PrimOneof{msg} m; memset(&m, 0, sizeof m); {init}\n"
                    f"    m.{oneof}_discriminator = {disc};\n"
                    f"    dump(buf, PrimOneof{msg}_serialize(&m, buf)); }}")
    src = write(tmp_path, "main.c", '#include <stdio.h>\n#include <string.h>\n#include "prim_oneof.structframe.h"\n'
                "static void dump(const uint8_t* b, size_t n) {\n"
                '  for (size_t i = 0; i < n; i++) printf("%02x", b[i]);\n  printf("\\n");\n}\n'
                "int main(void) {\n  uint8_t buf[64];\n" + "\n".join(body) + "\n  return 0;\n}\n")
    exe = tmp_path / ("c.exe" if sys.platform == "win32" else "c.out")
    build = subprocess.run([gcc, "-std=c11", f"-I{c}", str(src), "-o", str(exe)],
                           capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr[-2000:]
    c_lines = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60).stdout.split()
    expected = [py_hex[(m, v)] for m, _, v, _, _ in PRIMITIVE_ONEOF_CASES]
    assert c_lines == expected


# Rust setter call and the getter value expected back, per case (same order as above).
RUST_PRIMITIVE_ONEOF = [
    ("m.timestamp = 3; m.set_temperature(21.5);", "get_temperature", "Some(21.5)"),
    ("m.timestamp = 3; m.set_pressure(-7);", "get_pressure", "Some(-7)"),
    ("m.timestamp = 3; m.set_humidity(60000);", "get_humidity", "Some(60000)"),
    ("m.timestamp = 3; m.set_mode(Mode::B);", "get_mode", "Some(Mode::B)"),
    ("m.x = 1; m.set_code(5);", "get_code", "Some(5)"),
    ("m.x = 1; let mut n = [0u8; 16]; n[..2].copy_from_slice(b\"hi\"); m.set_name(&n);", "get_name", "Some(n)"),
    ("m.timestamp = 4; m.set_big(1.25);", "get_big", "Some(1.25)"),
    ("m.timestamp = 4; m.set_small(9);", "get_small", "Some(9)"),
    ("m.timestamp = 4; m.set_tag(b\"abc\\0\\0\\0\");", "get_tag", "Some(*b\"abc\\0\\0\\0\")"),
]


def test_rust_oneof_primitive_variants_compile_and_match_python(tmp_path):
    """Generated Rust did not compile for a oneof with primitive, enum or fixed-string
    variants: the accessors called ``float::unpack`` / ``Mode::unpack``. They now read and
    write the union bytes in place, and the encoding matches the Python one."""
    import shutil
    cargo = shutil.which("cargo")
    if cargo is None:
        required = {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",")}
        if "rust" in required:
            pytest.fail("rust required (SF_REQUIRE_LANGS) but cargo is not installed")
        pytest.skip("cargo not installed")
    sf = write(tmp_path, "prim_oneof.sf", PRIMITIVE_ONEOF_SF)
    py = tmp_path / "py"
    assert gen(tmp_path, sf, "--build_py", "--py_path", str(py)).returncode == 0
    mod = load_generated_module(py / "structframe" / "prim_oneof.py", "prim_oneof_rust")
    expected = [getattr(mod, msg)(**_py_kwargs(msg, oneof, variant, value)).serialize().hex()
                for msg, oneof, variant, value, _ in PRIMITIVE_ONEOF_CASES]

    lib = tmp_path / "rs"
    r = gen(tmp_path, sf, "--build_rust", "--rust_path", str(lib))
    assert r.returncode == 0, out(r)
    app = tmp_path / "app"
    (app / "src").mkdir(parents=True)
    (app / "Cargo.toml").write_text(
        '[package]\nname = "prim_oneof_app"\nversion = "0.1.0"\nedition = "2021"\n\n'
        f'[dependencies]\nstruct_frame_sdk = {{ path = "{lib.as_posix()}" }}\n', encoding="utf-8")
    body = []
    for (msg, *_), (setup, getter, want) in zip(PRIMITIVE_ONEOF_CASES, RUST_PRIMITIVE_ONEOF):
        body.append(f"    {{ let mut m = {msg}::default(); {setup}\n"
                    f"      let n_ = m.pack(&mut buf); dump(&buf[..n_]);\n"
                    f"      assert_eq!(m.{getter}(), {want}); }}")
    (app / "src" / "main.rs").write_text(
        "use struct_frame_sdk::prim_oneof::*;\n"
        "fn dump(b: &[u8]) { println!(\"{}\", b.iter().map(|x| format!(\"{:02x}\", x)).collect::<String>()); }\n"
        "fn main() {\n    let mut buf = [0u8; 64];\n" + "\n".join(body) + "\n}\n", encoding="utf-8")
    run = subprocess.run([cargo, "run", "-q", "--manifest-path", str(app / "Cargo.toml")],
                         capture_output=True, text=True, timeout=900,
                         env=dict(os.environ, CARGO_TARGET_DIR=str(tmp_path / "target")))
    assert run.returncode == 0, run.stderr[-3000:]
    assert run.stdout.split() == expected


def camel_upper(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).upper()


# (C# initialiser, check on the decoded message `b`) per PRIMITIVE_ONEOF_CASES entry.
CSHARP_PRIMITIVE_ONEOF = [
    ("new Reading { Timestamp = 3, ValueDiscriminator = ReadingValueField.Temperature, Temperature = 21.5f }", "b.Temperature == 21.5f"),
    ("new Reading { Timestamp = 3, ValueDiscriminator = ReadingValueField.Pressure, Pressure = -7 }", "b.Pressure == -7"),
    ("new Reading { Timestamp = 3, ValueDiscriminator = ReadingValueField.Humidity, Humidity = 60000 }", "b.Humidity == 60000"),
    ("new Reading { Timestamp = 3, ValueDiscriminator = ReadingValueField.Mode, Mode = Mode.B }", "b.Mode == Mode.B"),
    ("new Trimmed { X = 1, PayloadDiscriminator = TrimmedPayloadField.Code, Code = 5 }", "b.Code == 5"),
    ("new Trimmed { X = 1, PayloadDiscriminator = TrimmedPayloadField.Name, Name = Pad(\"hi\", 16) }", "b.Name.AsSpan(0, 3).SequenceEqual(Pad(\"hi\", 3))"),
    ("new Prefixed { Timestamp = 4, ValueDiscriminator = PrefixedValueField.Big, Big = 1.25 }", "b.Big == 1.25"),
    ("new Prefixed { Timestamp = 4, ValueDiscriminator = PrefixedValueField.Small, Small = 9 }", "b.Small == 9"),
    ("new Prefixed { Timestamp = 4, ValueDiscriminator = PrefixedValueField.Tag, Tag = Pad(\"abc\", 6) }", "b.Tag.AsSpan().SequenceEqual(Pad(\"abc\", 6))"),
]


def test_csharp_oneof_primitive_variants_and_variable_bytes_match_python(tmp_path):
    """C# did not compile for a oneof with primitive, enum or fixed-string variants
    (``Code.SerializeTo``, ``uint32.Deserialize``), and its fixed-layout decode skipped such
    variants. Separately, ``SerializedSize()`` of a variable message counted a ``bytes<N>``
    field at full size, so the payload carried trailing zero bytes no other runtime sends."""
    dotnet = shutil.which("dotnet")
    if dotnet is None:
        required = {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",")}
        if "csharp" in required:
            pytest.fail("csharp required (SF_REQUIRE_LANGS) but dotnet is not installed")
        pytest.skip("dotnet not installed")
    sf = write(tmp_path, "prim_oneof.sf", PRIMITIVE_ONEOF_SF)
    py = tmp_path / "py"
    assert gen(tmp_path, sf, "--build_py", "--py_path", str(py)).returncode == 0
    mod = load_generated_module(py / "structframe" / "prim_oneof.py", "prim_oneof_cs")
    expected = [getattr(mod, msg)(**_py_kwargs(msg, oneof, variant, value)).serialize().hex()
                for msg, oneof, variant, value, _ in PRIMITIVE_ONEOF_CASES]
    expected.append(mod.VarBytes(head=7, raw=b"\x01\x02", s=b"hi").serialize().hex())

    lib = tmp_path / "cs"
    r = gen(tmp_path, sf, "--build_csharp", "--csharp_path", str(lib), "--equality")
    assert r.returncode == 0, out(r)
    body = []
    for (msg, *_), (init, check) in zip(PRIMITIVE_ONEOF_CASES, CSHARP_PRIMITIVE_ONEOF):
        # Variable messages also have a fixed (MAX_SIZE) layout; fixed ones only that.
        is_variable = msg in ("Trimmed", "Prefixed")
        variable = "Variable" if is_variable else ""
        fixed_bytes, fixed_read = (("m.SerializeMaxSize()", "DeserializeFixed") if is_variable
                                   else ("m.Serialize()", "Deserialize"))
        body.append(f"        {{ var m = {init}; Dump(m.Serialize());\n"
                    f"          var b = {msg}.Deserialize{variable}(m.Serialize()); Check({check}, \"{msg} wire\");\n"
                    f"          b = {msg}.{fixed_read}({fixed_bytes}); Check({check}, \"{msg} fixed\");\n"
                    f"          Check(b.Equals(m), \"{msg} equals\"); }}")
    body.append("        Dump(new VarBytes { Head = 7, RawLength = 2, RawData = Pad(\"\\u0001\\u0002\", 8),"
                " SLength = 2, SData = Pad(\"hi\", 6) }.Serialize());")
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
    (app / "Program.cs").write_text("""using System;
using System.Linq;
using StructFrame.PrimOneof;

internal static class Program
{
    static byte[] Pad(string s, int n) { var b = new byte[n]; for (int i = 0; i < s.Length && i < n; i++) b[i] = (byte)s[i]; return b; }
    static void Dump(byte[] b) => Console.WriteLine(Convert.ToHexString(b).ToLowerInvariant());
    static void Check(bool ok, string what) { if (!ok) throw new Exception("check failed: " + what); }
    static void Main()
    {
""" + "\n".join(body) + """
    }
}
""", encoding="utf-8")
    run = subprocess.run([dotnet, "run", "--project", str(app / "app.csproj")],
                         capture_output=True, text=True, timeout=1500)
    subprocess.run([dotnet, "build-server", "shutdown"], capture_output=True, timeout=120)
    assert run.returncode == 0, (run.stdout + run.stderr)[-3000:]
    assert run.stdout.split() == expected


# A variable message whose bounded fields have max_size > 255: their count/length prefix is
# 2 bytes on the wire. `words` also has 2-byte elements; `tail_bytes` keeps a 1-byte prefix.
WIDE_PREFIX_SF = """package wide_prefix;

message Wide @1 [variable] {
  uint32 id;
  vector<uint8, 300> blob;
  vector<uint16, 260> words;
  string<300> label;
  vector<uint8, 8> tail_bytes;
  uint16 trailer;
}
"""

_WIDE_FULL = ("m.id = 2; for (int i = 0; i < 300; i++) m.blob.data[i] = (uint8_t)i; "
              "memset(m.label.data, 'x', 300); m.trailer = 0xBEEF;")

# (field setup, valid C and C++; the Python fields of the bytes it must produce)
WIDE_PREFIX_CASES = [
    ("m.id = 1; m.blob.count = 2; m.blob.data[0] = 0xAA; m.blob.data[1] = 0xBB; "
     "m.words.count = 2; m.words.data[0] = 1; m.words.data[1] = 0x1234; "
     'm.label.length = 2; memcpy(m.label.data, "ab", 2); '
     "m.tail_bytes.count = 1; m.tail_bytes.data[0] = 9; m.trailer = 7;",
     dict(id=1, blob=[0xAA, 0xBB], words=[1, 0x1234], label=b"ab", tail_bytes=[9], trailer=7)),
    (_WIDE_FULL + " m.blob.count = 300; m.label.length = 300;",
     dict(id=2, blob=[i & 0xFF for i in range(300)], words=[], label=b"x" * 300, tail_bytes=[],
          trailer=0xBEEF)),
    # A count/length above max_size is capped at max_size by the encoder (.data holds only
    # max_size elements), as the C and Python encoders do.
    (_WIDE_FULL + " m.blob.count = 400; m.label.length = 400;",
     dict(id=2, blob=[i & 0xFF for i in range(300)], words=[], label=b"x" * 300, tail_bytes=[],
          trailer=0xBEEF)),
]

# Per language: declare a zeroed message, serialize, serialized size, deserialize.
WIDE_PREFIX_API = {
    "c": ('#include "wide_prefix.structframe.h"\n'
          "#define DECL(m) WidePrefixWide m; WidePrefixWide_init(&m);\n"
          "#define SER(m, b) WidePrefixWide_serialize(&m, b)\n"
          "#define SIZE(m) WidePrefixWide_serialized_size(&m)\n"
          "#define DESER(m, in, n) WidePrefixWide_deserialize(in, n, &m)\n"),
    "cpp": ('#include "wide_prefix.structframe.hpp"\n'
            "using structframe::wide_prefix::Wide;\n"
            "#define DECL(m) Wide m{};\n"
            "#define SER(m, b) m.serialize(b)\n"
            "#define SIZE(m) m.serialized_size()\n"
            "#define DESER(m, in, n) m.deserialize(in, n)\n"),
}


def _c_family_compiler(lang: str) -> str:
    names = ("CC", "gcc", "clang", "cc") if lang == "c" else ("CXX", "g++", "clang++", "c++")
    for name in (os.environ.get(names[0]),) + names[1:]:
        if name and shutil.which(name):
            return shutil.which(name)
    if lang in {x.strip() for x in os.environ.get("SF_REQUIRE_LANGS", "").split(",")}:
        pytest.fail(f"{lang} required (SF_REQUIRE_LANGS) but no compiler is installed")
    pytest.skip(f"no {lang} compiler installed")


@pytest.mark.parametrize("lang", ["c", "cpp"])
def test_variable_fields_above_255_use_2_byte_prefixes_like_python(tmp_path, lang):
    """C++ wrote and read a 1-byte count/length prefix for variable fields with max_size >
    255, where C, Rust, Python and the rest use 2 bytes (and C++'s own MAX_SIZE assumed 2), so
    C++ frames of such messages were unreadable elsewhere and vice versa. It also copied
    `count` elements without capping at max_size. Both C-family encoders must produce the
    Python bytes, and decode them back."""
    compiler = _c_family_compiler(lang)
    sf = write(tmp_path, "wide_prefix.sf", WIDE_PREFIX_SF)
    py = tmp_path / "py"
    assert gen(tmp_path, sf, "--build_py", "--py_path", str(py)).returncode == 0
    mod = load_generated_module(py / "structframe" / "wide_prefix.py", f"wide_prefix_{lang}")
    expected = [mod.Wide(**fields).serialize() for _, fields in WIDE_PREFIX_CASES]
    assert expected[0].hex().startswith("01000000" "0200aabb" "020001003412" "02006162" "0109")

    out_dir = tmp_path / lang
    r = gen(tmp_path, sf, f"--build_{lang}", f"--{lang}_path", str(out_dir))
    assert r.returncode == 0, out(r)
    body = [f"  {{ DECL(m) {setup}\n"
            "    size_t n = SER(m, buf);\n"
            '    if (n != SIZE(m)) { printf("serialized_size disagrees\\n"); return 1; }\n'
            "    dump(buf, n); }"
            for setup, _ in WIDE_PREFIX_CASES]
    for data in expected[:2]:
        literal = ", ".join(f"0x{b:02x}" for b in data)
        body.append(f"  {{ static const uint8_t in[] = {{{literal}}};\n"
                    "    DECL(m)\n"
                    '    if (DESER(m, in, sizeof in) != sizeof in) { printf("decode failed\\n"); return 2; }\n'
                    "    dump(buf, SER(m, buf)); }")
    src = write(tmp_path, f"main.{lang}",
                "#include <stdio.h>\n#include <string.h>\n" + WIDE_PREFIX_API[lang] +
                "static void dump(const uint8_t* b, size_t n) {\n"
                '  for (size_t i = 0; i < n; i++) printf("%02x", b[i]);\n  printf("\\n");\n}\n'
                "int main(void) {\n  static uint8_t buf[2048];\n" + "\n".join(body) +
                "\n  return 0;\n}\n")
    exe = tmp_path / ("app.exe" if sys.platform == "win32" else "app.out")
    std = "-std=c11" if lang == "c" else "-std=c++20"
    build = subprocess.run([compiler, std, "-Wall", "-Wextra", f"-I{out_dir}", str(src), "-o", str(exe)],
                           capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr[-3000:]
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.split() == [d.hex() for d in expected + expected[:2]]
