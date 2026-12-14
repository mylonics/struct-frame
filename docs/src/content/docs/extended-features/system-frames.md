---
title: System Messages
description: struct-frame's own messages (heartbeat, ping, link tests, RPC) on the same link as your frames.
---

System messages are struct-frame's own messages, sent next to your application's frames:
heartbeats, ping/pong probes, link-test traffic and RPC envelopes. A system message is an
ordinary frame of the profile you already use, with **message id 0**; its payload starts
with a system message id, so system messages never collide with your messages, and every
reader in every language understands them.

The messages are declared in the built-in schema
[`sf_system.sf`](https://github.com/mylonics/struct-frame/blob/main/src/struct_frame/builtin/sf_system.sf)
and are pre-generated into each runtime, so there is nothing to generate. The package name
`sf_system` is reserved, and so is message id 0: the generator rejects a message declared
`@0`, and any id whose low byte is 0 (such as `@256` in a package without a package id).
See [Message Definitions](/struct-frame/basic-usage/message-definitions/#message-ids).

## Where they work

Every profile carries them, including IPC (no header):

```
<profile header, MSG_ID = 0> [SYS_MSG_ID] [fixed fields] [tail] <profile CRC, if any>
```

| Profile | A Heartbeat starts with |
|---|---|
| Standard | `90 71 13 00 01` (length 19, id 0, Heartbeat) |
| Sensor | `70 00 01` |
| IPC | `00 01` |
| Bulk | `90 74 13 00 00 00 01` (package 0, id 0) |
| Network | `90 78 SEQ SYS COMP 13 00 00 00 01` |

A system message uses whatever the profile's frames carry: the CRC (with the system
message's magic bytes), the length, and the sequence, system and component ids. On profiles
without system and component ids the sender is `(0, 0)`, the node at the other end of the
link, so a shared bus needs a profile that has them, as it does for application frames. The
exact layout is in [Conformance § 9](/struct-frame/reference/conformance/#9-system-messages).

## Receiving

Readers recognise system messages on their own. By default they **hide** them: the frame is
consumed and counted in the reader's diagnostics (`cnt_system_frames`), and your code never
sees it. Turn delivery on to receive them; a delivered frame has `is_system` set, its message
id is the system message id, and its data starts after that id byte.

An id-0 frame whose system message id is unknown, or whose length does not fit the message,
is dropped and counted in `cnt_system_rejected`. On profiles with a length field the reader
skips exactly that frame and loses nothing else; this is also what a reader built without
system-message support (or an older runtime) does with every system message, so a peer that
sends heartbeats does not disturb it.

### Python

```python
from structframe import frame_profiles, sf_system, system_frames

reader = frame_profiles.AccumulatingReader(frame_profiles.PROFILE_STANDARD_CONFIG,
                                           get_message_info=get_message_info,
                                           deliver_system_frames=True)
reader.add_data(data)
while (frame := reader.try_next()) is not None:
    if frame.valid and frame.is_system:
        message, tail = system_frames.decode(frame)
        if isinstance(message, sf_system.Heartbeat):
            print(frame.system_id, message.uptime_ms)
```

### TypeScript / JavaScript

```ts no-compile
import { AccumulatingReader, ProfileStandardConfig, decodeSystemMessage, sfSystem } from './index';

const reader = new AccumulatingReader(ProfileStandardConfig, getMessageInfo, 1024, true);
reader.addData(data);
let frame;
while ((frame = reader.tryNext()) !== null) {
  if (frame.valid && frame.isSystem) {
    const { message, tail } = decodeSystemMessage(frame);
    if (message instanceof sfSystem.Heartbeat) console.log(frame.systemId, message.uptimeMs);
  }
}
```

### C

```c no-compile
uint8_t internal[1100];
accumulating_reader_t reader;
accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal, sizeof internal,
                         structframe_all_get_message_info);
accumulating_reader_set_deliver_system_frames(&reader, true);
accumulating_reader_add_data(&reader, data, len);
frame_msg_info_t frame;
while (accumulating_reader_try_next(&reader, &frame)) {
    if (frame.valid && frame.is_system && frame.msg_id == SF_SYSTEM_HEARTBEAT_MSG_ID) {
        SfSystemHeartbeat hb;
        SfSystemHeartbeat_deserialize(frame.msg_data, frame.msg_len, &hb);
    }
}
```

### C++

```cpp no-compile
ProfileReader<ProfileStandardConfig, 1100> reader(mypkg::get_message_info);
reader.set_deliver_system_frames(true);
reader.add_data(data, len);
FrameMsgInfo frame;
while (reader.try_next(frame)) {
  if (frame.valid && frame.is_system && frame.msg_id == sf_system::Heartbeat::MSG_ID) {
    sf_system::Heartbeat hb;
    hb.deserialize(frame.msg_data, frame.msg_len);
    size_t tail_size = 0;
    const uint8_t* tail = system_frames::tail(frame, tail_size);
  }
}
```

### C#

```csharp no-compile
var reader = new AccumulatingReader(Profiles.Standard, 1100, MessageDefinitions.GetMessageInfo)
{
    DeliverSystemFrames = true,
};
reader.AddData(data);
while (reader.TryNext(out var frame))
{
    if (frame.Valid && frame.IsSystem)
    {
        var (message, tail) = SystemFrames.Decode(frame);
    }
}
```

### Rust

```rust no-compile
let mut reader = AccumulatingReader::with_message_info(PROFILE_STANDARD_CONFIG, 1100, get_message_info);
reader.set_deliver_system_frames(true);
reader.add_data(&data);
while let Some(frame) = reader.next_frame() {
    if frame.valid && frame.is_system {
        if let Some((hb, _tail)) = system_frames::decode::<sf_system::Heartbeat>(&frame) {
            println!("{} {}", frame.system_id, hb.uptime_ms);
        }
    }
}
```

## Sending

Each runtime encodes a system message as an id-0 frame of your profile. Ping, Pong,
LinkTestData, RpcRequest and RpcResponse take an optional raw *tail* after their fields; the
other messages take none. A tail needs a length field, so on Sensor and IPC every system
message goes without one (Ping and Pong still work, without padding). The largest tail is
`MAX_TAIL` = 1024 bytes, less on profiles with a 1-byte length (Standard: 255 − 1 − the
message's fixed size, e.g. 240 for a Ping). Encoders refuse a tail that does not fit rather
than truncate it. Each runtime tells you the limit for a profile and message:
`system_frames.tail_limit(config, msg_id)` (Python), `systemTailLimit(config, msgId)` (TS/JS),
`profile_system_tail_limit(&config, msg_id)` (C), `system_frames::tail_limit<Config>(msg_id)`
(C++), `SystemFrames.TailLimit(config, msgId)` (C#) and `system_frames::tail_limit(&config,
msg_id)` (Rust). A reader that must receive the largest frames needs an internal buffer of
at least 1048 bytes.

```python
frame = system_frames.encode(frame_profiles.PROFILE_STANDARD_CONFIG,
                             sf_system.Ping(t_send_us=now_us, seq=1), tail=b"padding",
                             seq=tx_seq, sys_id=1, comp_id=1)
```

```ts no-compile
const frame = encodeSystemMessage(ProfileStandardConfig, new sfSystem.Ping({ tSendUs: nowUs, seq: 1 }),
                                  { tail: padding, seq: txSeq, sysId: 1, compId: 1 });
```

```c no-compile
SfSystemPing ping = {0};
ping.seq = 1;
uint8_t fixed[SF_SYSTEM_PING_MAX_SIZE];
size_t fixed_size = SfSystemPing_serialize(&ping, fixed);
uint8_t buf[64];
size_t n = profile_encode_system_frame(&PROFILE_STANDARD_CONFIG, buf, sizeof buf, tx_seq, 1, 1,
                                       SF_SYSTEM_PING_MSG_ID, fixed, fixed_size, NULL, 0);
```

```cpp no-compile
sf_system::Ping ping{};
ping.seq = 1;
uint8_t buf[64];
size_t n = system_frames::encode<ProfileStandardConfig>(buf, sizeof buf, ping, nullptr, 0, tx_seq, 1, 1);
```

```csharp no-compile
byte[] frame = SystemFrames.Encode(Profiles.Standard, new Ping { Seq = 1 }, padding, txSeq, 1, 1);
```

```rust no-compile
let mut buf = [0u8; 64];
let n = system_frames::encode(&PROFILE_STANDARD_CONFIG, &mut buf, &sf_system::Ping { seq: 1, ..Default::default() },
                              &[], tx_seq, 1, 1);
```

Number system messages from the same sequence counter as your application frames: readers
count sequence gaps across both kinds of frame.

## Compiling the support out

C and C++ readers drop the system-message support when `SF_DISABLE_SYSTEM_FRAMES` is
defined; id 0 is then an ordinary unknown message id and `cnt_system_frames` stays zero.
