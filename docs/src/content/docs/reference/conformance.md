---
title: Conformance
description: Wire-format specification and canonical test vectors for struct-frame implementations.
---

This document is the **normative wire-format specification** for struct-frame.
Any independent implementation that interoperates with the reference
generators (C, C++, Python, TypeScript, JavaScript, C#, Rust) MUST produce
and accept frames as defined here, and MUST pass the test vectors described
in [§ 6](#6-canonical-test-vectors).

If a code generator change alters anything in this document, that change is
a **wire-format break** and must be accompanied by a version bump and a
deliberate regeneration of `tests/golden/`.

---

## 1. Frame structure

Every encoded message is exactly one *frame*. A frame is the concatenation of
three byte regions:

```
[ header ] [ payload ] [ footer ]
```

The exact layout of each region is determined by the frame *profile*. Profiles
are fixed combinations of a *header config* and a *payload config*. The five
profiles defined by the reference implementations are:

| Profile      | Frame layout (byte order, little-endian for multi-byte numeric fields) |
|--------------|------------------------------------------------------------------------|
| `Standard`   | `[0x90] [0x71] [LEN] [MSG_ID] [PAYLOAD…] [CRC1] [CRC2]`                |
| `Sensor`     | `[0x70] [MSG_ID] [PAYLOAD…]`                                           |
| `IPC`        | `[MSG_ID] [PAYLOAD…]`                                                  |
| `Bulk`       | `[0x90] [0x74] [LEN_LO] [LEN_HI] [PKG_ID] [MSG_ID] [PAYLOAD…] [CRC1] [CRC2]` |
| `Network`    | `[0x90] [0x78] [SEQ] [SYS_ID] [COMP_ID] [LEN_LO] [LEN_HI] [PKG_ID] [MSG_ID] [PAYLOAD…] [CRC1] [CRC2]` |

* `LEN`, `LEN_LO`/`LEN_HI` — length of `PAYLOAD` only (not header, not footer).
  `Standard` uses a single byte; `Bulk` / `Network` use little-endian uint16.
* `MSG_ID` — single byte for `Standard` / `Sensor` / `IPC`; combined
  `PKG_ID` (high byte) + `MSG_ID` (low byte) for `Bulk` / `Network`.
  See [§ 3](#3-message-ids-and-package-ids).
* `SEQ`, `SYS_ID`, `COMP_ID` — single-byte routing fields. They are *not*
  validated against any registry by the parser; they ARE part of the
  CRC-protected region, so corrupting any of them on the wire causes the CRC
  check to fail (see negative-test scenario "Network profile: SysId/CompId
  corruption" in [`tests/NEGATIVE_TESTS.md`](https://github.com/mylonics/struct-frame/blob/main/tests/NEGATIVE_TESTS.md)).
* `CRC1` / `CRC2` — see [§ 4](#4-checksum).

`Sensor` and `IPC` carry no length field and no CRC. Parsers determine the
payload length by calling `get_message_info(msg_id)` to look up the
statically known message size; a buffer shorter than that is rejected (see
negative-test scenario "Minimal profile: Truncated frame").

## 2. Payload encoding

A *payload* is a packed C struct of the message's fields, in declaration
order, with no per-field tag or length prefix.

| Type           | Wire encoding                                                |
|----------------|--------------------------------------------------------------|
| `int8` / `uint8` / `bool` | 1 byte                                            |
| `int16` / `uint16`        | 2 bytes, little-endian                            |
| `int32` / `uint32` / `float` | 4 bytes, little-endian (IEEE-754 for `float`)  |
| `int64` / `uint64` / `double` | 8 bytes, little-endian (IEEE-754 for `double`) |
| `enum`         | Stored as the underlying integer type (default `int32`)      |
| `fixed_string<N>` / `fixed_bytes<N>` | Exactly N bytes, NUL-padded           |
| `string<N>` / `bytes<N>` | The length (≤ N): 1 byte, or 2 bytes little-endian when N > 255; then N bytes (length-prefixed; trailing bytes are unspecified) |
| `array<T, N>`              | N elements packed back-to-back                   |
| `vector<T, N>`             | The count (≤ N): 1 byte, or 2 bytes little-endian when N > 255; then N elements |
| Nested message | The nested struct, packed inline (no header, no CRC)        |
| `oneof` (envelope) | A 1-byte discriminator followed by the selected variant. The discriminator is the *field number* of the active variant (default), or the *msgid* of the active variant with `[discriminator = msgid]`, or absent with `[discriminator = none]` (in which case the active variant is implied by message length / context). |
| Extension fields (an `extensions { }` block) | Encoded after the base fields, in declaration order. Older parsers MAY truncate the payload to `base_size` and still decode successfully (see [§ 5](#5-wire-evolution)). |

**A count or length above N.** Encoders never send more than N elements, but a sender whose
schema allows more (a newer revision, say) can. A decoder MUST accept such a field when the
frame is otherwise valid: it keeps the first N elements (count = N), skips the rest, and reads
the next field after all the elements on the wire. Only a payload too short for the stated
count is an error. In the fixed (`MAX_SIZE`) layout the field has room for N elements only, so
a count above N is likewise read as N.

Multi-byte integers are little-endian on the wire in *all* reference implementations.
Structs are packed with no implicit padding; the generator emits
`#pragma pack(push, 1)` in C/C++ unless `--no-packed` is passed.

**Host byte order.** The Python, TypeScript/JavaScript, Rust and C# runtimes encode
multi-byte values explicitly and are correct on any host (C# arrays are byte-swapped
on big-endian hosts). The generated **C and C++** payload codecs copy values in host
byte order, so they require a little-endian host; `--no-packed` changes alignment
handling only, not byte order. The C/C++ runtime headers refuse to compile on a
big-endian target (`#error`) rather than silently corrupt data; define
`STRUCT_FRAME_ASSUME_LITTLE_ENDIAN` to override the check on a toolchain that does
not expose the byte-order macros.

## 3. Message IDs and package IDs

* For `Standard` / `Sensor` / `IPC` profiles, `MSG_ID` is a single byte in the
  range 0–255.
* For `Bulk` / `Network` profiles, the wire carries two adjacent bytes
  `PKG_ID` (high) and `MSG_ID` (low). The encoder derives `PKG_ID` as the
  high byte of the message's full 16-bit ID: `PKG_ID = (MSG_ID >> 8) & 0xFF`.
  This matches the C++ reference encoder and is required of any conforming
  implementation.
* `package name @N;` sets the high byte; `message Name @M { … }` sets the
  low byte. A message's effective 16-bit id is `(pkgid << 8) | msgid`.

## 4. Checksum

`Standard`, `Bulk`, and `Network` use a **Fletcher-16 with per-message
magic mixing**. The algorithm is:

```text
function fletcher_checksum(data, magic1, magic2):
    a = 0
    b = 0
    for byte in data:
        a = (a + byte) & 0xFF
        b = (b + a)    & 0xFF
    a = (a + magic1)   & 0xFF
    b = (b + a)        & 0xFF
    a = (a + magic2)   & 0xFF
    b = (b + a)        & 0xFF
    return (a, b)      // emitted as CRC1=a, CRC2=b
```

The CRC region covers every byte **after the start markers (`0x90` …) up to
but not including `CRC1`**: that is, the length field(s), any routing
fields (`SEQ`, `SYS_ID`, `COMP_ID`), `PKG_ID`, `MSG_ID`, and the entire
payload.

**Extension-aware variant.** When the message has an `extensions { }` block,
the CRC is split: Fletcher is computed over the base region (header + base
payload), the two magic bytes are mixed in, *then* Fletcher continues over
the extension bytes:

```text
function fletcher_checksum_ext(data, base_len, total_len, magic1, magic2):
    a, b = 0, 0
    for byte in data[0:base_len]:        a, b = roll(a, b, byte)
    a, b = roll(a, b, magic1)
    a, b = roll(a, b, magic2)
    for byte in data[base_len:total_len]: a, b = roll(a, b, byte)
    return (a, b)
```

When `base_len == total_len` (no extensions present) this reduces exactly to
the non-extension form, so the algorithms agree for non-extended messages.

**Magic bytes.** `magic1` and `magic2` are per-message constants computed by
the generator from the message's *base* fields (extension fields and
extension oneof variants are excluded). The algorithm is:

```text
function calculate_magic_numbers(message):
    m1, m2, position = 0, 0, 0
    for field in message.base_fields + message.base_oneof_variants:
        type_code = TYPE_CODES[field.type]                      # see table below
        m1 = (m1 + type_code + position + 1) & 0xFF
        m2 = (m2 + m1)                       & 0xFF
        position += 1
    return (m1, m2)
```

Type codes (must match across implementations):

| Type | Code |
|------|------|
| `uint8`  | 1 |
| `int8`   | 2 |
| `uint16` | 3 |
| `int16`  | 4 |
| `uint32` | 5 |
| `int32`  | 6 |
| `bool`   | 7 |
| `float`  | 8 |
| `double` | 9 |
| `int64`  | 10 |
| `uint64` | 11 |
| `string` | 12 |
| `enum`   | 13 |
| nested message | `sum(ord(c) for c in type_name) % 256` |

The intent is that two messages with the same field layout produce the same
magic, and renaming a field or an enum doesn't change the wire format,
but adding, removing, reordering, or retyping a *base* field does.

## 5. Wire evolution

Compatibility rules for adding fields to an existing message:

1. **Appending base fields is a breaking change** — it changes the magic and
   therefore the CRC. Old parsers will reject new frames; new parsers will
   reject old frames.
2. **Appending extension fields** (inside the message's or a oneof's
   `extensions { }` block) is **non-breaking**:
   * Magic bytes are computed from base fields only, so they are unchanged.
   * The extension-aware CRC mixes magic between base and extension bytes,
     so old (extension-unaware) parsers that truncate to `base_size` still
     get a valid CRC; new (extension-aware) parsers verify the extended
     CRC and recover the extension values.
3. **Renaming a field, renaming an enum, or moving an enum inline** does not
   change the wire format.
4. **Reordering base fields** is a breaking change.

See [`tests/test_wire_evolution.py`](https://github.com/mylonics/struct-frame/blob/main/tests/test_wire_evolution.py) for the round-trip tests that
verify these rules.

## 6. Canonical test vectors

The reference test corpus is checked in under
[`tests/golden/`](https://github.com/mylonics/struct-frame/tree/main/tests/golden).
Each file is the byte-exact output of the Python reference encoder for one
`(suite, profile)` combination:

```
tests/golden/<suite>_<profile>.bin
```

A conforming implementation MUST:

1. Decode every golden file successfully (no CRC errors, no truncation
   errors, all field values match the documented test fixtures).
2. Re-encode the same fixtures and produce byte-identical output to the
   corresponding golden file.

To verify against the goldens locally:

```bash
python tests/check_golden.py            # verify
python tests/check_golden.py --update   # regenerate (deliberate change only)
```

`check_golden.py` is wired into the CI workflow alongside `check_determinism.py`,
so any unintended drift in either the wire format or the generator output
fails the build.

## 7. Conformance checklist for new implementations

To call an implementation "struct-frame conformant" it MUST:

| # | Requirement | Verified by |
|---|---|---|
| 1 | Encode/decode all five reference profiles with byte-exact framing | `tests/golden/` + per-language `test_standard` |
| 2 | Compute Fletcher-16 with per-message magic exactly as in [§ 4](#4-checksum) | `tests/test_magic_bytes.py` |
| 3 | Derive per-message magic bytes using the algorithm in [§ 4](#4-checksum) | `tests/test_magic_bytes.py` |
| 4 | Reject every scenario in [`tests/NEGATIVE_TESTS.md`](https://github.com/mylonics/struct-frame/blob/main/tests/NEGATIVE_TESTS.md) | per-language `test_negative` |
| 5 | Handle `extensions { }` blocks per [§ 5](#5-wire-evolution) (base/extension CRC split, magic from base only) | `tests/test_wire_evolution.py` |
| 6 | Derive `PKG_ID` for Bulk/Network as the high byte of the 16-bit msgid | per-language `test_extended` |
| 7 | Truncate variable-length arrays correctly for `[variable]` messages | per-language `test_variable_flag` |
| 8 | Cross-decode files produced by every other reference implementation | `tests/run_tests.py` cross-platform matrix |
| 9 | Produce byte-deterministic generator output (no timestamps, no hash-set ordering) | `tests/check_determinism.py` |
| 10 | Carry and demultiplex system messages per [§ 9](#9-system-messages) (message id 0 in every profile, rejected ids dropped, hidden by default, shared sequence space) | `tests/test_system_frames.py`, `tests/test_system_frames_runtimes.py`, `tests/test_stream_cross_lang.py` |

Each row of the table corresponds to a real test (or set of tests) in the
repository — there is no "informal" conformance.

## 8. Versioning the wire format

If a future change deliberately alters anything specified in this document:

1. Update this page to describe the new format.
2. Bump the **major** version in `pyproject.toml` (any wire-format change
   is breaking, since pre-existing peers won't interoperate).
3. Run `python tests/check_golden.py --update` and commit the new golden
   files in the same commit as the version bump, with a `CHANGELOG.md`
   entry that explicitly says "wire-format change".
4. Add the previous-format goldens (if you want to keep dual-decoding
   capability) to `tests/golden/legacy/` and document a migration path.

Wire-format changes outside this process MUST be treated as bugs.

## 9. System messages

A *system message* is one of struct-frame's own messages (heartbeat, ping, link
tests, RPC envelopes) sent on the same link as the application's frames. The
messages are declared in the built-in schema
[`sf_system.sf`](https://github.com/mylonics/struct-frame/blob/main/src/struct_frame/builtin/sf_system.sf),
whose package name `sf_system` is reserved.

### 9.1 Layout

A system message is an ordinary frame of the profile in use ([§ 3](#3-frame-format))
whose message id is **0**. Its payload starts with a one-byte system message id:

```
<profile header, MSG_ID = 0> [SYS_MSG_ID] [fixed fields] [tail] <profile CRC, if any>
```

It works with every header and payload type, including header None (IPC).

* **Message id** — `MSG_ID` is `0x00`. On payload types with a package byte
  (`ExtendedMsgIds`, `Extended`, `ExtendedMultiSystemStream`) `PKG_ID` is
  `0x00` as well; a frame with `MSG_ID` 0 and a non-zero `PKG_ID` is an
  ordinary (unknown) application id.
* **Reserved application ids** — no application message may use an effective
  id whose low byte is 0: id 0 itself, and ids such as 256 or 512 in a package
  without a package id, which a package-byte profile would put on the wire as
  `MSG_ID` 0. The generator rejects them (`SF0349`).
* `SYS_MSG_ID` — the system message id. System ids are their own id space:
  `0x01`–`0x7F` struct-frame core, `0x80`–`0xEF` reserved, `0xF0`–`0xFF` vendor use.
* **Fixed fields** — the message's fields, encoded as in [§ 2](#2-payload-encoding).
* **Tail** — for some messages (table below) a raw tail follows the fixed
  fields. A tail needs a length field: its size is `LEN − 1 − fixed size`, at
  most `min(MAX_TAIL, max payload − 1 − fixed size)` where `MAX_TAIL` = 1024 and
  the max payload is 255 for a 1-byte length and 65535 for a 2-byte one. On
  profiles without a length field (`Minimal`: `Sensor`, `IPC`) every system
  message is sent with an empty tail and its payload is exactly `1 + fixed size`
  bytes. Encoders refuse, never truncate, a tail that does not fit, and any tail
  on a message without one or on a profile without a length field.
* `LEN` — where the profile has a length field, it counts the whole payload
  (`1 + fixed size + tail`), as for any message.
* `SEQ`, `SYS`, `COMP` — the profile's own header fields, where it has them. A
  sender numbers its system messages and application frames from **one**
  sequence counter. On profiles without `SYS`/`COMP` the sender is `(0, 0)`,
  meaning the node at the other end of the link.
* `CRC1`, `CRC2` — the profile's Fletcher-16 ([§ 4](#4-checksum)) with the
  magic bytes of the *system message* (selected by `SYS_MSG_ID`) mixed in.
  There is no extension split.

| `SYS_MSG_ID` | Message | Fixed size | Magic | Tail |
|---|---|---|---|---|
| `0x01` | Heartbeat | 18 | 58, 250 | no |
| `0x02` | LinkStats | 40 | 88, 134 | no |
| `0x10` | Ping | 14 | 28, 82 | yes |
| `0x11` | Pong | 14 | 25, 56 | yes |
| `0x20` | LinkTestStart | 20 | 70, 72 | no |
| `0x21` | LinkTestAck | 4 | 11, 22 | no |
| `0x22` | LinkTestData | 5 | 9, 15 | yes |
| `0x23` | LinkTestStop | 1 | 2, 2 | no |
| `0x24` | LinkTestReport | 41 | 107, 39 | no |
| `0x30` | RpcRequest | 8 | 31, 99 | yes |
| `0x31` | RpcResponse | 7 | 24, 68 | yes |

### 9.2 Reader behaviour

A conforming reader parses a frame exactly as it parses any frame of the
profile, and then:

| Case | Behaviour |
|---|---|
| `MSG_ID` 0 (and `PKG_ID` 0, or no package byte), profile with a length field | Once the frame is complete, check that `LEN ≥ 1`, that `SYS_MSG_ID` (the first payload byte) is known, and that `LEN − 1` lies between the message's fixed size and its fixed size plus `MAX_TAIL` (plus 0 for messages without a tail). If not, the frame is *rejected*: count it in `cnt_system_rejected` and skip it whole; the length field keeps the reader in sync. Otherwise verify the CRC with that message's magic. |
| `MSG_ID` 0, profile without a length field | Read one more byte, `SYS_MSG_ID`. A known id gives the frame size, `1 + fixed size`. An unknown id is rejected (`cnt_system_rejected`) and the reader resynchronises as for any unknown message id. |
| `MSG_ID` 0 with `PKG_ID` ≠ 0 | An ordinary unknown application id. |
| CRC failure on an id-0 frame | An ordinary CRC failure (`cnt_crc_failures`). |

The application's message-info lookup is never consulted for id 0, and no
length-error count (`cnt_len_errors`) is made for it.

A valid system message:

1. **Is hidden by default.** It is counted in `cnt_system_frames` and not
   returned, so application code that only knows application message ids never
   sees one. When the application opts in (`deliver_system_frames` /
   `DeliverSystemFrames` / `set_deliver_system_frames`), it is returned flagged
   `is_system`, with `msg_id` set to `SYS_MSG_ID` and the payload starting
   *after* the `SYS_MSG_ID` byte (fixed fields, then the tail).
2. **Shares the sequence space** of the application frames: sequence gaps are
   counted across both kinds of frame in `cnt_seq_gaps`.
3. Reports `sequence`, `system_id`, `component_id` (and `package_id` 0) from
   the profile header, like any frame.

C and C++ readers can compile the support out with `SF_DISABLE_SYSTEM_FRAMES`:
id 0 is then an ordinary unknown id. On a profile with a length field such a
reader (like a runtime that predates system messages) skips id-0 frames and
stays in sync.

### 9.3 Test vectors

`tests/test_system_frames.py` builds these frames from the description above
(no runtime code), and every runtime must encode and decode them byte for byte
(`tests/test_system_frames_runtimes.py`). The custom profile is a Tiny header
(start byte `0x71`) with the `Default` payload type; "given" ids are passed to
the encoder but the profile has no field for them.

| Profile | Message | SEQ, SYS, COMP | Tail | Frame |
|---|---|---|---|---|
| Standard | LinkTestStop{test_id=3} | — | — | `90 71 02 00 23 03 2C A7` |
| Standard | Heartbeat{uptime_ms=1234, counter=5, wire_hash=0xDEADBEEF, interval_ms=1000, protocol_version=1} | — (given 7, 4, 5) | — | `90 71 13 00 01 D2 04 00 00 05 00 00 00 EF BE AD DE E8 03 01 00 00 00 47 85` |
| Tiny + Default (custom) | Ping{t_send_us=0x0102030405060708, seq=9, target_sys=3, target_comp=4} | — | AA BB CC | `71 12 00 10 08 07 06 05 04 03 02 01 09 00 00 00 03 04 AA BB CC F5 E0` |
| Sensor | Heartbeat{uptime_ms=0xFFFFFFFF, counter=1, interval_ms=250, protocol_version=1, node_type=2, state=1, flags=6} | — | — | `70 00 01 FF FF FF FF 01 00 00 00 00 00 00 00 FA 00 01 02 01 06` |
| IPC | Heartbeat{uptime_ms=60000, counter=2, wire_hash=0x01020304, interval_ms=100, protocol_version=1, state=1} | — | — | `00 01 60 EA 00 00 02 00 00 00 04 03 02 01 64 00 01 00 01 00` |
| Bulk | RpcRequest{call_id=0x1234, payload_id=0x0102, payload_magic1=0x11, payload_magic2=0x22, target_sys=1, target_comp=2} | — | 00 01 … 09 | `90 74 13 00 00 00 30 34 12 02 01 11 22 01 02 00 01 02 03 04 05 06 07 08 09 71 3C` |
| Network | Ping{t_send_us=99, seq=0xFFFFFFFF} | 255, 6, 7 | 01 | `90 78 FF 06 07 10 00 00 00 10 63 00 00 00 00 00 00 00 FF FF FF FF 00 00 01 FA 9A` |
| Network | LinkTestStop{test_id=3} | 1, 2, 3 | — | `90 78 01 02 03 02 00 00 00 23 03 32 E5` |

Mixed streams of application frames, system messages, garbage and rejected
id-0 frames are decoded by every runtime and compared, hidden and delivered, at
several chunk sizes in `tests/test_stream_cross_lang.py`.

### 9.4 Wire hash

Every generated package carries a `WIRE_HASH` constant (`uint32`), a fingerprint of its
base wire contract that heartbeats report so nodes can notice a peer built from another
schema. It is FNV-1a-32 (offset basis `0x811C9DC5`, prime `0x01000193`) over:

1. the package id (one byte, 0 when the package has none), then
2. for every message with an id, in effective-id order, the little-endian record
   `effective id (u16), magic1 (u8), magic2 (u8), base size (u32), minimum size (u32),
   variable flag (u8)`, where the minimum size equals the base size for fixed messages.

Renaming, documentation, id-less structs and extension fields leave it unchanged; any
change to ids, magic bytes, base or minimum sizes, or the variable flag changes it. The
name `WIRE_HASH` is therefore reserved for constants. The built-in `sf_system` package's
value is `2865079104` (`tests/test_wire_hash.py`).

A node whose schema spans several packages reports one value, the **combined wire hash**:
FNV-1a-32 (same basis and prime) over each package's `WIRE_HASH` as a little-endian `u32`,
with the packages ordered by package id (0 when a package has none) and then by name in
byte order. The combined hash of one package is that package's own `WIRE_HASH`, so a
single-package node may report either. The built-in `sf_system` package is not part of it
(heartbeats carry `protocol_version` for that).

The generator emits the combined value over the packages it generated together:

| Language | Name |
|---|---|
| C | `STRUCTFRAME_ALL_WIRE_HASH` in `structframe_all.h` |
| C++ | `structframe::WIRE_HASH` in `structframe_all.hpp` |
| Python | `WIRE_HASH` in the `structframe` package |
| TypeScript / JavaScript | `WIRE_HASH` exported from the runtime `index` |
| C# | `StructFrame.AllPackages.WIRE_HASH` |
| Rust | `WIRE_HASH` at the crate root, computed at compile time over every package in the crate |

Every runtime computes it from the per-package values too: `combine_wire_hashes`
(Python `system_node`, C++ `sf_node.hpp`, Rust), `combineWireHashes` (TS/JS),
`sf_combine_wire_hashes` (C `sf_node.h`) and `WireHash.Combine` (C#). Test vector: `fleet`
(id 3, `1033088600`), `sensor_data` (id 1, `1757541289`) and `actuator_control` (id 2,
`1336393183`) combine to `3639316964` (`tests/test_combined_wire_hash.py`).

### 9.5 Heartbeat and the node

A *node* is one endpoint of a link: a frame reader with system messages delivered, the
transmit sequence counter, the node's `(SYS, COMP)` and its services. It reads no clock;
every operation is given the time in milliseconds. All time and counter comparisons use
wrap-safe 32-bit arithmetic: `diff(a, b)` is `a − b` modulo 2³², read as a signed 32-bit value.

**Transmit.** Application frames and system messages are numbered from one sequence counter.
A frame the link refuses ("would block") is not sent and uses no sequence number.

**Sending heartbeats** (when enabled; default interval 1000 ms):

- The first poll sends the first heartbeat and sets `next = now + interval`. Later, a poll
  with `diff(now, next) ≥ 0` sends one heartbeat; then `next = now + interval` if
  `diff(now, next) ≥ interval` (no burst catch-up), else `next = next + interval` (no drift).
- `counter` starts at 0 and advances by one per heartbeat sent *or refused* (a refused
  heartbeat is skipped, not retried, and its number is used up). `uptime_ms` is
  `now − first poll`. `wire_hash` is the node's (0 when unknown), `protocol_version` is
  `PROTOCOL_VERSION`, `flags` holds the node's `Capability` bits (`LINK_STATS` when it sends
  link statistics), and `interval_ms`, `node_type`, `state` are the node's settings.
- With link statistics every N heartbeats, a `LinkStats` follows each heartbeat whose
  `counter % N == 0`. Its fields are the node's received bytes and valid frames (application
  and system), its sent bytes and frames, and its reader's CRC failures, sync recoveries,
  sequence gaps and length errors.

**Tracking peers.** A node tracks the heartbeats it hears whether or not it sends its own. A
peer is identified by the `(SYS, COMP)` of the frame header, `(0, 0)` on profiles without
them. The table holds a fixed number of peers (16 by default); a new peer beyond that is
ignored and counted (`peers_dropped`). Peers are never removed, only marked down.

On a heartbeat from a peer not in the table: add it with the heartbeat's values, mark it up,
raise `peer_up`, then `schema_mismatch` if both the node's and the peer's hashes are non-zero
and differ. On a heartbeat from a known peer, in this order:

1. It is a **restart** if `diff(counter, previous counter) < 0` or
   `diff(uptime_ms, previous uptime_ms) < 0`. Otherwise, if the peer is up,
   `lost += max(0, diff(counter, previous counter) − 1)`.
2. Record the heartbeat's values and the time it arrived.
3. Raise `restart` (if it was one), then `state_change(old, new)` if the state changed, then
   `schema_mismatch` if the peer's hash changed and the hashes now mismatch (so a mismatch is
   reported once per change of the peer's hash), then `peer_up` if the peer was down.

A received `LinkStats` is stored on its peer and raises `link_stats`; one from a node not in
the table is ignored.

**Timeouts.** Each poll first checks the peers, in the order they were first heard: an up peer
whose `diff(now, last heard) > k × its advertised interval` (k = 3 by default) goes down and
raises `peer_down`. Exactly `k × interval` is still up. A peer that advertises interval 0
never times out. Then the poll runs the heartbeat schedule above.

`tests/node/` replays the same scripts through every runtime's node and compares the
transcripts (`tests/test_node_cross_lang.py`).

### 9.6 Latency (Ping/Pong)

**Responder.** A node answers a `Ping` whose `(target_sys, target_comp)` addresses it (0 is a
wildcard in each field) with a `Pong` carrying the Ping's `t_send_us` and `seq` unchanged,
`max_tail` = the profile's tail limit for `Pong` (§ 9.1), and the Ping's tail when it fits that
limit, else an empty tail. The responder reads no clock. It is on by default.

**Probe.** An initiator sends Pings with `seq` counting from 0 (u32) and `t_send_us` from its
own microsecond clock, and records each as outstanding before writing it. A Pong whose `seq`
is outstanding gives `rtt = now − t_send_us` (never below 0); a Pong for any other `seq`
counts as *late*. With a non-zero target, Pongs from other nodes are ignored. Pings outstanding
longer than the timeout count as *lost* when the probe expires them. The report is computed
over the round-trip times:

- `min`, `max`, `mean` (arithmetic);
- `p50`, `p95`, `p99` by nearest rank: sort ascending, take index `ceil(p/100 × n) − 1`;
- `jitter`: the mean of `|rtt[i] − rtt[i−1]|` over the received Pings in `seq` order (0 with
  fewer than two).

### 9.7 Link tests

**Pattern.** Data frame `seq` of a session carries `prbs(seed, test_id, seq, payload_size)`:

```
splitmix32(x): x = x + 0x9E3779B9; x ^= x >> 16; x *= 0x85EBCA6B; x ^= x >> 13;
               x *= 0xC2B2AE35; x ^= x >> 16                     (all mod 2^32)
x = splitmix32(splitmix32(seed ^ test_id) ^ seq), or 0x9E3779B9 if that is 0
byte i:        x ^= x << 13; x ^= x >> 17; x ^= x << 5; output x & 0xFF   (mod 2^32)
```

`prbs(1, 2, 3, 8)` is `5E DD 6F C3 59 98 A6 37`; `tests/test_link_test.py` pins more.

**Session.**

1. The initiator sends `LinkTestStart`. The responder answers `LinkTestAck` with `max_tail` =
   its tail limit for `LinkTestData`, and `status`: `BUSY` if another session runs (an
   identical repeat of the running session's Start from the same node is acked `OK`),
   `UNSUPPORTED` for an unknown mode, `TOO_LARGE` if `payload_size` exceeds `max_tail`, else
   `OK`, which starts the session. Starts for another node are ignored.
2. Data frames are `LinkTestData{seq from 0, test_id}` with the pattern as their tail. The
   sending side (initiator in `UPLINK` and `ECHO`, responder in `DOWNLINK`) sends from its
   poll, paced so frame `n` is due at `start + n × 1000 / rate_hz` ms (`rate_hz` 0: as fast as
   the link accepts, at most 32 frames per poll), until `frame_count` frames or `duration_ms`
   have passed (0 = unlimited). A frame the link refuses is retried, never skipped. In `ECHO`
   the responder sends each data frame of the session back unchanged.
3. `LinkTestStop{test_id}` ends the session. In `UPLINK` the responder answers with its
   `LinkTestReport` (and resends it if the Stop is repeated); in the other modes the initiator
   computes the report itself. A responder ends a session on its own after
   `duration_ms + 2000` ms without data.

**Counting**, on the receiving side, for each data frame of the session (matching `test_id`
and sender), with `highest` starting at −1 and a window of the 256 sequence numbers ending at
`highest`:

1. A tail different from the pattern: `corrupted += 1`; nothing else changes.
2. `seq > highest`: `missing += seq − highest − 1`, mark `seq`, `highest = seq`.
3. Inside the window and not marked: `reordered += 1`, `missing −= 1`, mark it.
4. Inside the window and marked, or older than the window: `duplicate += 1`; stop.
5. After 2 or 3: `received += 1`, `bytes_received +=` the frame's size on the wire, and the
   receive time is recorded (first and last; `first_to_last_us` is their difference). A
   responder uses its millisecond time × 1000.

At the end, `lost = missing`, plus `frame_count − (highest + 1)` when `frame_count` was set and
larger; `crc_failures` and `sync_recoveries` are the receiver's diagnostics since the session
started. Throughput is `bytes_received × 10⁶ / first_to_last_us` B/s (frames/s likewise;
goodput uses `frames_received × payload_size`). An integrity run passes when nothing was
corrupted, lost or duplicated.

`tests/node/` checks these rules in every runtime with scripted sessions, and
`tests/test_relay_harness.py` runs every initiator against the Python and C responders through
a faulty relay.
