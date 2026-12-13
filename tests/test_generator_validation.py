#!/usr/bin/env python3
"""Generator-validation tests for semantically invalid .sf inputs.

Each case calls the generator with --validate and asserts that the observed
result matches the expected accept/reject behaviour. These are regression
tests, not TODO markers.
"""
from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from test_utils import _check, run_generator, SRC_DIR

MAIN_PY = SRC_DIR / "main.py"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _run(sf_path: str, cwd: str | None = None) -> subprocess.CompletedProcess:
    return run_generator(Path(sf_path), "--validate")


def _rejected(result: subprocess.CompletedProcess) -> bool:
    return result.returncode != 0


def _output(result: subprocess.CompletedProcess) -> str:
    return (result.stdout or "") + "\n" + (result.stderr or "")


def _report(name: str, result: subprocess.CompletedProcess, expected_reject: bool,
            expected_msg: str | None = None) -> None:
    """Assert the generator accepted/rejected as expected; call _check on failure."""
    rejected = _rejected(result)
    if rejected != expected_reject:
        adjective = "reject" if expected_reject else "accept"
        _check(False, f"{name} -- generator should {adjective} this input")
    if expected_reject and expected_msg is not None:
        if expected_msg.lower() not in _output(result).lower():
            _check(False,
                   f"{name} -- rejected, but not for the expected reason "
                   f"(expected substring {expected_msg!r} in output)")


# ---------------------------------------------------------------------------
# Test 1 - Duplicate message IDs within a package
# ---------------------------------------------------------------------------

def test_duplicate_msgid() -> None:
    """Two messages in one package with identical msgid must be rejected."""
    proto = """\
package dup_id_test;

message Alpha @42 {
  uint32 value;
}

/// Intentional duplicate -- same msgid as Alpha
message Beta @42 {
  uint32 value;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "dup_msgid.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("duplicate_msgid", result, expected_reject=True,
            expected_msg="duplicate msgid")


# ---------------------------------------------------------------------------
# Test 2 - Duplicate package IDs across imported packages
# ---------------------------------------------------------------------------

def test_duplicate_pkgid() -> None:
    """Two imported packages sharing the same pkgid must be rejected."""
    proto_dep = """\
package pkg_dep @7;

message DepMsg @1 {
  uint32 y;
}
"""
    proto_main = """\
package pkg_main @7;

import "pkg_dep.sf";

message MainMsg @1 {
  uint32 x;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "pkg_dep.sf").write_text(proto_dep)
        main_sf = Path(tmp) / "pkg_main.sf"
        main_sf.write_text(proto_main)
        result = _run(str(main_sf))
    _report("duplicate_pkgid", result, expected_reject=True,
            expected_msg="duplicate package ID")


# ---------------------------------------------------------------------------
# Test 3 - Circular imports
# ---------------------------------------------------------------------------

def test_circular_import() -> None:
    """A -> B -> A circular import chain must be rejected."""
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "circ_a.sf").write_text("""\
package circ_a @1;

import "circ_b.sf";

message MsgA @1 {
  uint32 a;
}
""")
        (Path(tmp) / "circ_b.sf").write_text("""\
package circ_b @2;

import "circ_a.sf";

message MsgB @1 {
  uint32 b;
}
""")
        result = _run(str(Path(tmp) / "circ_a.sf"))
    _report("circular_import", result, expected_reject=True,
            expected_msg="circular")


# ---------------------------------------------------------------------------
# Bonus: currently-working validation (generator already rejects these)
# ---------------------------------------------------------------------------

def test_multi_package_missing_pkgid() -> None:
    """
    When two packages are compiled together and neither declares pkgid,
    the generator must reject the input.  This case IS currently handled.
    """
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "dep.sf").write_text("""\
package dep_pkg;

message DepMsg @1 {
  uint32 y;
}
""")
        main_sf = Path(tmp) / "main_pkg.sf"
        main_sf.write_text("""\
package main_pkg;

import "dep.sf";

message MainMsg @1 {
  uint32 x;
}
""")
        result = _run(str(main_sf))
    _report("multi_package_missing_pkgid", result, expected_reject=True,
            expected_msg="Multiple packages are being compiled")


# =============================================================================
# Tier B §3 additions -- generator-validation regression cases from
# docs/.../test-coverage.md §8.
# =============================================================================

def test_array_missing_size() -> None:
    """A vector without an element count must be rejected."""
    proto = """\
package missing_array_size_test;

message Foo @1 {
  vector<uint32> xs;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "missing_array_size.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("array_missing_size_or_max_size", result, expected_reject=True,
            expected_msg="element count")


def test_string_missing_size() -> None:
    """A string without a capacity must be rejected."""
    proto = """\
