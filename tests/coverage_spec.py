"""Single source of truth for the Test Coverage reference document.

This module holds the *semantic* coverage data (which feature is tested in
which language, plus curated notes).  The renderer in
``tests/gen_test_coverage.py`` walks ``tests/`` and the generator's feature set
to validate this spec (catching drift such as a referenced test file that no
longer exists or a generator CLI flag that the spec forgot about) and then
emits ``docs/src/content/docs/reference/test-coverage.md``.

Keeping the data here -- rather than hand-editing the rendered Markdown -- is
what lets the ``--check`` mode guarantee the published table stays honest.

Coverage symbols
----------------
``✅`` tested, ``⚠️`` partially tested, ``❌`` not tested, ``N/A`` not
applicable, ``—`` self/diagonal cell.
"""

from __future__ import annotations

# Languages tracked across the coverage matrices, in column order.
LANGS = ["C", "C++", "Python", "TS", "JS", "C#", "Rust"]

# Coverage symbols that represent a *gap* and therefore get triaged.
GAP_SYMBOLS = {"❌", "⚠️"}

DESCRIPTION = (
    "Maps every feature, message type, profile, and error path to its test "
    "coverage across all languages."
)

INTRO = (
    "This document maps every feature, message type, frame profile, and error "
    "path to its test coverage. Each row cross-references the actual test "
    "files in `tests/`.\n\n"
    "**This file is generated** by `tests/gen_test_coverage.py` from "
    "`tests/coverage_spec.py`. Do not edit it by hand -- update the spec and "
    "re-run the generator (`python tests/gen_test_coverage.py`). CI runs the "
    "generator in `--check` mode so the published table cannot drift from the "
    "tests that actually exist on disk."
)

LEGEND = [
    ("✅", "Tested"),
    ("⚠️", "Partially tested"),
    ("❌", "Not tested"),
    ("N/A", "Not applicable to this language"),
]


def _row(label, cells, notes=""):
    """Build a language-matrix row.

    ``cells`` maps a subset of :data:`LANGS` to coverage symbols; any language
    not present defaults to an empty string (rendered as a blank cell).
    """
    return {"label": label, "cells": cells, "notes": notes}


def _full(label, symbol, notes=""):
    """A matrix row where every tracked language shares the same symbol."""
    return _row(label, {lang: symbol for lang in LANGS}, notes)


# ---------------------------------------------------------------------------
# Section model
# ---------------------------------------------------------------------------
# Each section is a dict with:
#   number:   section number used for stable triage IDs
#   title:    human heading (without the leading number)
#   intro:    optional Markdown rendered before the tables
#   tables:   list of tables. Each table is a dict with
#               header:    column label for the first ("row") column
#               columns:   the value columns (usually LANGS, or custom)
#               lang_cols: subset of columns considered for triage (gaps)
#               rows:      list produced by _row()/_full()
#               caption:   optional Markdown rendered after the table
#   notes:    optional list of Markdown blockquote/prose blocks after tables

