# Roadmap

The one list of open work. Items move here from design documents, reviews and follow-up
notes, and leave it when they ship (the changelog then records them). `REVIEW.md` and
`NATIVE_TOOLS_PLAN.md` are kept as design records: their rationale and decisions still apply,
but their status lines are not maintained any more.

Each item says what is wanted and where its design lives. Rough size: **S** (a day or less),
**M** (a few days), **L** (a phase of its own).

## Protocol and runtimes

| Item | Size | Notes |
|---|---|---|
| **RPC** (`service` / `rpc` declarations): codegen, a server in all 7 languages, clients in the 5 host languages | L | `service` is parsed and rejected with SF0390 today. Design: NATIVE_TOOLS_PLAN.md §8; open choices in §12 (an rpc is identified by its request message's effective id; no C client). The request/response helpers in the SDKs stay until then. |
| **Published runtime packages** (PyPI, npm, crates.io, NuGet; CMake/vcpkg/Conan for C/C++) so a runtime fix does not need everyone to regenerate | L | REVIEW.md F3, §6.2. Needs a `--standalone` flag that keeps today's copy-in behaviour for embedded builds. ASIO would then come from a package manager rather than the wheel. |
| **Descriptor format and reflection**: a versioned `*.sfdesc.json` next to generated code and `describe(msg_id)` in every runtime | L | REVIEW.md F8, §6.4. The Wireshark dissector would load it to decode payload fields and verify checksums without a pasted magic table. |
| **Stronger checksum option** (CRC-16 or CRC-32) for the Bulk and Network profiles | M | Fletcher-16 is the only algorithm; a wire change, so known-answer vectors and the Conformance page in every runtime. |
| **Big-endian C/C++ hosts** through the field-by-field (`--no-packed`) path | M | The headers `#error` on big-endian hosts today; the s390x CI lane can verify it. |
| **Heartbeats on by default for CRC profiles** | S | NATIVE_TOOLS_PLAN.md §12.1; a behaviour change, needs a decision. |
| **C union tail**: the C encoder copies a whole oneof union, so a message set up with a designated initializer and no `Msg_init()` sends unspecified bytes after the active variant (other runtimes send zeros) | S | Either zero the inactive tail in `serialize` (a small cost) or document `Msg_init()` as required. |
| **NaN equality**: generated `equals` treats NaN fields differently across languages (Python compares encodings, JS/TS compare values) | S | Pick one rule (bitwise equality is the wire-faithful one) and apply it everywhere. |
| **Count above max_size on decode**: a variable array or string whose wire count exceeds its max_size is rejected by C (decode returns 0), but C++, Python and Rust cap the count and read only max_size elements, so every later field is read from the wrong offset | S | Encoders never send such a count; only corrupt or hostile input does. Pick one rule (rejecting is the safe one), check TS/JS/C#, and add a known-answer case. |
| **C++ envelope `wrap()` helper** skips array, string and bytes envelope fields | S | From the coverage audit (reference/test-coverage.md §14). |
| **C# `TcpTransport` / `UdpTransport`**: stale "stub" comments; add socket-level tests | S | Coverage audit. |
| **C++ serial transport**: cover it with a fake `ISerialPort` | S | Coverage audit. |

## Tooling

| Item | Size | Notes |
|---|---|---|
| **`struct-frame decode`** (hex or a capture into fields), **`inspect`** (pretty-print the model) and **`doc`** (a message reference from `///` comments) | M | REVIEW.md §6.6; `diff` shipped. `decode` is the most useful of the three for debugging a live link. |
| **Generator plugin interface** (`struct_frame.generators` entry points) and further languages (Go, Kotlin, Swift) | L | REVIEW.md F9, §6.5. Builds on the split of `generate.py` into the `struct_frame.compiler` package. |
| **Per-generator unit tests on synthetic models** (no schema parsing) | M | REVIEW.md P4. |
| **Language server for other editors** (Neovim, Zed, ...): publish `editors/vscode/server` on its own | M | It ships only inside the VS Code extension today. |
| **Wireshark: no-header (IPC) frames** need a manual profile setting | S | They cannot be auto-detected (no start bytes). |
| **Front-end nit**: a failed negation (`-"x"`) evaluates to 0, so a follow-on SF0403 "0 is out of range" is reported after the real SF0401 | S | `schema/lower.py` `evaluate`; mirror in the TS port. |

## Project and CI

| Item | Size | Notes |
|---|---|---|
| **Private vulnerability reporting**: enable it on GitHub and point SECURITY.md at it instead of public issues | S | Repository setting plus a SECURITY.md edit. |
| **Pin third-party actions by SHA** in the publish and release workflows | S | `pypa/gh-action-pypi-publish@release/v1`, `mylonics/mylonics-styles@main`, `HaaLeo/publish-vscode-extension@v2`. Dependabot keeps pinned SHAs current. |
| **`release.yml` uses `actions/github-script@v6`** (Node 16, flagged by actionlint) | S | Needs a release dry run to verify a newer major. |
| **Codecov token**: `CODECOV_TOKEN` is empty, so uploads fail (non-fatally) and the badge does not update | S | Repository secret. |
| **C# benchmark baseline**: `tests/benchmarks/baselines/csharp.json` predates turning tiered compilation off, so it is 3-5x slower than real runs | S | Refresh from a green `main` run (CI does not use the baselines). |
| **C++ SDK tests**: many bare `return false` checks; add assertion helpers with context | S | Coverage audit. |
| **MSVC**: the `msvc` job in `lint.yml` (`cl /W4 /WX` over the generated C/C++ and each runtime header, `tests/lint_generated.py --msvc`) is report-only | S | Nothing was built with MSVC before it. Fix what it reports, then drop its `continue-on-error`. |
| **C `get_message_info` alias**: each C package header `#define`s `get_message_info` to its own `<pkg>_get_message_info`, which renames any later identifier of that name (it renamed parameters and a struct member in `frame_profiles.h` until per-type headers changed the include order) | S | Kept for existing code. Remove it in the next breaking release; `<pkg>_get_message_info` and `structframe_all_get_message_info` cover every use. |