package missing_string_size_test;

message Foo @1 {
  string name;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "missing_string_size.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("string_missing_size_or_max_size", result, expected_reject=True,
            expected_msg="'string' needs a capacity")


def test_string_array_missing_element_size() -> None:
    """String array elements need a capacity (fixed_string<N>)."""
    proto = """\
package missing_element_size_test;

message Foo @1 {
  vector<string, 4> names;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "missing_element_size.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("string_array_missing_element_size", result, expected_reject=True,
            expected_msg="'string' needs a capacity")


def test_array_max_size_over_255_allowed() -> None:
    """An array with `max_size > 255` must be accepted (two-byte count)."""
    proto = """\
package max_size_over_255_allowed_test;

message Foo @1 {
  vector<uint32, 300> xs;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "max_size_over_255_allowed.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("array_max_size_greater_than_255_allowed", result, expected_reject=False)


def test_string_max_size_over_255_allowed() -> None:
    """A string with `max_size > 255` must be accepted (two-byte length)."""
    proto = """\
package string_max_size_over_255_allowed_test;

message Foo @1 {
  string<300> name;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "string_max_size_over_255_allowed.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("string_max_size_greater_than_255_allowed", result, expected_reject=False)


def test_envelope_zero_oneofs() -> None:
    """An envelope message that declares no `oneof` block must be rejected."""
    proto = """\
package envelope_no_oneof_test;

message Empty @1 [envelope] {}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "envelope_no_oneof.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("envelope_with_zero_oneofs", result, expected_reject=True,
            expected_msg="must have exactly one oneof")


def test_envelope_non_message_oneof_fields() -> None:
    """An envelope `oneof` whose arms are scalars (not messages) must be rejected."""
    proto = """\
package envelope_scalar_oneof_test;

message Bad @1 [envelope] {
  oneof payload {
    uint32 a;
    uint32 b;
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "envelope_scalar_oneof.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("envelope_non_message_oneof_field", result, expected_reject=True,
            expected_msg="must be a message type")


def test_envelope_msgid_discriminator_without_msgid() -> None:
    """An envelope using `discriminator = "msgid"` whose oneof arms
    reference messages that do not declare `option msgid` must be rejected."""
    proto = """\
package env_msgid_missing_test;

struct Inner {  /// No msgid here on purpose.
  uint32 v;
}

