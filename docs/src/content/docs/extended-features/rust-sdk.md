---
title: Rust SDK
description: Using the generated Rust code and frame SDK for encoding and decoding struct-frame messages.
---

struct-frame can generate Rust message structs and a complete frame parsing SDK. The generated crate is self-contained with no external runtime dependencies beyond the Rust standard library, and it also builds without it (`no_std`, see [below](#without-std-no_std)).

## Requirements

- Rust stable (1.60+)
- Cargo

## Generating Rust Code

```bash
struct-frame messages.sf --build-rust --rust-path generated/rust/
```

### Generated Output

```
generated/rust/
├── Cargo.toml                    # Crate manifest (always generated)
├── lib.rs                        # Crate root re-exporting all modules
├── <package>.structframe.rs      # Message structs (one file per package)
├── frame_base.rs                 # FrameMsgInfo, StructFrameMessage trait, fletcher_checksum
├── frame_headers.rs              # Header configurations (None, Tiny, Basic)
├── payload_types.rs              # Payload configurations and types
└── frame_profiles.rs             # Profiles, encoders, parsers, BufferWriter/Reader, AccumulatingReader
```

### Cargo Dependency

In your consuming crate's `Cargo.toml`, add:

```toml
[dependencies]
struct_frame_sdk = { path = "generated/rust" }
```

Then in your source:

```rust
use struct_frame_sdk::example::Status;
use struct_frame_sdk::{
    encode_message_crc, AccumulatingReader,
    PROFILE_STANDARD_CONFIG,
};
```

### Without std (`no_std`)

For firmware, turn off the crate's default `std` feature:

```toml
[dependencies]
struct_frame_sdk = { path = "generated/rust", default-features = false }
```

The crate is then `#![no_std]` and uses only `core` and `alloc`, so the target needs a global
allocator (for example `embedded-alloc`). Everything below works without `std`: the message
structs, encoding and decoding on every profile (`BufferWriter`, `BufferReader`,
`AccumulatingReader`), system messages and the `SystemNode` with its heartbeat service. The
`std` feature adds what needs threads or a hash map: `StructFrameSdk` (`struct_frame_sdk`), the
latency probe (`latency`) and link tests (`link_test`).

`tests/test_rust_no_std.py` checks the crate without `std`, builds it for bare-metal targets
(CI builds `thumbv7em-none-eabihf`), and runs a program against the `no_std` build that
round-trips frames on every profile and exchanges heartbeats between two nodes.

## Message Structs

Each message is generated as a plain Rust struct implementing the `StructFrameMessage` trait:

```rust
pub struct Status {
    pub id: u32,
    pub value: f32,
}
```

### StructFrameMessage Trait

```rust
pub trait StructFrameMessage {
    const MSG_ID: u16;
    const MAX_SIZE: usize;
    const MAGIC1: u8;
    const MAGIC2: u8;
    const IS_VARIABLE: bool;

    fn pack(&self, buffer: &mut [u8]) -> usize;
    fn pack_max_size(&self, buffer: &mut [u8]) -> usize;
    fn unpack(buffer: &[u8]) -> Option<Self> where Self: Sized;
}
```

`pack` serializes the message into `buffer` and returns the number of bytes written. `unpack` deserializes from a byte slice and returns the struct.

## Frame Profiles

Five pre-built profiles cover the most common framing configurations:

| Constant | Header | Payload | Use Case |
|----------|--------|---------|----------|
| `PROFILE_STANDARD_CONFIG` | Basic | Default | General serial / UART |
| `PROFILE_SENSOR_CONFIG` | Tiny | Minimal | Low-bandwidth sensors |
| `PROFILE_IPC_CONFIG` | None | Minimal | Trusted inter-process |
| `PROFILE_BULK_CONFIG` | Basic | Extended | Large data transfers |
| `PROFILE_NETWORK_CONFIG` | Basic | ExtendedMultiSystemStream | Multi-system networking |

## Encoding

### Single Message

```rust no-compile
use struct_frame_sdk::example::Status;
use struct_frame_sdk::{encode_message_crc, PROFILE_STANDARD_CONFIG};

let msg = Status { id: 42, value: 3.14 };

let mut buffer = [0u8; 1024];
let written = encode_message_crc(&PROFILE_STANDARD_CONFIG, &mut buffer, &msg, 0);

// buffer[..written] contains the complete framed message
send_bytes(&buffer[..written]);
```

### Minimal (No CRC / No Length)

```rust no-compile
use struct_frame_sdk::{encode_message_minimal, PROFILE_IPC_CONFIG};

let written = encode_message_minimal(&PROFILE_IPC_CONFIG, &mut buffer, &msg);
```

### Encoding Multiple Messages with BufferWriter

```rust no-compile
use struct_frame_sdk::{BufferWriter, PROFILE_STANDARD_CONFIG};

let mut writer = BufferWriter::new(PROFILE_STANDARD_CONFIG, 4096);

writer.write_crc(&msg1, 0);
writer.write_crc(&msg2, 0);
writer.write_crc(&msg3, 0);

send_bytes(writer.data());
```

## Decoding

### Buffer Mode (Recommended)

`AccumulatingReader` handles partial frames across buffer boundaries. It copies what you give it into an internal buffer of the capacity you pass to `new`: drain it with `try_next` after every `add_data`, and keep each chunk smaller than the capacity minus one pending partial frame. Bytes that do not fit are dropped and counted in `cnt_failed_bytes` / `cnt_sync_recoveries` (the C, C++, Python and TypeScript buffer modes read your slice in place and have no such limit):

```rust no-compile
use struct_frame_sdk::{AccumulatingReader, MessageInfo, PROFILE_STANDARD_CONFIG};

let mut reader = AccumulatingReader::new(PROFILE_STANDARD_CONFIG, 4096);

// Feed received data (may contain partial or multiple frames)
reader.add_data(&received_bytes);

// Drain all complete messages
let get_info = |id: u16| -> Option<MessageInfo> {
    match id {
        Status::MSG_ID => Some(Status::message_info()),
        _ => None,
    }
};
while let Some(info) = reader.next(&get_info) {
    if info.valid {
        if let Some(msg) = Status::unpack(&info.msg_data) {
            println!("ID: {}, Value: {}", msg.id, msg.value);
        }
    }
}
```

### Stream Mode (Byte-by-Byte)

Useful when receiving from a serial port or UART one byte at a time:

```rust no-compile
let mut reader = AccumulatingReader::new(PROFILE_STANDARD_CONFIG, 4096);
let get_info = |id: u16| -> Option<MessageInfo> {
    match id {
        Status::MSG_ID => Some(Status::message_info()),
        _ => None,
    }
};

for byte in uart.bytes() {
    reader.add_data(&[byte?]);
    if let Some(info) = reader.next(&get_info) {
        if info.valid {
            if let Some(msg) = Status::unpack(&info.msg_data) {
                // handle message
            }
        }
    }
}
```

### Parsing Multiple Messages with BufferReader

For pre-loaded buffers containing multiple complete frames:

```rust no-compile
use struct_frame_sdk::{BufferReader, MessageInfo, PROFILE_STANDARD_CONFIG};

let get_info = |id: u16| -> Option<MessageInfo> {
    match id {
        Status::MSG_ID => Some(Status::message_info()),
        _ => None,
    }
};
let mut reader = BufferReader::new(PROFILE_STANDARD_CONFIG, data.to_vec());

while let Some(info) = reader.next(&get_info) {
    if info.valid {
        match info.msg_id {
            Status::MSG_ID => {
                if let Some(msg) = Status::unpack(&info.msg_data) {
                    // handle
                }
            }
            _ => {}
        }
    }
}
```

## FrameMsgInfo

`AccumulatingReader::next(&get_info)` and `BufferReader::next(&get_info)` return a `FrameMsgInfo`:

```rust
pub struct FrameMsgInfo {
    pub valid: bool,       // CRC check passed (always true for minimal profiles)
    pub msg_id: u16,       // Message identifier
    pub msg_len: usize,    // Payload length in bytes
    pub frame_size: usize, // Total frame size including headers + footer
    pub package_id: u8,    // Package identifier (0 if not present)
    pub sequence: u8,      // Sequence counter (0 if not present)
    pub system_id: u8,     // System ID (Network profile only)
    pub component_id: u8,  // Component ID (Network profile only)
    pub payload: Vec<u8>,  // Raw message bytes; pass to M::unpack()
}
```

## Discriminating Message Types

When a buffer may contain different message types, match on `msg_id`:

```rust no-compile
use struct_frame_sdk::example::{Status, Command};

let get_info = |id: u16| -> Option<MessageInfo> {
    match id {
        Status::MSG_ID  => Some(Status::message_info()),
        Command::MSG_ID => Some(Command::message_info()),
        _ => None,
    }
};
while let Some(info) = reader.next(&get_info) {
    if !info.valid { continue; }
    match info.msg_id {
        Status::MSG_ID  => {
            if let Some(msg) = Status::unpack(&info.msg_data) { handle_status(msg); }
        }
        Command::MSG_ID => {
            if let Some(msg) = Command::unpack(&info.msg_data) { handle_command(msg); }
        }
        _ => { /* unknown message */ }
    }
}
```

## Heartbeat

`StructFrameSdk` can run a `SystemNode` on its link (conformance § 9.5). The node sends
`Heartbeat` messages, tracks the peers it hears and raises events. It handles system messages
(message id 0) before any handler lookup, and application frames are dispatched as before.
The node is sans-IO: you call `poll` with a millisecond clock, and it writes through the
`NodeIo` you give it. Without `enable_node` the SDK behaves exactly as before.

```rust no-compile
use struct_frame_sdk::system_node::{HeartbeatConfig, NodeConfig, NodeIo, Peer};
use struct_frame_sdk::{new_network_reader, StructFrameSdk, WIRE_HASH}; // WIRE_HASH: every package

struct Link { port: SerialPort }

impl NodeIo for Link {
    fn write(&mut self, frame: &[u8]) -> bool { self.port.write_all(frame).is_ok() }
    fn on_peer_up(&mut self, p: &Peer) { println!("peer {}/{} up", p.sys_id, p.comp_id); }
    fn on_peer_down(&mut self, p: &Peer) { println!("peer {}/{} down", p.sys_id, p.comp_id); }
}

let mut sdk = StructFrameSdk::new(new_network_reader(4096), get_message_info);
sdk.enable_node(
    NodeConfig {
        sys_id: 1,
        comp_id: 1,
        wire_hash: WIRE_HASH,
        heartbeat: HeartbeatConfig { enabled: true, interval_ms: 1000, ..Default::default() },
        ..Default::default()
    },
    Link { port },
);

loop {
    let now_ms = start.elapsed().as_millis() as u32; // a wrapping u32 clock is fine
    sdk.inject_data_at(&received_bytes, now_ms);    // app frames reach subscribe() handlers
    sdk.poll(now_ms);                                // heartbeats and peer timeouts
    sdk.send_via_node(&status);                      // shares the node's sequence and ids
}
```

- **Writing:** a closure `FnMut(&[u8]) -> bool` is also a `NodeIo` (with no events). Return
  false when the link would block.
- **Node access:** `sdk.node()` and `sdk.node_mut()` give the node: its `state`, heartbeat
  settings, `peers()`, `diagnostics()` and `send_system`.
- **Diagnostics:** `sdk.diagnostics()` returns the reader counters, including
  `cnt_valid_frames`.
- **Header fields:** `sdk.send(&msg, SendOptions { seq, sys_id, comp_id }, transport)` sends
  without a node. On profiles that carry them, it sets the sequence number and the
  system/component ids.
- **Without the SDK:** `system_node::SystemNode` also works on its own. Call
  `SystemNode::new(config, get_message_info, io, settings)`, then `feed` and `poll`.

**Latency and link tests.** Every node answers Pings (`respond_to_ping`, on by default). The
sans-IO services in `latency` and `link_test` work on the SDK's node too; there is no SDK
helper. Create them on `sdk.node_mut().unwrap()`. Pass a microsecond clock, for example
`LatencyProbe::new(node, move || start.elapsed().as_micros() as u64, LatencyProbeConfig::default())`,
`LinkTestRunner::new(node, clock_us, (2, 1))` or `LinkTestResponder::new(node)` (which advertises
`LINK_TEST`). They register handlers and a poller on the node, so `sdk.inject_data_at` delivers
the replies and `sdk.poll` drives the senders. The value you keep is a cloneable handle that
shares the session's state. Its sending methods take the node: `probe.send(node)`,
`runner.start(node, LinkTestParams { mode, frame_count, ..Default::default() })` and
`runner.stop(node)`. Read the results with `probe.report()` and `runner.result()`.

## Build Integration

Add a `build.rs` to regenerate Rust code whenever the schema changes:

```rust
// build.rs
fn main() {
    println!("cargo:rerun-if-changed=schema/messages.sf");
    std::process::Command::new("python")
        .args(["-m", "struct_frame", "schema/messages.sf",
               "--build-rust", "--rust-path", "generated/rust/"])
        .status()
        .expect("struct-frame code generation failed");
}
```
