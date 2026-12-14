#!/usr/bin/env python3
"""``[legacy_name = Old]`` on structs and messages: renaming a type keeps the wire identity.

The magic bytes of a message include a code derived from the *name* of every struct or
message it embeds (fields and oneof variants), so renaming an embedded type changes the
magic bytes (and the package ``WIRE_HASH``) of every message that embeds it. With
``legacy_name`` the embedders compute that code from the old name instead. Covered here:

* field renames never change the magic bytes (no legacy name needed);
* a renamed struct / envelope payload keeps the embedders' magic bytes and ``WIRE_HASH``;
* the legacy name survives further renames, and layout changes still change the magic;
* ``struct-frame diff`` pairs the renamed type with the old one (a rename, not remove + add);
* adding a legacy name changes the generation hash (the generated magic bytes change);
* the generated code uses the new name; ``fmt`` keeps the attribute.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path

from test_utils import SRC_DIR, read_package_header, run_generator

BASE = """\
package fleet @3;

struct Position {
  double lat;
  double lon;
}

message Status @1 {
  uint32 uptime;
  Position pos;
}

message Ping @2 {
  uint8 seq;
}

message Envelope @3 [envelope] {
  uint8 priority;
  oneof payload {
    Status status;
    Ping ping;
  }
}
"""

RENAMED = BASE.replace("struct Position {", "struct Pose {").replace("Position pos;", "Pose pos;")
LEGACY = RENAMED.replace("struct Pose {", "struct Pose [legacy_name = Position] {")


def _model(text: str, tmp_path: Path):
    """{message name: magic bytes} and the WIRE_HASH of the schema's one package."""
    if str(SRC_DIR) not in sys.path:
        sys.path.insert(0, str(SRC_DIR))
    from struct_frame import generate as gen
    schema = tmp_path / f"s{abs(hash(text))}.sf"
    schema.write_text(text, encoding="utf-8")
    gen.reset_parse_state()
    log = io.StringIO()
    try:
        with contextlib.redirect_stdout(log):
            assert gen.parseFile(str(schema)) and gen.validate_packages(), log.getvalue()
        pkg = gen.packages["fleet"]
        magic = {name: tuple(msg.magic_bytes) for name, msg in pkg.messages.items() if msg.id}
        return magic, gen.compute_wire_hash(pkg)
    finally:
        gen.reset_parse_state()


def test_field_renames_never_change_the_magic_bytes(tmp_path):
    renamed = BASE.replace("uint32 uptime;", "uint32 uptime_ms;").replace("Position pos;", "Position where;")
    assert _model(renamed, tmp_path) == _model(BASE, tmp_path)


def test_renaming_an_embedded_type_changes_the_embedders_without_legacy_name(tmp_path):
    base_magic, base_hash = _model(BASE, tmp_path)
    magic, wire_hash = _model(RENAMED, tmp_path)
    assert magic["Status"] != base_magic["Status"]
    assert wire_hash != base_hash


def test_legacy_name_keeps_magic_bytes_and_wire_hash(tmp_path):
    assert _model(LEGACY, tmp_path) == _model(BASE, tmp_path)


def test_legacy_name_on_an_envelope_payload(tmp_path):
    # Renaming a message that is an envelope variant changes the envelope's magic bytes.
    renamed = BASE.replace("message Ping @2 {", "message Probe @2 {").replace("Ping ping;", "Probe ping;")
    base_magic, _ = _model(BASE, tmp_path)
    assert _model(renamed, tmp_path)[0]["Envelope"] != base_magic["Envelope"]
    legacy = renamed.replace("message Probe @2 {", "message Probe @2 [legacy_name = Ping] {")
    magic, wire_hash = _model(legacy, tmp_path)
    assert (magic["Envelope"], magic["Probe"], wire_hash) == (
        base_magic["Envelope"], base_magic["Ping"], _model(BASE, tmp_path)[1])