message Outer @1 [envelope] {
  oneof payload [discriminator = msgid] {
    Inner only;
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "env_msgid_missing.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("envelope_msgid_discriminator_without_msgid", result, expected_reject=True,
            expected_msg="not all fields are messages with msgid")


def test_invalid_discriminator_value() -> None:
    """An envelope with an unknown `discriminator` value must be rejected."""
    proto = """\
package invalid_disc_test;

message Inner @2 {
  uint32 v;
}

message Outer @1 [envelope] {
  oneof payload [discriminator = bogus] {
    Inner only;
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "invalid_disc.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("invalid_discriminator_value", result, expected_reject=True,
            expected_msg="invalid discriminator 'bogus'")


def test_message_extensions_with_oneof_rejected() -> None:
    """Message-level extensions_start + oneof breaks the trailing-extension wire model."""
    proto = """\
package ext_oneof_test;

struct SubA {
  uint8 a;
}

message Foo @1 {
  uint8 head;

  extensions {
    uint32 ext_field;
  }

  oneof payload [discriminator = field_order] {
    SubA sub_a;
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "ext_oneof.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("message_extensions_with_oneof", result, expected_reject=True,
            expected_msg="cannot be combined with oneof")


def test_oneof_level_extensions_still_allowed() -> None:
    """extensions_start INSIDE a oneof (extension variants) must remain valid."""
    proto = """\
package ext_oneof_ok_test;

struct SubA {
  uint8 a;
}

struct SubB {
  uint16 b;
}

message Foo @1 {
  uint8 head;

  oneof payload [discriminator = field_order] {
    SubA sub_a;
    extensions {
      SubB sub_b;
    }
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "ext_oneof_ok.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("oneof_level_extensions_allowed", result, expected_reject=False)


# ---------------------------------------------------------------------------
# Field default values (type name = value;)
# ---------------------------------------------------------------------------

def test_default_wrong_literal_type() -> None:
    """A bool literal default on an integer field must be rejected."""
    proto = """\
package default_wrong_type_test;

message Foo @1 {
  uint8 a = true;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "default_wrong_type.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("default_wrong_literal_type", result, expected_reject=True,
            expected_msg="must be an integer")


def test_default_integer_overflow() -> None:
    """An out-of-range integer default must be rejected."""
    proto = """\
package default_overflow_test;

message Foo @1 {
  uint8 a = 999;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "default_overflow.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("default_integer_overflow", result, expected_reject=True,
            expected_msg="out of range")


def test_default_unknown_enum_value() -> None:
    """A default naming an enum member that doesn't exist must be rejected."""
    proto = """\
package default_unknown_enum_test;

enum Mode {
  IDLE = 0;
  ACTIVE = 1;
}

message Foo @1 {
  Mode a = UNKNOWN;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "default_unknown_enum.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("default_unknown_enum_value", result, expected_reject=True,
            expected_msg="is not a member of enum")


def test_default_string_exceeds_size() -> None:
    """A string default longer than the field's `size` must be rejected."""
    proto = """\
package default_string_too_long_test;

message Foo @1 {
  fixed_string<4> a = "toolong";
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "default_string_too_long.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("default_string_exceeds_size", result, expected_reject=True,
            expected_msg="exceeds size")


def test_default_on_repeated_field_rejected() -> None:
    """A scalar default on an array field must be rejected."""
    proto = """\
package default_repeated_test;

message Foo @1 {
  array<uint8, 2> a = 1;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "default_repeated.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("default_on_repeated_field", result, expected_reject=True,
            expected_msg="must be an array literal")


def test_default_on_message_field_rejected() -> None:
    """A scalar default on a struct-typed field must be rejected."""
    proto = """\
package default_message_field_test;

struct Sub {
  uint8 x;
}

message Foo @1 {
  Sub a = 1;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "default_message_field.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("default_on_message_field", result, expected_reject=True,
            expected_msg="must be a struct value")


def test_default_on_oneof_field_rejected() -> None:
    """A default on a oneof variant must be rejected."""
    proto = """\
package default_oneof_field_test;

message Foo @1 {
  oneof payload {
    uint8 a = 5;
    uint8 b;
  }
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "default_oneof_field.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("default_on_oneof_field", result, expected_reject=True,
            expected_msg="oneof variants cannot have default values")


def test_default_valid_accepted() -> None:
    """A well-formed set of defaults across supported types must be accepted."""
    proto = """\
package default_valid_test;

enum Mode {
  IDLE = 0;
  ACTIVE = 1;
}

message Foo @1 {
  uint32 a = 1000;
  bool b = true;
  Mode c = ACTIVE;
  fixed_string<16> d = "device";
  float e = 1.5;
  int8 f = -5;
}
"""
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "default_valid.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report("default_valid_accepted", result, expected_reject=False)


# ---------------------------------------------------------------------------
# Reserved message ids: message id 0 (package 0) carries struct-frame system
# messages, so the low byte of every effective id must be non-zero
# ---------------------------------------------------------------------------

import pytest  # noqa: E402


@pytest.mark.parametrize("package,msg_id,expected", [
    ("package reserved_id_test;", 0, "message id 0 is reserved"),
    ("package reserved_id_test @2;", 0, "message id 0 is reserved"),
    # Without a package id, 256 would be package byte 1 / message byte 0 on Bulk/Network.
    ("package reserved_id_test;", 256, "id 256 = package byte 1, message byte 0"),
    ("package reserved_id_test;", 512, "id 512 = package byte 2, message byte 0"),
])
def test_reserved_message_id_rejected(package, msg_id, expected) -> None:
    proto = f"{package}\n\nmessage Foo @{msg_id} {{\n  uint8 a;\n}}\n"
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "reserved_id.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report(f"reserved_message_id_{msg_id}", result, expected_reject=True, expected_msg=expected)
    assert "SF0349" in _output(result)


@pytest.mark.parametrize("package,msg_id", [
    ("package reserved_id_test;", 1),
    ("package reserved_id_test;", 257),
    ("package reserved_id_test;", 65535),
    ("package reserved_id_test @2;", 255),
])
def test_ids_with_a_non_zero_low_byte_accepted(package, msg_id) -> None:
    proto = f"{package}\n\nmessage Foo @{msg_id} {{\n  uint8 a;\n}}\n"
    with tempfile.TemporaryDirectory() as tmp:
        sf = Path(tmp) / "id_ok.sf"
        sf.write_text(proto)
        result = _run(str(sf))
    _report(f"message_id_{msg_id}_accepted", result, expected_reject=False)
