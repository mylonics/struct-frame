---
title: Heartbeat and Nodes
description: A link endpoint that sends heartbeats, tracks its peers and reports when they come and go.
---

A **node** is one end of a struct-frame link. It wraps a frame reader and adds what every
link needs: one transmit sequence counter for all frames, the node's own system and component
ids, and the **heartbeat** service, which tells peers this node is alive and tells this node
when its peers come up, go down, restart, change state or run another schema.

The node is *sans-IO*: you give it received bytes, call its timer function, and give it a
`write` callback. It never reads a clock or touches a port, so the same code runs on a
microcontroller tick counter, in a desktop event loop and in tests with a simulated clock.

## How it works

- **`feed(data, now_ms)`** parses received bytes. Application frames come back to you; system
  messages (heartbeats, link statistics) go to the node's services.
- **`poll(now_ms)`** runs the timers: it marks peers down that went quiet, then sends a
  heartbeat when one is due.
- **`send(message)`** sends an application message. It shares the sequence counter with the
  node's own system messages, so the receiving side counts gaps across both.
- **`write(bytes) -> bool`** is your callback. Return `false` when the link would block: the
  node skips that heartbeat (it never queues one) and uses no sequence number for it.

Times are milliseconds as an unsigned 32-bit count. All arithmetic on them wraps, so a tick
counter that rolls over after 49 days is fine.

## Heartbeats

Sending is **off** until you enable it. Then a heartbeat goes out on the first `poll` and
every `interval_ms` after that (1000 by default). A late poll keeps the schedule rather than
drifting, and a poll that is late by a whole interval or more sends one heartbeat, not a burst.

Each heartbeat carries:

| Field | Value |
|---|---|
| `counter` | 0, 1, 2, … — one per heartbeat sent or skipped |
| `uptime_ms` | time since the node's first `poll` |
| `interval_ms` | the node's heartbeat period, so peers know when to give up on it |
| `state` | the node's `NodeState`: `BOOT`, `ACTIVE`, `DEGRADED`, `ERROR`, `SHUTDOWN` (your application sets it) |
| `node_type` | an application-defined number |
| `wire_hash` | the wire hash of your schema (0 when you don't set it; see below) |
| `flags` | `Capability` bits of the services the node runs |

### Which wire hash

Give the node the combined `WIRE_HASH` that the generator writes at the root of your output.
It covers every package generated together, so peers notice a change to any of them:

| Language | Value |
|---|---|
| C | `STRUCTFRAME_ALL_WIRE_HASH` (`structframe_all.h`) |
| C++ | `structframe::WIRE_HASH` (`structframe_all.hpp`) |
| Python | `structframe.WIRE_HASH` |
| TypeScript / JavaScript | `WIRE_HASH` from the runtime `index` |
| C# | `StructFrame.AllPackages.WIRE_HASH` |
| Rust | `WIRE_HASH` at the crate root |

For a one-package schema this is the package's own `WIRE_HASH`, so nodes that pass
`robot.WIRE_HASH` still match. When the two ends are generated from different sets of
packages, combine the packages they share with the runtime's helper (`combine_wire_hashes`,
`combineWireHashes`, `sf_combine_wire_hashes` or `WireHash.Combine`); the rule is in
[Conformance § 9.4](/struct-frame/reference/conformance/#94-wire-hash).

With `stats_every = N`, a `LinkStats` message follows every Nth heartbeat with the node's
received and sent bytes and frames and its reader's error counters.

## Peers

A node tracks every node it hears heartbeats from, whether or not it sends its own. A peer is
identified by the system and component ids of its frames, so a shared bus needs a profile
that carries them (`Network`); on other profiles the peer is `(0, 0)`, the other end of the
link. The table holds 16 peers by default; further peers are ignored and counted.

| Event | When |
|---|---|
| `peer_up` | a new peer, or a peer that was down, sends a heartbeat |
| `peer_down` | nothing heard for more than `timeout_factor` × the peer's interval (3 by default) |
| `restart` | the peer's counter or uptime went backwards |
| `state_change` | the peer's `state` changed |
| `schema_mismatch` | the peer's `wire_hash` differs from yours (both non-zero); reported once per change |
| `link_stats` | the peer sent `LinkStats` |

Each peer also records its last values and a `lost` count: heartbeats whose counter was
skipped (not counting restarts).

## Python

```python
from structframe import WIRE_HASH, frame_profiles, sf_system
from structframe.system_node import HeartbeatConfig, SystemNode

def write(frame: bytes) -> bool:
    return port.write(frame) == len(frame)

node = SystemNode(frame_profiles.PROFILE_NETWORK_CONFIG, get_message_info, write,
                  sys_id=1, comp_id=1, wire_hash=WIRE_HASH,
                  heartbeat=HeartbeatConfig(enabled=True, interval_ms=500))
node.events.on_peer_up = lambda peer: print("up", peer.sys_id, peer.comp_id)
node.events.on_peer_down = lambda peer: print("down", peer.sys_id, peer.comp_id)
node.state = sf_system.NodeState.ACTIVE

while True:
    now = monotonic_ms()
    for frame in node.feed(port.read_available(), now):
        handle(frame)
    node.poll(now)
```

## Other languages

Every runtime has the same node; only the spelling changes. The SDK pages show how an SDK
owns one.

| Language | Node | Notes |
|---|---|---|
| Python | `system_node.SystemNode` | events are attributes of `node.events`; `StructFrameSdk(..., node=SdkNodeConfig(...))` |
| TypeScript / JavaScript | `SystemNode` (exported from the runtime index) | options object; events object; byte counters are `bigint` |
| C | `sf_node.h`: `sf_node_t`, `sf_node_init`, `sf_node_feed`, `sf_node_poll`, `sf_node_send` | header-only, no heap: you pass the reader buffer and peer storage; callbacks with a `ctx` |
| C++ | `sf_node.hpp`: `SystemNode<Config, MaxPeers, BufferSize>` | no heap, no virtuals; `NodeCallbacks` function pointers; `feed(data, len, now, on_app)` |
| C# | `StructFrame.Node.SystemNode` | `Events.OnPeerUp` and friends; `Feed` returns the application frames |
| Rust | `system_node::SystemNode<I: NodeIo>` | events are `NodeIo` trait methods; a `FnMut(&[u8]) -> bool` closure works as the writer |

The C and C++ nodes need system messages, so they do not build with
`SF_DISABLE_SYSTEM_FRAMES`.

The exact rules (cadence, peer updates, event order, timeouts) are in
[Conformance § 9.5](/struct-frame/reference/conformance/#95-heartbeat-and-the-node); every
runtime implements them identically and is checked against the same scripts.