SECTIONS = [
    {
        "number": "1",
        "title": "Code Generation (Generator Smoke Tests)",
        "intro": (
            "These tests verify that `python -m struct_frame` generates valid, "
            "compilable output. They are exercised implicitly by every "
            "compile-and-run test."
        ),
        "tables": [
            {
                "header": "Feature",
                "columns": LANGS + ["Notes"],
                "lang_cols": LANGS,
                "rows": [
                    _full("Generate from single proto", "✅",
                          "All test suites exercise generation"),
                    _full("Generate from imported proto", "✅",
                          "`pkg_test_messages.sf` imports `pkg_test_a.sf`"),
                    _row("Multi-package generation",
                         {"C": "✅", "C++": "✅", "Python": "✅", "TS": "✅",
                          "JS": "✅", "C#": "✅", "Rust": "✅"},
                         "`pkg_test_messages.sf` + `pkg_test_a.sf`; Rust covered by "
                         "round-trip tests (`test_roundtrip_pkg_test_messages.rs`, "
                         "`test_roundtrip_pkg_test_a.rs`)"),
                    _row("`--equality` flag",
                         {"C": "✅", "C++": "✅", "Python": "✅", "TS": "✅",
                          "JS": "✅", "C#": "✅", "Rust": "✅"},
                         "Verified by `tests/test_equality.py` (C `*_equals()`, "
                         "C++ `operator==`, Python `__eq__`/`__ne__`, "
                         "TS/JS `equals()`, C# `Equals()`/`==`, Rust `PartialEq` derive)"),
                    _full("`--generate_tests` flag", "✅",
                          "Exercised by the Round-trip Tests phase for all seven targets"),
                    _row("`--validate` flag",
                         {"C": "✅", "C++": "✅", "Python": "✅", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"},
                         "Verified by `tests/test_validate_flag.py` (success path, "
                         "no-output guarantee, failure path)"),
                    _row("`--no_packed` flag",
                         {"C": "✅", "C++": "✅", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"},
                         "Verified by `tests/test_no_packed.py` (CLI generation, "
                         "absence of `#pragma pack`, round-trip parity)"),
                    _full("Command line: `--lang`, `--out`, `--config`, `--quiet`, `--py-package`", "✅",
                          "Verified by `tests/test_cli.py` (old and new option spellings give "
                          "identical output, `--out` layout, `structframe.toml` merging and "
                          "path resolution, catalog location, usage errors exit 2 on stderr, "
                          "`--version`, repeated `main()` calls in one process, the Python output package and "
                          "its rejected names). "
                          "Generator-level: the language does not affect the CLI"),
                    _full("Hash / `--force` caching", "✅",
                          "Verified by `tests/test_caching.py` (hash file creation, "
                          "skip-on-match, `--force` bypass, structural change invalidation, "
                          "documentation-only changes (leading, trailing and file-header "
                          "comments) regenerate, field/oneof-variant order invalidates, "
                          "files unchanged apart from the version stamp and identical runtime "
                          "files are not rewritten, `--force` rewrites them). "
                          "Generator-level: exercised through the Python and C++ "
                          "outputs only; the cache key does not depend on the language"),
                    _full("Comment ownership (file / leading / trailing docs)", "✅",
                          "Verified by `tests/test_doc_ownership.py` (file headers are not "
                          "attached to the first declaration; leading comments document the "
                          "next declaration; trailing comments document the preceding one). "
                          "Generated output is checked for C++, C#, Rust, TypeScript, "
                          "Python and GraphQL; C and JavaScript output is not asserted"),
                    _full("Stable, dependency-aware output order", "✅",
                          "Verified by `tests/test_output_ordering.py` (declaration order, "
                          "file split and import order do not change generated output; "
                          "oneof variant and field order is preserved)"),
                    _row("Acronym-aware identifier conversion",
                         {"C": "✅", "C++": "✅", "Python": "✅", "TS": "✅",
                          "JS": "✅", "C#": "✅", "Rust": "✅"},
                         "Verified by `tests/test_naming.py` (exact C++, C#, TypeScript, C, "
                         "Python, Rust and JavaScript names for `BleMCuHost`, `BleHost`, "
                         "`GateCurrent`)"),
                    _row("`--name_overrides` flag",
                         {"C": "✅", "C++": "✅", "Python": "✅", "TS": "✅",
                          "JS": "✅", "C#": "✅", "Rust": "✅"},
                         "Verified by `tests/test_naming.py` (per-language and `all` overrides, "
                         "wire format unchanged, cache invalidation, error handling)"),
                    _row("One header per type (`<package>/<Type>.h(pp)`)",
                         {"C": "✅", "C++": "✅", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"},
                         "Verified by `tests/test_split_headers.py` (layout and includes, every "
                         "header compiles on its own, an edit rewrites only the affected headers, "
                         "names differing only in case rejected)"),
                    _full("`legacy_name` attribute (renamed types keep magic bytes)", "✅",
                          "Verified by `tests/test_legacy_name.py` (embedders' magic bytes and "
                          "`WIRE_HASH` unchanged, envelope payloads, chained renames, `diff` "
                          "pairing, generation hash, `fmt`). Generator-level: the magic bytes "
                          "are computed once for every language"),
                    _full("`diff` subcommand (wire-compatibility check)", "✅",
                          "Verified by `tests/test_schema_diff.py` (message IDs, magic bytes, "
                          "field types/numbers, enum values, extensions, order-sensitive oneof "
                          "variants, source-only renames, enum scope moves, file moves, exit "
                          "codes, snapshots). Generator-level (Python); not a per-runtime "
                          "feature. Related regression tests: "
                          "`tests/test_generator_regressions.py`"),
                ],
            },
        ],
    },
    {
        "number": "2",
        "title": "Proto Field Types",
        "intro": (
            "Test file references:\n"
            "- C: `tests/c/include/standard_messages.h`\n"
            "- C++: `tests/cpp/include/standard_messages.hpp`\n"
            "- Python: `tests/py/include/standard_messages.py`\n"
            "- TS/JS: `tests/ts/include/standard_messages.ts` / "
            "`tests/js/include/standard_messages.js`\n"
            "- C#: `tests/csharp/include/StandardMessages.cs`\n"
            "- Rust: `tests/rust/src/main.rs`\n\n"
            "Proto source: `tests/proto/test_messages.sf` (`BasicTypesMessage`, "
            "`ComprehensiveArrayMessage`, `SerializationTestMessage`)"
        ),
        "tables": [
            {
                "header": "Type",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "2.1 Primitive Types",
                "rows": [_full(t, "✅") for t in (
                    "`int8`", "`int16`", "`int32`", "`int64`", "`uint8`",
                    "`uint16`", "`uint32`", "`uint64`", "`float`", "`double`",
                    "`bool`")],
            },
            {
                "header": "Type",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "2.2 String Types",
                "rows": [
                    _full("Fixed string (`size=N`)", "✅"),
                    _full("Variable string (`max_size=N`)", "✅"),
                ],
            },
            {
                "header": "Type",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "2.3 Arrays",
                "rows": [
                    _full("Fixed array of primitives", "✅"),
                    _full("Bounded array of primitives", "✅"),
                    _full("Fixed array of strings", "✅"),
                    _full("Bounded array of strings", "✅"),
                    _full("Fixed array of enums", "✅"),
                    _full("Bounded array of enums", "✅"),
                    _full("Fixed array of nested messages", "✅"),
                    _full("Bounded array of nested messages", "✅"),
                ],
                "caption": "Test file: `ComprehensiveArrayMessage` in "
                           "`tests/proto/test_messages.sf`",
            },
            {
                "header": "Feature",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "2.4 Enums",
                "rows": [
                    _full("Enum definition and serialization", "✅"),
                    _full("Enum to string conversion", "✅"),
                ],
                "caption": (
                    "> **C/C++:** `tests/test_proto_field_types.py` compiles and "
                    "runs a C/C++ binary that calls `{Pkg}{Enum}_to_string()` / "
                    "`{Enum}_to_string()`. **Python:** `.name` attribute verified "
                    "in the same standalone test. **TS/JS:** reverse-mapping "
                    "(`Priority[Priority.High]` / key-lookup) verified in "
                    "`test_standard.ts/.js`. **C#:** `Priority.HIGH.ToString()` "
                    "verified in `test_standard.cs`. **Rust:** "
                    "`format!(\"{:?}\", Priority::HIGH)` verified in "
                    "`tests/rust/src/main.rs`."
                ),
            },
            {
                "header": "Feature",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "2.5 Nested Messages",
                "rows": [_full("Nested struct round-trip", "✅")],
            },
            {
                "header": "Feature",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "2.6 Oneof / Union Types",
                "rows": [
                    _full("`oneof` with `msgid` discriminator", "✅"),
                    _full("`oneof` with `field_order` discriminator", "✅"),
                    _full("`oneof` with `discriminator = none`", "✅"),
                    _full("Multiple `oneof` fields in one message", "✅"),
                    _full("Envelope messages (`is_envelope`)", "✅"),
                    _row(
                        "Discriminator (not declaration order) selects the "
                        "serialized union payload",
                        {"C": "N/A", "C++": "N/A", "Python": "N/A", "TS": "N/A",
                         "JS": "N/A", "C#": "✅", "Rust": "N/A"},
                    ),
                    _row(
                        "`oneof` with `option variable = true` decoded in both "
                        "the wire layout and the minimal-profile fixed layout",
                        {"C": "N/A", "C++": "✅", "Python": "✅", "TS": "✅",
                         "JS": "✅", "C#": "✅", "Rust": "✅"},
                    ),
                ],
                "caption": (
                    "> **All gaps closed.** `discriminator = none` and "
                    "multi-oneof encode/decode tested in all 7 languages: Python "
                    "via `tests/test_proto_field_types.py`; C and C++ via "
                    "compiled binaries in the same file; TS/JS via "
                    "`checkDiscriminatorNone()`/`checkMultiOneof()` in their "
                    "standard test helpers; C# via "
                    "`CheckDiscriminatorNone()`/`CheckMultiOneof()` in "
                    "`tests/csharp/include/StandardMessages.cs`; Rust via the "
                    "`test_oneof_special` runner in `tests/rust/src/main.rs`. "
                    "A standalone `test_oneof_special.*` runner (same scenarios: "
                    "`NoneDiscriminatorMessage`, `MultiOneofMessage`) now also "
                    "exists for C++, Python, TS, JS, and C# alongside Rust's; C "
                    "is N/A (no generated oneof accessors).\n\n"
                    "> **Payload selection.** Only C# can hold more than one "
                    "union member at once -- they are separate nullable "
                    "properties, and a variant whose type carries schema "
                    "defaults is constructed eagerly -- so only there can "
                    "serialization pick the wrong one. `DefaultedOneofEnvelope` "
                    "in `tests/csharp/test_oneof_special.cs` covers all three C# "
                    "serialization paths (fixed/MAX_SIZE, `SerializeTo` into a "
                    "reused buffer, and both variable-length forms). Elsewhere "
                    "the union is a single storage location (C/C++/Rust union, "
                    "TS/JS payload buffer, Python `_which` key), so there is no "
                    "non-active member to pick by mistake.\n\n"
                    "> **Variable oneof decode.** A `oneof` with `option variable "
                    "= true` puts a uint16 length prefix in front of the union "
                    "payload that the fixed (MAX_SIZE) layout does not have, so "
                    "its largest variant produces a wire frame exactly MAX_SIZE "
                    "bytes long — the same length as the fixed layout a minimal "
                    "profile (no length field) sends. Only the framing profile "
                    "can tell the two layouts apart, so the auto decode path "
                    "resolves that length as the fixed layout and a max-length "
                    "wire frame is decoded explicitly (`mode=\"wire\"` in TS/JS, "
                    "`DeserializeVariable()` in C#, `_deserialize_variable()` in "
                    "Python). Each `test_oneof_special` runner round-trips "
                    "`VariableOneofMessage` in the wire layout at that exact "
                    "length plus the minimal-profile fixed layout through the "
                    "auto path. C is N/A: it already skips the length check for "
                    "every message with a oneof, and has no generated oneof "
                    "accessors to test with."
                ),
            },
            {
                "header": "Option",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "2.7 Message Options",
                "rows": [
                    _full("`msgid`", "✅"),
                    _full("`variable = true`", "✅"),
                    _full("`pkgid` (package ID)", "✅"),
                    _full("`is_envelope`", "✅"),
                    _row("`flatten`",
                         {"C": "✅", "C++": "N/A", "Python": "✅", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"}),
                ],
                "caption": (
                    "> **C/Python `flatten`:** Verified by "
                    "`tests/test_proto_field_types.py` -- Python `to_dict()` "
                    "inlines inner fields. Only Python `to_dict()` and GraphQL flatten; the "
                    "other languages keep the nested field and have no flatten test. "
                    "**Envelope round-trips:** a `test_envelope_sdk.*` "
                    "runner tests `CommandEnvelope` (msgid discriminator) and "
                    "`RawDataEnvelope` (field_order discriminator) round-trips "
                    "in C++, Python, TS, JS, C#, and Rust (`tests/rust/src/main.rs`); "
                    "C is N/A (no SDK)."
                ),
            },
        ],
    },
    {
        "number": "3",
        "title": "Frame Profiles",
        "tables": [
            {
                "header": "Profile",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "3.1 Standard Test Suite (`test_standard.*`)",
                "intro": "Tests all five profiles with a standard set of messages.",
                "rows": [
                    _full("`profile_standard`", "✅"),
                    _full("`profile_sensor`", "✅"),
                    _full("`profile_ipc`", "✅"),
                    _full("`profile_bulk`", "✅"),
                    _full("`profile_network`", "✅"),
                ],
                "caption": "Files: `tests/{c,cpp,py,ts,js,csharp,rust}/test_standard.*`",
            },
            {
                "header": "Feature",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "3.2 Extended Test Suite (`test_extended.*`)",
                "intro": "Tests extended message IDs (> 255) requiring Bulk/Network profiles.",
                "rows": [
                    _full("Extended msg ID (> 255) + `profile_bulk`", "✅"),
                    _full("Extended msg ID (> 255) + `profile_network`", "✅"),
                    _full("Payload > 255 bytes", "✅"),
                ],
                "caption": (
                    "Files: `tests/{c,cpp,py,ts,js,csharp,rust}/test_extended.*`  \n"
                    "Proto: `tests/proto/extended_messages.sf`"
                ),
            },
            {
                "header": "Feature",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "3.3 Variable-Flag Test Suite (`test_variable_flag.*`)",
                "intro": "Tests `option variable = true` truncation behaviour with `profile_bulk`.",
                "rows": [
                    _full("`variable = true` truncation", "✅"),
                    _full("Single bounded array truncation", "✅"),
                    _full("Nested variable struct (variable parent + nested "
                          "struct with variable fields)", "✅"),
                    _full("Multiple bounded arrays truncation", "✅"),
                    _full("Mixed fixed + variable fields", "✅"),
                ],
                "caption": "Files: `tests/{c,cpp,py,ts,js,csharp,rust}/test_variable_flag.*`",
            },
            {
                "header": "Feature",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "3.4 Profiling / Performance Tests",
                "rows": [
                    _row("Encode/decode throughput",
                         {"C": "N/A", "C++": "✅", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"},
                         "Measured and printed; nothing asserts on the timings"),
                    _row("Packed vs unpacked struct comparison",
                         {"C": "N/A", "C++": "✅", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"}),
                ],
                "caption": (
                    "Files: `tests/cpp/test_profiling.cpp`, "
                    "`tests/cpp/test_profiling_generated.cpp`\n\n"
                    "> Direct in-suite profiling assertions only exist for C++. "
                    "The multi-language benchmarks under `tests/benchmarks/` are "
                    "enforced separately: `benchmark-regression.yml` compares base "
                    "and head on one runner and fails on a confirmed regression."
                ),
            },
            {
                "header": "Profile",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "3.5 Per-Message Round-trip Tests (`test_roundtrip_<pkg>.*`)",
                "intro": (
                    "Generated by `--generate_tests` and run by the **Round-trip "
                    "Tests** phase of `tests/run_tests.py`. For every message in "
                    "every `.sf` file (including messages with a `oneof`, whose "
                    "first variant is selected through its discriminator), "
                    "fields are populated with deterministic "
                    "dummy values, the message is encoded through every frame "
                    "profile, decoded via the streaming reader, and compared "
                    "against the original. (msg, profile) pairs that are "
                    "intentionally incompatible (e.g. `MSG_ID > 255` on a profile "
                    "without `pkg_id`, or payload exceeding `Config::max_payload`) "
                    "are reported as **skipped** rather than failures."
                ),
                "rows": [
                    _full("`profile_standard` round-trip", "✅"),
                    _full("`profile_sensor` round-trip", "✅"),
                    _full("`profile_ipc` round-trip", "✅"),
                    _full("`profile_bulk` round-trip", "✅"),
                    _full("`profile_network` round-trip", "✅"),
                ],
                "caption": (
                    "Generated files: "
                    "`tests/generated/<lang>/test_roundtrip_<pkg>.{c,cpp,py,ts,js,cs,rs}` "
                    "for all seven targets."
                ),
            },
            {
                "header": "Feature",
                "columns": LANGS + ["Notes"],
                "lang_cols": LANGS,
                "subtitle": "3.4 System Messages (message id 0)",
                "intro": (
                    "struct-frame's own messages (`sf_system.sf`) as message id 0 of any "
                    "profile; see conformance § 9."
                ),
                "rows": [
                    _full("Known-answer frames (encode, all five profiles and a custom Tiny + Default)", "✅",
                          "Spec encoder + Python in `tests/test_system_frames.py`; the other "
                          "runtimes in `tests/test_system_frames_runtimes.py` (TS through the "
                          "compiled JS)"),
                    _full("Byte-at-a-time decode with delivery", "✅",
                          "`tests/test_system_frames_runtimes.py`"),
                    _full("Hidden by default / delivered on request, mixed streams", "✅",
                          "`test_system_frames_in_streams` in `tests/test_stream_cross_lang.py` "
                          "(all profiles, chunks 1/13/512, garbage, rejected id-0 frames, CRC "
                          "failures, sequence gaps, a truncated system message)"),
                    _full("Rejected id-0 frames, CRC failure, shared sequence space", "✅",
                          "Counters compared across runtimes in `tests/test_stream_cross_lang.py`; "
                          "every case in `tests/test_system_frames.py`"),
                    _full("Encode refusals (tail on a length-less profile, over the tail limit, "
                          "unknown message)", "✅",
                          "`test_encode_refuses_what_the_wire_cannot_carry`, "
                          "`test_largest_tail_round_trips` (Python); `test_*_runtime_encode_refusals` "
                          "in `tests/test_system_frames_runtimes.py` (the other runtimes)"),
                    _row("Reserved message ids (`@0`, low byte 0) rejected (`SF0349`)",
                         {"C": "✅", "C++": "✅", "Python": "✅", "TS": "✅",
                          "JS": "✅", "C#": "✅", "Rust": "✅"},
                         "Generator check, language independent: "
                         "`test_reserved_message_id_rejected` in "
                         "`tests/test_generator_validation.py`"),
                    _full("Golden files (`tests/golden/*system*`)", "✅",
                          "`tests/check_golden.py`; decoded by every runtime in "
                          "`test_system_frame_goldens_decode_everywhere`"),
                    _row("Compile-time opt-out (`SF_DISABLE_SYSTEM_FRAMES`)",
                         {"C": "✅", "C++": "✅", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"},
                         "`test_c_runtime_compiles_without_system_frames`, "
                         "`test_cpp_runtime_compiles_without_system_frames`"),
                    _full("Built-in code in sync with `sf_system.sf`", "✅",
                          "`tests/test_builtin_sync.py` (`python -m struct_frame.builtin --check`, "
                          "field names, tail lists, info tables, Wireshark table)"),
                ],
            },
            {
                "header": "Feature",
                "columns": LANGS + ["Notes"],
                "lang_cols": LANGS,
                "subtitle": "3.5 Node and Heartbeat (`SystemNode`)",
                "intro": (
                    "The sans-IO link endpoint and its heartbeat service; see conformance § 9.5 "
                    "and `tests/node/README.md`."
                ),
                "rows": [
                    _full("Heartbeat cadence (no drift, no burst), LinkStats every N", "✅",
                          "Node scripts `cadence`, `link_stats` in `tests/test_node_cross_lang.py`; "
                          "`tests/test_system_node.py`"),
                    _full("Peer table: up/down at the exact k x interval boundary, restart by "
                          "counter and by uptime, lost heartbeats, state change, schema mismatch, "
                          "full table", "✅",
                          "Scripts `timeout_boundary`, `restarts`, `state_and_schema`, `full_table`"),
                    _full("Wrap-safe time and counters (2^32)", "✅",
                          "Script `wraps`; Hypothesis properties in `tests/test_system_node.py`"),
                    _full("Combined wire hash: the generated root value and each runtime's "
                          "combine helper (conformance § 9.4)", "✅",
                          "`tests/test_combined_wire_hash.py`"),
                    _full("Shared transmit/receive sequence, write failure, profiles without "
                          "ids, IPC, corrupted and split frames", "✅",
                          "Scripts `shared_sequence`, `write_failure`, `no_ids`, `ipc`, "
                          "`corrupted`, `chunked`"),
                    _full("Real processes through a faulty relay (drop, duplicate, reorder, "
                          "delay, corrupt, blackhole, restart)", "✅",
                          "`tests/test_relay_harness.py` with `tests/harness/relay.py`; each "
                          "language's harness against Python's and its own"),
                ],
            },
            {
                "header": "Feature",
                "columns": LANGS + ["Notes"],
                "lang_cols": LANGS,
                "subtitle": "3.6 Latency and Link Tests",
                "intro": (
                    "Ping/Pong latency and link-test sessions; see conformance § 9.6-9.7 and "
                    "the Latency and Link Tests page."
                ),
                "rows": [
                    _full("Ping responder (echoed padding, max_tail, addressing, off switch)", "✅",
                          "Node scripts `ping_responder`, `ping_ipc`"),
                    _row("Latency probe (percentiles, mean, jitter, loss, late)",
                         {"C": "N/A", "C++": "✅", "Python": "✅", "TS": "✅", "JS": "✅",
                          "C#": "✅", "Rust": "✅"},
                         "Scripts `latency_probe`, `latency_wrap`; `tests/test_link_test.py`"),
                    _full("PRBS known answers", "✅",
                          "Script `prbs_vectors`; `tests/test_link_test.py` (independent spec copy)"),
                    _full("Link-test responder: UPLINK counting and report, DOWNLINK pacing and "
                          "retry, ECHO, BUSY/TOO_LARGE/UNSUPPORTED, idle end", "✅",
                          "Scripts `linktest_*_responder`, `linktest_start_answers`"),
                    _row("Link-test initiator (all modes, failed start)",
                         {"C": "N/A", "C++": "✅", "Python": "✅", "TS": "✅", "JS": "✅",
                          "C#": "✅", "Rust": "✅"},
                         "Scripts `linktest_initiator_*`"),
                    _full("Exact counting incl. the 256-number window edge", "✅",
                          "Script `linktest_uplink_responder`; Hypothesis property in "
                          "`tests/test_link_test.py`"),
                    _row("Initiators against the Python and C responders through the relay",
                         {"C": "N/A", "C++": "✅", "Python": "✅", "TS": "N/A", "JS": "✅",
                          "C#": "✅", "Rust": "✅"},
                         "`test_latency_through_the_relay`, `test_link_test_through_the_relay`, "
                         "`test_link_test_counts_a_faulty_link`"),
                    _row("`struct-frame link-test` CLI (stdio, TCP, UDP, WebSocket, serial PTY, "
                         "JSON schema, exit codes, wheel)",
                         {"C": "N/A", "C++": "N/A", "Python": "✅", "TS": "N/A", "JS": "N/A",
                          "C#": "N/A", "Rust": "N/A"},
                         "`tests/test_link_cli.py` (the PTY test runs on Linux)"),
                ],
            },
        ],
    },
    {
        "number": "4",
        "title": "Cross-Language Compatibility Matrix",
        "intro": (
            "The test runner establishes cross-language wire compatibility via a "
            "C++-anchored hub, not by literally running every encoder against every "
            "decoder: each language (1) encodes a frame to its own file, (2) that "
            "file is byte-compared against the C++ reference encoding and decoded "
            "by the C++ decoder, and (3) every language decodes the C++ reference "
            "bytes. Because step (2) proves each language's bytes are byte-identical "
            "to the C++ reference, and step (3) proves every language can decode "
            "those reference bytes, any two languages are transitively guaranteed "
            "to interoperate without ever being executed back-to-back. See "
            "`_validate_encoded_file`/`_run_decode` in `tests/run_tests.py`."
        ),
        "tables": [
            {
                "header": "Encoder \\ Decoder",
                "columns": LANGS,
                "lang_cols": [],  # diagonal/cross matrix, not triaged per-cell
                "rows": [
                    _row("C", {"C": "—", "C++": "✅", "Python": "✅", "TS": "✅",
                               "JS": "✅", "C#": "✅", "Rust": "✅"}),
                    _row("C++", {"C": "✅", "C++": "—", "Python": "✅", "TS": "✅",
                                 "JS": "✅", "C#": "✅", "Rust": "✅"}),
                    _row("Python", {"C": "✅", "C++": "✅", "Python": "—", "TS": "✅",
                                    "JS": "✅", "C#": "✅", "Rust": "✅"}),
                    _row("TypeScript", {"C": "✅", "C++": "✅", "Python": "✅",
                                        "TS": "—", "JS": "✅", "C#": "✅", "Rust": "✅"}),
                    _row("JavaScript", {"C": "✅", "C++": "✅", "Python": "✅",
                                        "TS": "✅", "JS": "—", "C#": "✅", "Rust": "✅"}),
                    _row("C#", {"C": "✅", "C++": "✅", "Python": "✅", "TS": "✅",
                                "JS": "✅", "C#": "—", "Rust": "✅"}),
                    _row("Rust", {"C": "✅", "C++": "✅", "Python": "✅", "TS": "✅",
                                  "JS": "✅", "C#": "✅", "Rust": "—"}),
                ],
                "caption": "Cross-platform testing is driven by the "
                           "encode/validate/decode matrix phases in "
                           "`tests/run_tests.py`.",
            },
        ],
    },
    {
        "number": "5",
        "title": "Error Handling / Negative Tests",
        "intro": (
            "Test files: `tests/{c,cpp,py,ts,js,csharp,rust}/test_negative.*`\n\n"
            "See `tests/NEGATIVE_TESTS.md` for full scenario descriptions.\n\n"
            "All 42 scenarios below (the 33 uniform scenarios, 4 "
            "package-corruption scenarios, and 5 status/diagnostics "
            "scenarios) are registered identically in every language's "
            "`test_negative.*` file, covering corruption handling, the "
            "`tryNext` drain contract, diagnostic counters (unified semantics "
            "in buffer and stream mode), minimal-profile resync, and a "
            "chunk-boundary split sweep."
        ),
        "tables": [
            {
                "header": "Error Scenario (test name)",
                "columns": LANGS,
                "lang_cols": LANGS,
                "rows": [_full(s, "✅") for s in (
                    "Buffer mode: CRC failure counters",
                    "Buffer mode: Sequence gap counted",
                    "Buffer mode: garbage prefix partial recovers",
                    "Buffer mode: oversized length recovers",
                    "Buffer mode: recovers after CRC failure",
                    "Buffer reader: skips CRC-failed frame",
                    "Bulk profile: Corrupted CRC",
                    "Bulk profile: Corrupted msg_id low byte",
                    "Bulk profile: Corrupted pkg_id",
                    "Corrupted CRC detection",
                    "Corrupted length field detection",
                    "Cross-package message rejection",
                    "Diagnostics: CRC failure counter",
                    "Diagnostics: Length error counter",
                    "Diagnostics: Reset diagnostics",
                    "Diagnostics: Sequence gap counter",
                    "Diagnostics: Sync recovery counter",
                    "Invalid message ID rejection",
                    "Invalid start bytes detection",
                    "IPC buffer: unknown msg_id advances one byte",
                    "Minimal profile: Truncated frame",
                    "Multiple frames: CRC error then valid frame",
                    "Multiple frames: Corrupted middle frame",
                    "Network profile: Corrupted pkg_id",
                    "Network profile: SysId/CompId corruption",
                    "Partial frame across buffer boundary",
                    "Sensor buffer: unknown msg_id resync",
                    "Split sweep: two frames at every boundary",
                    "Split-buffer: CRC error status preserved",
                    "Status: CRC_FAILURE on bad checksum",
                    "Status: SYNC_RECOVERY on forced resync",
                    "Stream mode: recovers after garbage prefix",
                    "Streaming: Corrupted CRC detection",
                    "Streaming: Garbage data handling",
                    "Streaming: two frames byte-by-byte",
                    "TryNext drain: CRC/resync + valid",
                    "TryNext partial pending contract",
                    "Truncated frame detection",
                    "Zero-length buffer handling",
                    "Buffer mode: invalid result carries diagnostics",
                    "Status: COLLECTING during frame reception",
                    "Status: WAITING_FOR_START before first byte")],
            },
        ],
    },
    {
        "number": "6",
        "title": "SDK Classes",
        "tables": [
            {
                "header": "Class",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "6.1 Encoders / Writers",
                "rows": [
                    _row("`BufferWriter<Config>` / `buffer_writer_t`",
                         {"C": "✅", "C++": "✅", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"}),
                    _full("`ProfileStandardWriter`", "✅"),
                    _full("`ProfileSensorWriter`", "✅"),
                    _full("`ProfileIpcWriter`", "✅"),
                    _full("`ProfileBulkWriter`", "✅"),
                    _full("`ProfileNetworkWriter`", "✅"),
                    _row("`FrameEncoder<TProfile>`",
                         {"C": "N/A", "C++": "N/A", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "✅", "Rust": "N/A"}),
                    _row("`FrameEncoderWithCrc` / `FrameEncoderMinimal`",
                         {"C": "N/A", "C++": "✅", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"}),
                ],
                "caption": (
                    "> **Closed.** `FrameEncoderWithCrc` and "
                    "`FrameEncoderMinimal` now have 15 direct unit tests across "
                    "all five profiles in `tests/cpp/test_sdk_units.cpp`."
                ),
            },
            {
                "header": "Class",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "6.2 Parsers / Readers",
                "rows": [
                    _row("`BufferReader<Config>` / `buffer_reader_t`",
                         {"C": "✅", "C++": "✅", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"}),
                    _full("`AccumulatingReader<Config>` (buffer mode)", "✅"),
                    _full("`AccumulatingReader<Config>` (stream/byte mode)", "✅"),
                    _full("`ProfileStandardAccumulatingReader`", "✅"),
                    _row("`BufferParserWithCrc`",
                         {"C": "N/A", "C++": "✅", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"}),
                    _row("`BufferParserMinimal`",
                         {"C": "N/A", "C++": "✅", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"}),
                ],
                "caption": (
                    "> **Closed (C).** `accumulating_reader_push_byte` is now "
                    "exercised by `tests/c/test_streaming.c` (4 tests: single "
                    "frame, sensor profile, two consecutive frames, garbage-prefix "
                    "skip).\n>\n"
                    "> **Closed (C++).** `BufferParserWithCrc` and "
                    "`BufferParserMinimal` now have dedicated unit tests in "
                    "`tests/cpp/test_sdk_units.cpp` (15 tests across all "
                    "profiles).\n>\n"
                    "> **Closed (Rust).** `AccumulatingReader::push_byte` is now "
                    "exercised by the `test_streaming` runner in "
                    "`tests/rust/src/main.rs` (6 tests: standard profile, "
                    "sensor/minimal profile, two consecutive frames, "
                    "garbage-prefix skip). The Rust `bytes_to_drain_for_resync` "
                    "logic was also fixed to correctly await payload bytes for "
                    "minimal (no-length) profiles in streaming mode.\n>\n"
                    "> **Python / TypeScript / JavaScript / C# byte mode.** These "
                    "targets have no standalone `test_streaming` suite; their "
                    "byte-at-a-time `AccumulatingReader` recovery is exercised by "
                    "the streaming scenarios in each `test_negative.*` "
                    "(`Streaming: Corrupted CRC detection`, `Streaming: Garbage "
                    "data handling`, `Stream mode: recovers after garbage prefix`, "
                    "and `Partial frame across buffer boundary`). This is the "
                    "accepted substitute for a dedicated streaming suite on those "
                    "targets."
                ),
            },
            {
                "header": "Feature",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "6.3 High-Level SDK (Transport + Routing)",
                "rows": [
                    _row("`StructFrameSdk` subscribe/dispatch",
                         {"C": "N/A", "C++": "✅", "Python": "✅", "TS": "✅",
                          "JS": "✅", "C#": "✅", "Rust": "✅"}),
                    _row("`AsyncStructFrameSdk` subscribe/dispatch",
                         {"C": "N/A", "C++": "N/A", "Python": "✅", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"}),
                    _row("`request()` / `RequestAsync()` (send + await response)",
                         {"C": "N/A", "C++": "N/A", "Python": "✅", "TS": "✅",
                          "JS": "N/A", "C#": "✅", "Rust": "N/A"}),
                    _row("`AsyncStructFrameSdk.request()` (async request/response)",
                         {"C": "N/A", "C++": "N/A", "Python": "✅", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"}),
                    _row("Serial transport",
                         {"C": "N/A", "C++": "❌", "Python": "❌", "TS": "❌",
                          "JS": "❌", "C#": "❌", "Rust": "N/A"}),
                    _row("TCP transport",
                         {"C": "N/A", "C++": "✅", "Python": "✅", "TS": "✅",
                          "JS": "✅", "C#": "✅", "Rust": "N/A"}),
                    _row("UDP transport",
                         {"C": "N/A", "C++": "✅", "Python": "❌", "TS": "✅",
                          "JS": "✅", "C#": "✅", "Rust": "N/A"}),
                    _row("WebSocket transport",
                         {"C": "N/A", "C++": "N/A", "Python": "❌", "TS": "✅",
                          "JS": "✅", "C#": "❌", "Rust": "N/A"}),
                    _row("Runs without Node.js (browsers, workers): no global `Buffer`, no "
                         "`@types/node` (`tests/test_tsjs_browser.py`)",
                         {"C": "N/A", "C++": "N/A", "Python": "N/A", "TS": "✅",
                          "JS": "✅", "C#": "N/A", "Rust": "N/A"}),
                    _row("Runs without the standard library: Rust `no_std` build (framing, "
                         "system messages, `SystemNode`; `tests/test_rust_no_std.py`)",
                         {"C": "N/A", "C++": "N/A", "Python": "N/A", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "✅"}),
                    _row("Async transport (Python)",
                         {"C": "N/A", "C++": "N/A", "Python": "❌", "TS": "N/A",
                          "JS": "N/A", "C#": "N/A", "Rust": "N/A"}),
                ],
                "caption": (
                    "> **Closed.** `StructFrameSdk` subscribe/dispatch is now "
                    "tested with mock transports in six languages:\n"
                    "> - **C++** -- `tests/cpp/test_sdk_subscribe.cpp` (17 `run_test` registrations)\n"
                    "> - **Python** -- `tests/py/test_sdk.py` (8 test functions, 32 `run_test` assertions)\n"
                    "> - **TypeScript** -- `tests/ts/test_sdk.ts` (11 test functions, 47 `assert` assertions)\n"
                    "> - **C#** -- `tests/csharp/TestSdkSubscribe.cs` (32 `Assert` assertions)\n"
                    "> - **JavaScript** -- `tests/js/test_sdk.js` (11 test functions, 47 `assert` assertions)\n"
                    "> - **Rust** -- `tests/rust/src/main.rs` `test_sdk_subscribe` "
                    "runner (5 test blocks, 13 `expect!` assertions)\n>\n"
                    "> **Lifecycle parity (handler isolation).** Python, TypeScript, "
                    "and JavaScript `test_sdk.*` each add a `throwing handler does "
                    "not stop siblings` regression (the SDK isolates every handler "
                    "in try/catch), matching the C# "
                    "`TestThrowingHandlerDoesNotStopSiblings` lifecycle test. "
                    "`StrictOrdering` (FIFO send-queue) and persistent/transient "
                    "subscriber coexistence remain C#-only SDK features, so they "
                    "have no cross-language port.\n>\n"
                    "> The C# suite additionally registers five dedicated SDK "
                    "runners (selected via `--runner <name>` in "
                    "`tests/csharp/TestRunner.cs`):\n"
                    "> - `test_sdk_strict_ordering` -- `tests/csharp/TestSdkStrictOrdering.cs` "
                    "(`StrictOrdering=true` FIFO send-queue, cancel-on-disconnect, "
                    "restart-after-reconnect)\n"
                    "> - `test_sdk_lifecycle` -- `tests/csharp/TestSdkLifecycle.cs` "
                    "(connect/close lifecycle, persistent + transient subscriber "
                    "coexistence, error paths)\n"
                    "> - `test_sdk_client_wrapper` -- `tests/csharp/TestSdkClientWrapper.cs` "
                    "(generated package `Client` wrapper Subscribe/Send/"
                    "SendViaCommandEnvelope)\n"
                    "> - `test_sdk_profiles` -- `tests/csharp/TestSdkProfiles.cs` "
                    "(SDK round-trip under Bulk and Sensor profiles)\n"
                    "> - `test_base_transport` -- `tests/csharp/TestBaseTransport.cs` "
                    "(`BaseTransport` semaphore/ROM overload/AutoReconnect; "
                    "the file explicitly omits `SerialTransport` because the "
                    "test project does not enable the optional `System.IO.Ports` "
                    "dependency)\n>\n"
                    "> **Closed (Python async SDK).** `AsyncStructFrameSdk` "
                    "subscribe/dispatch/send_raw/send/register_codec/"
                    "__aenter__/__aexit__/close-callback are tested with a mock "
                    "async transport in "
                    "`tests/py/test_async_sdk.py` (40 `run_test` pattern hits, "
                    "36 live assertions).\n>\n"
                    "> **Closed (request/response).** `request()` / `request_raw()` "
                    "(Python sync), `async request()` (Python async), "
                    "`request<TResp>()` (TypeScript), and `RequestAsync<TReq,TResp>()` "
                    "(C#) are tested with mock transports:\n"
                    "> - **Python sync** -- `tests/py/test_request_response_sdk.py` "
                    "(20 assertions: basic, timeout, match predicate, concurrent "
                    "in-flight, `request_raw`, cleanup, codec integration)\n"
                    "> - **Python async** -- `tests/py/test_request_response_async_sdk.py` "
                    "(13 assertions: basic, timeout, match, concurrent, cleanup)\n"
                    "> - **TypeScript** -- `tests/ts/test_request_response_sdk.ts` "
                    "(basic, timeout, match, concurrent, cleanup)\n"
                    "> - **C#** -- `tests/csharp/TestSdkRequestResponse.cs` "
                    "(`test_sdk_request_response` runner: basic, timeout, match, "
                    "concurrent, cleanup, CancellationToken)\n>\n"
                    "> **Scope (by design).** Request/response is intentionally a "
                    "C#/Python/TypeScript SDK feature. The C++, JavaScript, and Rust "
                    "SDKs do not expose a `request()` / `RequestAsync()` API, so the "
                    "`N/A` cells in the two request/response rows above mark an "
                    "intentional scope decision -- not an untested gap.\n>\n"
                    "> **Closed (Python TCP).** The concrete `TcpTransport` is now "
                    "exercised end to end over a localhost socket in "
                    "`tests/py/test_tcp_transport.py` (9 assertions: connect/"
                    "is_connected lifecycle, peer->client receive, client->peer "
                    "send, a full `StructFrameSdk` frame dispatch over the live "
                    "socket, and peer-disconnect close-callback).\n>\n"
                    "> **Closed (C++, TS/JS, C#).** `tests/test_sdk_transports.py` builds and runs a loopback "
                    "program per SDK: `tests/js/test_transports.js` (TCP, UDP and WebSocket against an "
                    "in-test WebSocket server; the TypeScript and JavaScript SDKs share one runtime), "
                    "`tests/sdk_transports/csharp/Program.cs` (TCP, UDP) and `tests/sdk_transports/cpp/test_transports.cpp` (TCP, UDP "
                    "over ASIO). They cover connect state, send, receive, peer close, a refused "
                    "connection and, for TypeScript, auto-reconnect.\n>\n"
                    "> **Gap (Low):** Serial transports (they need a device or pty) and the C# "
                    "WebSocket transport (it needs the optional NetCoreServer package) are only "
                    "exercised through mock transports; Python UDP and WebSocket have no loopback "
                    "test. C++ has no WebSocket transport."
                ),
            },
        ],
    },
    {
        "number": "7",
        "title": "Import / Multi-Package Tests",
        "tables": [
            {
                "header": "Feature",
                "columns": LANGS,
                "lang_cols": LANGS,
                "rows": [
                    _full("Single import (`import \"types.sf\"`)", "✅"),
                    _full("Package with `pkgid`", "✅"),
                    _row("Multi-package with no IDs",
                         {"C": "✅", "C++": "✅", "Python": "✅", "TS": "✅",
                          "JS": "✅", "C#": "✅", "Rust": "✅"}),
                    _row("Package with missing `msgid` on message",
                         {"C": "✅", "C++": "✅", "Python": "✅", "TS": "✅",
                          "JS": "✅", "C#": "✅", "Rust": "✅"}),
                    _full("Circular import detection", "✅"),
                ],
                "caption": (
                    "Proto files: `tests/proto/pkg_test_messages.sf`, "
                    "`pkg_test_a.sf`, `common_types.sf`\n\n"
                    "> Circular import detection is tested in "
                    "`tests/test_generator_validation.py`."
                ),
            },
        ],
    },
    {
        "number": "8",
        "title": "Validation / Generator Error Paths",
        "intro": (
            "These are tests of the generator itself (Python, "
            "language-agnostic), not the generated code. Error-path rules "
            "verify that invalid proto inputs are rejected; the two "
            "`max_size > 255` rows verify that an over-255 bounded field is "
            "accepted and emits a two-byte count prefix."
        ),
        "tables": [
            {
                "header": "Validation Rule",
                "columns": ["Tested"],
                "lang_cols": ["Tested"],
                "scope": "generator",
                "rows": [
                    _row("Duplicate `msgid` within package", {"Tested": "✅"}),
                    _row("Duplicate `pkgid` across packages", {"Tested": "✅"}),
                    _row("Duplicate field numbers within message", {"Tested": "✅"}),
                    _row("Missing `size`/`max_size` on array", {"Tested": "✅"}),
                    _row("Missing `size`/`max_size` on string", {"Tested": "✅"}),
                    _row("Missing `element_size` on string array", {"Tested": "✅"}),
                    _row("`max_size` > 255 on array count: accepted (two-byte count)", {"Tested": "✅"}),
                    _row("`max_size` > 255 on string: accepted (two-byte count)", {"Tested": "✅"}),
                    _row("Envelope with zero oneofs", {"Tested": "✅"}),
                    _row("Envelope with non-message oneof fields", {"Tested": "✅"}),
                    _row("Envelope with `msgid` discriminator and messages "
                         "missing `msgid`", {"Tested": "✅"}),
                    _row("Invalid `discriminator` option value", {"Tested": "✅"}),
                    _row("Field number zero", {"Tested": "✅"}),
                    _row("Circular import detection", {"Tested": "✅"}),
                    _row("Multi-package without `pkgid`", {"Tested": "✅"}),
                ],
                "caption": (
                    "The generator-side error rules and acceptance checks "
                    "(max_size > 255 is legal for array and string fields) are "
                    "covered by the tests in "
                    "`tests/test_generator_validation.py` (field-default rules "
                    "included). Newer rules (parse errors exiting non-zero, "
                    "redeclarations, unknown options, enum ranges, reserved words, "
                    "ambiguous or non-imported types, cross-package ID collisions, "
                    "oneof rules) are in `tests/test_generator_regressions.py`. Note: "
                    "`max_size` > 255 triggers a two-byte length-count prefix "
                    "in the generated code; it is explicitly validated as "
                    "*allowed* (not rejected)."
                ),
            },
        ],
    },
    {
        "number": "9",
        "title": "Wire-Evolution Tests",
        "intro": (
            "Tests that verify backward-compatible message handling: unknown "
            "fields are ignored, fields with new defaults are decoded correctly "
            "from older binaries, and field reordering does not break decoding."
        ),
        "tables": [
            {
                "header": "Feature",
                "columns": ["Tested", "File"],
                "lang_cols": ["Tested"],
                "rows": [
                    _row("Unknown trailing fields ignored on decode",
                         {"Tested": "✅"},
                         "`tests/test_wire_evolution.py`, per-language "
                         "`test_wire_evolution*` runners"),
                    _row("New-field default on decode from older binary",
                         {"Tested": "✅"},
                         "`tests/test_wire_evolution.py` (including a hand-built "
                         "legacy frame), `tests/test_default_values.py`"),
                    _row("Field reorder",
                         {"Tested": "N/A"},
                         "Not a supported evolution: reordering is reported as wire-breaking "
                         "by `struct-frame diff` (`tests/test_schema_diff.py`)"),
                ],
                "caption": "Proto source: `tests/proto/wire_evolution_messages.sf` "
                           "(Python generator + round-trip).",
            },
            {
                "header": "Cross-version interop scenario",
                "columns": LANGS,
                "lang_cols": LANGS,
                "subtitle": "9.1 Genuine Cross-Version Extension Interop",
                "rows": [
                    _row("Newer sender → older receiver (length-bearing; "
                         "base decodes, trailing ext bytes skipped)",
                         {lang: "✅" for lang in LANGS}),
                    _row("Older sender → newer receiver (extension fields "
                         "filled with their schema defaults)",
                         {lang: "✅" for lang in LANGS}),
                    _row("Same-version round-trip regression guard (v2 → v2)",
                         {lang: "✅" for lang in LANGS}),
                    _row("Newer ext oneof variant → older receiver degrades "
                         "gracefully (unknown discriminator)",
                         {lang: "✅" for lang in LANGS}),
                    _row("Older base oneof variant → newer receiver decodes",
                         {lang: "✅" for lang in LANGS}),
                    _row("Multi-oneof: base oneof unaffected while 2nd oneof "
                         "carries an extension variant",
                         {lang: "✅" for lang in LANGS}),
                    _row("Corrupted extension bytes invalidate full CRC "
                         "(magic from base still matches)",
                         {lang: "✅" for lang in LANGS}),
                    _row("Truncated payload (length < base_size) rejected",
                         {lang: "✅" for lang in LANGS}),
                    _row("Length-less profile guard (Sensor/IPC: both sides "
                         "must agree on full message size)",
                         {lang: "✅" for lang in LANGS}),
                    _row("Variable base array + trailing extension field "
                         "interop (both directions)",
                         {lang: "✅" for lang in LANGS}),
                ],
                "caption": (
                    "> Genuine cross-version interop uses a paired schema set, "
                    "`tests/proto/wire_evolution_v1.sf` (base only, no "
                    "`extensions_start`) and `tests/proto/wire_evolution_v2.sf` "
                    "(same `msg_id`/base fields + extension fields), generated "
                    "into separate namespaces so each side is unaware of the "
                    "other's extra fields. Magic bytes and `base_size` match "
                    "across versions because they are computed from the base "
                    "fields only, which is what lets cross-version CRC "
                    "validation work over the length-bearing Standard/Bulk/"
                    "Network profiles.\n>\n"
                    "> Dedicated runners (scenarios 1–10 in every language):\n"
                    "> - **Python** -- `tests/test_wire_evolution_interop.py`\n"
                    "> - **C** -- `tests/c/test_wire_evolution_interop.c`\n"
                    "> - **C++** -- `tests/cpp/test_wire_evolution_interop.cpp`\n"
                    "> - **TypeScript** -- `tests/ts/test_wire_evolution_interop.ts`\n"
                    "> - **JavaScript** -- `tests/js/test_wire_evolution_interop.js`\n"
                    "> - **C#** -- `tests/csharp/test_wire_evolution_interop.cs` "
                    "(`--runner test_wire_evolution_interop`)\n"
                    "> - **Rust** -- `tests/rust/src/main.rs` "
                    "`test_wire_evolution_interop` runner\n"
                ),
            },
        ],
    },
    {
        "number": "10",
        "title": "Magic-Byte Tests",
        "intro": (
            "Tests that verify the per-message start-byte constants "
            "(`magic1`/`magic2`) are correctly embedded in encoded frames and "
            "validated on decode."
        ),
        "tables": [
            {
                "header": "Feature",
                "columns": ["Tested", "File"],
                "lang_cols": ["Tested"],
                "rows": [
                    _row("`option magic_bytes` override parsed and applied",
                         {"Tested": "✅"}, "`tests/test_magic_bytes.py` (option parsing and codegen only)"),
                    _row("Invalid `magic_bytes` values rejected (zero, out of range, wrong count)",
                         {"Tested": "✅"}, "`tests/test_magic_bytes.py`"),
                    _row("Checksum includes the magic bytes (exact frame bytes)",
                         {"Tested": "✅"}, "`tests/test_known_answer.py` (Python, C, JavaScript vs. an independent spec encoder)"),
                    _row("Wrong magic / corrupted frame → rejected",
                         {"Tested": "✅"}, "Per-language negative tests (see `tests/NEGATIVE_TESTS.md`)"),
                ],
            },
        ],
    },
    {
        "number": "11",
        "title": "Wireshark Dissector",
        "tables": [
            {
                "header": "Feature",
                "columns": ["Tested"],
                "lang_cols": ["Tested"],
                "scope": "wireshark",
                "rows": [
                    _row("Lua dissector loads without errors", {"Tested": "✅"}),
                    _row("Standard profile frame dissection", {"Tested": "✅"}),
                    _row("Extended (Bulk) profile frame dissection", {"Tested": "✅"}),
                    _row("Network profile frame dissection", {"Tested": "✅"}),
                    _row("CRC validity surfaced by dissector", {"Tested": "✅"}),
                ],
                "caption": "> Automated dissector tests live in "
                           "`wireshark/test_dissector.py`: each test writes a "
                           "`LINKTYPE_USER0` pcap, runs `tshark` with "
                           "`wireshark/struct_frame.lua`, and asserts the parsed "
                           "fields (start byte, message/package/system/component "
                           "id, length, CRC validity). The `tshark` invocation "
                           "itself exercises the *loads-without-errors* path. CI "
                           "runs them in `.github/workflows/wireshark-dissector.yml` "
                           "(skipped automatically when `tshark` is unavailable).",
            },
        ],
    },
]


# Curated, prose-only sections rendered verbatim after the matrices.  These
# describe infrastructure that has no per-language coverage matrix.
TRAILING_SECTIONS = [
    {
        "number": "13",
        "title": "CI / Robustness Infrastructure",
        "body": (
            "Tier B/C of the test-suite-vs-protobuf gap analysis added the "
            "following CI surfaces. Each lives in `.github/workflows/`:\n\n"
            "| Workflow | Purpose |\n"
            "|----------|---------|\n"
            "| `test.yml` (extended) | Primary suite (Linux), macOS and Windows lanes (all seven "
            "languages each), a big-endian (s390x under QEMU) lane for the Python runtime, "
            "Python 3.9 / 3.11 / 3.13 / 3.14 matrix, Node 22 / 24 / 26 matrix, "
            "GCC vs Clang matrix |\n"
            "| `lint.yml` | ruff and mypy (generator, Python runtime, tests), ESLint (TypeScript "
            "runtime), and `tests/lint_generated.py`: every repository schema generated and "
            "checked with ruff, ESLint + `tsc`, C/C++ with `-Werror -pedantic -Wconversion "
            "-Wsign-conversion -Wshadow` (the headers, each runtime header and the generated "
            "round-trip tests at `-O2`), clippy and `dotnet build -warnaserror` with the .NET "
            "analyzers at their Recommended level; a report-only MSVC `/W4` job |\n"
            "| `sanitizers.yml` | ASan+UBSan and TSan jobs for the C/C++ suite, a Valgrind memcheck job "
            "for C binaries, and Miri plus AddressSanitizer jobs that run the Rust stream parser |\n"
            "| `fuzz.yml` | 60 s per push and 30 min nightly (corpus kept in the Actions cache) "
            "for every harness: libFuzzer (C, C++), atheris (Python), cargo-fuzz (Rust), "
            "Jazzer.js (JavaScript/TypeScript), SharpFuzz (C#); plus the cross-language stream "
            "differential test |\n"
            "| `coverage.yml` | `coverage.py` over the whole suite (`test_all.py`, every toolchain), "
            "subprocesses included, for the generator and the Python runtime; Codecov upload |\n"
            "| `wireshark-dissector.yml` | Runs `wireshark/test_dissector.py` "
            "against the Lua dissector via `tshark` on golden pcaps |\n"
            "| `benchmark-regression.yml` | Gating: `tests/benchmarks/ab_compare.py` benchmarks the "
            "base revision and the head on the same runner (alternating, best of three, "
            "re-measured before failing) and fails on a confirmed throughput drop over 30% or "
            "a p99 rise over 75%. All seven benchmarks run the generated code and runtime |\n"
            "| `api-stability.yml` | Public API checks for Python, npm, NuGet and crates; "
            "baselines are checked in for all four and the checks are gating |\n"
            "| `doc-samples.yml` | Doctest-style extraction plus full sample compilation (C, C++, TypeScript, "
            "Rust and C# included); snippets marked `no-compile` and fragment-like snippets are "
            "skipped, and `tests/test_doc_api_names.py` checks the names used in every snippet "
            "against the runtimes |\n\n"
            "Sanitizer flags are injected by exporting `CC` / `CXX` / `CFLAGS` / "
            "`CXXFLAGS` / `LDFLAGS`, which `tests/run_tests.py` honours at every "
            "C/C++ compile site. No runner changes are needed to introduce "
            "additional sanitizer or coverage jobs. The benchmark and "
            "API-stability jobs are gating.\n\n"
            "### Fuzzing harnesses\n\n"
            "| Harness | File | Tooling |\n"
            "|---------|------|---------|\n"
            "| C accumulating-reader | `tests/c/fuzz_parser.c` | libFuzzer + ASan/UBSan |\n"
            "| C++ `AccumulatingReader` | `tests/cpp/fuzz_parser.cpp` | libFuzzer + ASan/UBSan |\n"
            "| Python `AccumulatingReader` | `tests/py/fuzz_parser.py` | atheris |\n"
            "| Rust `AccumulatingReader` | `tests/rust/fuzz/fuzz_targets/parser.rs` (+ `Cargo.toml`) | "
            "cargo-fuzz |\n"
            "| JavaScript/TypeScript `AccumulatingReader` | `tests/fuzz/js/fuzz_parser.js` | Jazzer.js |\n"
            "| C# `AccumulatingReader` | `tests/fuzz/csharp/Harness/Program.cs` | SharpFuzz + "
            "libfuzzer-dotnet |\n\n"
            "All of them use the real message table in `tests/fuzz/corpus.py` (not a stub) and are "
            "seeded by `tests/fuzz/make_seed_corpus.py`, so mutated inputs get past the checksum. "
            "In addition, "
            "`tests/test_stream_cross_lang.py` feeds identical clean, corrupted and heavily mutated "
            "streams (three seeds, three chunk sizes, all five profiles) to the Python, C, C++, "
            "JavaScript (= TypeScript), Rust and C# readers and requires that they agree with each "
            "other, recover every intact frame after garbage, never report a frame that was not "
            "sent, and give the same output for any chunking.\n\n"
            "### Property-based tests\n\n"
            "`tests/test_property_roundtrip.py` uses Hypothesis to generate "
            "random instances of selected message classes and assert that Python "
            "encode → Python decode round-trips preserve equality across the "
            "Standard, Bulk, and Network profiles. Cross-language fan-out is "
            "tracked as a follow-up.\n\n"
            "### Stability & flake policy\n\n"
            "Retry budgets, quarantine rules, and triage ownership for flaky "
            "tests are documented in [Test Stability Policy](test-stability)."
        ),
    },
    {
        "number": "14",
        "title": "Implementation And Shortcut Audit Notes",
        "body": (
            "A source/test sweep for `TODO`, `FIXME`, `NotImplemented`, "
            "placeholder, stub, dummy, and skip patterns found no dummy "
            "implementation in the core serialization generators or runtime "
            "encode/decode paths. The remaining findings are limited, "
            "intentional, or coverage-related:\n\n"
            "| Finding | Current status | Follow-up |\n"
            "|---------|----------------|-----------|\n"
            "| C++ generated envelope `wrap()` helper skips non-oneof array, "
            "string, and bytes envelope fields when building the convenience "
            "parameter list | Core serialization still handles those fields, "
            "but the helper is ergonomically incomplete | Implement helper "
            "parameters/initialization for bounded arrays, strings, and bytes |\n"
            "| C# `TcpTransport` / `UdpTransport` comments still describe the "
            "classes as stubs | The classes now contain `System.Net.Sockets` "
            "implementations; the stale comments are documentation debt, not "
            "a dummy implementation | Update comments and add socket-level "
            "transport tests |\n"
            "| C++ `serial_transport.hpp` includes an `EXAMPLE_IMPLEMENTATION` "
            "UART stub | This is behind a compile-time example macro; the real "
            "transport depends on a user-provided `ISerialPort` | Keep as an "
            "example, but cover concrete serial behavior with a fake `ISerialPort` |\n"
            "| Wireshark dissector cannot auto-detect no-header/no-start-byte "
            "frames | This is a genuine protocol-context limitation documented "
            "in `wireshark/struct_frame.lua` | Add manual profile configuration "
            "if no-header dissection is required |\n"
            "| Round-trip skips (a message a profile cannot carry) | Fixed: skips are counted "
            "separately from passes; the runner prints passed/attempted and skipped per profile "
            "and language, and fails a message no profile exercises or a profile no package "
            "exercises | - |\n"
            "| C++ SDK unit/subscribe tests use many bare `return false` checks "
            "with limited per-assert diagnostics | Behavioral coverage is good, "
            "but failures can be slower to triage than message-rich assertions "
            "| Add assertion helpers that include failed condition context "
            "without changing test semantics |\n"
            "| Multi-language benchmark baselines | Fixed: CI compares base and head on one "
            "runner (`ab_compare.py`) and is gating; `baselines/` holds a `main` run for local "
            "reference | - |\n"
            "| Documentation sample CI | Fixed: `doc-samples.yml` runs "
            "`tests/docs/run_samples.py` in full mode (compiled C/C++/TS/Rust/C# samples "
            "included); fragment-like snippets are skipped | - |"
        ),
    },
]


# Priority hints for the triage section, keyed by (section_number, row label
# substring).  Anything not matched defaults to "Medium".
PRIORITY_HINTS = [
    ("6", "transport", "Low"),
    ("6", "Async transport", "Low"),
    ("11", "", "Low"),
    ("3", "throughput", "Low"),
    ("3", "Packed", "Low"),
    ("1", "equality", "Low"),
    ("1", "validate", "Low"),
    ("1", "caching", "Low"),
    ("1", "legacy_enum", "Low"),
    ("7", "Circular", "Medium"),
    ("7", "Multi-package", "Medium"),
    ("7", "missing `msgid`", "Medium"),
    ("8", "", "High"),
]