def test_legacy_name_survives_later_renames_and_still_checks_the_layout(tmp_path):
    again = LEGACY.replace("Pose", "Placement")
    assert "struct Placement [legacy_name = Position]" in again
    assert _model(again, tmp_path) == _model(BASE, tmp_path)
    base_magic, base_hash = _model(BASE, tmp_path)
    # Not an override: the embedders' magic bytes are still computed from their fields...
    retyped = LEGACY.replace("uint32 uptime;", "uint16 uptime;")
    assert _model(retyped, tmp_path)[0]["Status"] != base_magic["Status"]
    # ...and growing the renamed type changes the embedder's size, so the WIRE_HASH.
    grown = LEGACY.replace("  double lon;\n", "  double lon;\n  float alt;\n")
    assert _model(grown, tmp_path)[1] != base_hash


def _diff(old: str, new: str, tmp_path: Path, *flags: str):
    (tmp_path / "old.sf").write_text(old, encoding="utf-8")
    (tmp_path / "new.sf").write_text(new, encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(SRC_DIR))
    r = subprocess.run([sys.executable, str(SRC_DIR / "main.py"), "diff", str(tmp_path / "old.sf"),
                        str(tmp_path / "new.sf"), "--format", "json", *flags],
                       capture_output=True, text=True, env=env)
    assert r.returncode in (0, 1), r.stdout + r.stderr
    return r.returncode, json.loads(r.stdout)["changes"]


def test_diff_reports_a_legacy_named_type_as_a_rename(tmp_path):
    code, changes = _diff(BASE, LEGACY, tmp_path)
    assert code == 0
    assert [(c["category"], c["kind"], c["path"]) for c in changes] == [
        ("rename", "message_renamed", "fleet.Position")]
    assert changes[0]["new"] == "fleet.Pose"
    # Later renames pair through the legacy name as well.
    code, changes = _diff(LEGACY, LEGACY.replace("Pose", "Placement"), tmp_path)
    assert code == 0 and [c["kind"] for c in changes] == ["message_renamed"]
    # Renames still fail --fail-on rename (generated code changes name).
    code, _ = _diff(BASE, LEGACY, tmp_path, "--fail-on", "rename")
    assert code == 1


def test_diff_without_legacy_name_reports_the_breaking_change(tmp_path):
    code, changes = _diff(BASE, RENAMED, tmp_path)
    assert code == 1
    assert "magic_bytes_changed" in {c["kind"] for c in changes if c["category"] == "breaking"}


def test_generated_code_uses_the_new_name_and_the_old_magic(tmp_path):
    for name, text in (("base", BASE), ("legacy", LEGACY)):
        (tmp_path / f"{name}.sf").write_text(text, encoding="utf-8")
        r = run_generator(tmp_path / f"{name}.sf", "--lang", "c", "--out", str(tmp_path / name))
        assert r.returncode == 0, r.stdout + r.stderr
    base = read_package_header(tmp_path / "base" / "c" / "fleet.structframe.h")
    legacy = read_package_header(tmp_path / "legacy" / "c" / "fleet.structframe.h")
    assert "FleetPose pos;" in legacy and "Position" not in legacy

    def defines(text):
        return sorted(line for line in text.splitlines()
                      if "_MAGIC" in line and line.startswith("#define") or "WIRE_HASH ((" in line)
    assert defines(legacy) == defines(base)


def test_legacy_name_is_part_of_the_generation_hash(tmp_path):
    out = tmp_path / "out"
    schema = tmp_path / "fleet.sf"
    schema.write_text(RENAMED, encoding="utf-8")
    assert run_generator(schema, "--lang", "py", "--out", str(out)).returncode == 0
    schema.write_text(LEGACY, encoding="utf-8")
    r = run_generator(schema, "--lang", "py", "--out", str(out))
    assert r.returncode == 0 and "no changes detected" not in r.stdout.lower(), r.stdout


def test_fmt_keeps_the_attribute(tmp_path):
    schema = tmp_path / "fleet.sf"
    schema.write_text(LEGACY, encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(SRC_DIR))
    r = subprocess.run([sys.executable, str(SRC_DIR / "main.py"), "fmt", str(schema)],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert "struct Pose [legacy_name = Position] {" in r.stdout
