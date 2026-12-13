---
title: Latency and Link Tests
description: Measure round-trip time, throughput and integrity of a live struct-frame link.
---

Every struct-frame node can take part in two kinds of measurement over the link it already
uses, with no extra schema:

- **Latency**: Ping/Pong round trips, with min, max, mean, percentiles and jitter.
- **Link tests**: a session of pseudo-random data frames in one direction or both, counted
  exactly on the receiving side (received, lost, duplicate, reordered, corrupted), giving
  throughput, goodput and a pass/fail integrity verdict.

Both run on top of a [node](/struct-frame/extended-features/heartbeat/) and its
[system messages](/struct-frame/extended-features/system-frames/). The exact rules are in
[Conformance § 9.6–9.7](/struct-frame/reference/conformance/#96-latency-pingpong).

## From the command line

`struct-frame link-test` measures any link a struct-frame device is on:

```bash
struct-frame link-test latency serial://COM3?baud=115200 --count 50 --padding 32
struct-frame link-test throughput tcp://10.0.0.5:9000 --mode downlink --frames 5000 --payload 200
struct-frame link-test integrity udp://10.0.0.5:9000 --json
struct-frame link-test serve tcp-listen://0.0.0.0:9000      # the other end, on a PC
struct-frame link-test monitor serial:///dev/ttyUSB0        # heartbeat peers and events
```

See the [CLI reference](/struct-frame/reference/cli-reference/#link-test) for every option,
the JSON output and the exit codes, which make it a CI gate (`--max-loss`, `--max-p99-us`,
`--min-throughput`).

## Latency

Every node **answers Pings by default** (turn it off with `respond_to_ping = false` or the
language's spelling). The responder reads no clock: it copies the Ping's time and sequence into
a Pong and echoes its padding when the profile can carry it (a Pong says how much padding it
could take in `max_tail`). It answers only Pings addressed to it or to any node.

A **latency probe** on the measuring side sends Pings with its own microsecond clock and turns
the Pongs into round-trip times. It is sans-IO like the node: it reads time only from the
`clock_us` function you give it.

```python
import time
from structframe.latency import LatencyProbe

probe = LatencyProbe(node, clock_us=lambda: time.perf_counter_ns() // 1000, target=(2, 1), padding=32)
for _ in range(20):
    probe.send()
    ...                 # feed the node as usual while you wait
probe.expire()          # Pings unanswered after timeout_us count as lost
report = probe.report()
print(report.p50_us, report.p99_us, report.jitter_us, report.lost)
```

| Field | Meaning |
|---|---|
| `sent`, `received`, `lost`, `late` | Pings sent; answered; unanswered after the timeout; Pongs for a Ping already counted, expired or never sent |
| `min_us`, `max_us`, `mean_us` | round-trip extremes and mean |
| `p50_us`, `p95_us`, `p99_us` | nearest-rank percentiles |
| `jitter_us` | mean difference between consecutive round trips, in sequence order |

An SDK that owns a node does the waiting for you: `sdk.latency(count, interval_ms, padding)`
in Python (sync and async), `sdk.latency(...)` in TypeScript/JavaScript and
`sdk.LatencyAsync(...)` in C#.

## Link tests

A session is started by the **initiator** and served by a **responder**. Enable the responder
on a node with `LinkTestResponder(node)`; it then advertises `Capability.LINK_TEST` in its
heartbeats. Three modes:

| Mode | Data flows | Counted by |
|---|---|---|
| `UPLINK` | initiator → responder | the responder, which reports at the end |
| `DOWNLINK` | responder → initiator | the initiator |
| `ECHO` | initiator → responder → initiator | the initiator |

Each data frame carries `payload_size` bytes of a pattern both sides compute from the session's
seed and the frame's sequence number, so a frame that passed the CRC but carries the wrong
bytes is reported as **corrupted**. Frames are sent as fast as the link takes them or at
`rate_hz`; one the link refuses is retried, never skipped. The receiver tracks the last 256
sequence numbers, so it can tell a late (reordered) frame from a duplicate; a frame older than
that counts as a duplicate.

```python
from structframe import link_test

runner = link_test.LinkTestRunner(node, clock_us, target=(2, 1))
runner.start(link_test.Mode.ECHO, frame_count=1000, payload_size=64)
...                     # poll and feed the node until runner.sending_done
runner.stop()           # UPLINK: the result arrives with the responder's report
result = runner.result
print(result.bytes_per_s, result.report.frames_lost, result.passed)
```

`LinkSession` (Python) wraps the waiting: `session.throughput(Mode.UPLINK, frames=1000)`,
`session.integrity(...)`, `session.serve()`. The responder needs a payload that fits its
profile's tail limit (249 bytes on Standard, 1024 with a 2-byte length) and answers
`TOO_LARGE` otherwise; on a profile without a length field the payload must be 0.

## In each language

| Language | Responder | Initiators |
|---|---|---|
| Python | `node.respond_to_ping`, `link_test.LinkTestResponder` | `latency.LatencyProbe`, `link_test.LinkTestRunner`, `link_session.LinkSession` |
| TypeScript / JavaScript | `node.respondToPing`, `LinkTestResponder` | `LatencyProbe`, `LinkTestRunner`, `sdk.latency()` |
| C | `node->respond_to_ping`, `sf_link_test.h`: `sf_link_test_responder_init` | — |
| C++ | `respond_to_ping`, `sf_link_test.hpp`: `LinkTestResponder<Node>` | `sf_latency.hpp`: `LatencyProbe<Node>`, `LinkTestRunner<Node>` |
| C# | `node.RespondToPing`, `LinkTestResponder` | `LatencyProbe`, `LinkTestRunner`, `sdk.LatencyAsync()` |
| Rust | `node.respond_to_ping`, `link_test::LinkTestResponder` | `latency::LatencyProbe`, `link_test::LinkTestRunner` |

The C responder sends from the node's transmit buffer: give the node one large enough for the
payloads you test (`sf_node_set_tx_buffer`, `SF_NODE_TX_BUF_FOR_TAIL(n)`). With the default
64-byte buffer it advertises, and accepts, at most 47 bytes of payload on Network and answers
`TOO_LARGE` above that.
