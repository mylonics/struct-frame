---
title: TypeScript/JavaScript SDK
description: Promise-based TypeScript and JavaScript SDK with transport layers for Node.js and browsers.
---

The TypeScript/JavaScript SDK provides promise-based transport layers for Node.js and browser environments.

## Installation

Generate with SDK:

```bash
struct-frame messages.sf --build-ts --ts-path src/generated/ --sdk
```

For JavaScript use `--build-js --js-path ... --sdk`; the API is identical (CommonJS `require`).

## Basic Usage

```typescript no-compile
import { StructFrameSdk, TcpTransport } from './generated/ts/struct-frame-sdk';
import { ProfileStandardConfig } from './generated/ts/frame-profiles';
import { Status, getMessageInfo } from './generated/ts/status.structframe';

const sdk = new StructFrameSdk({
    transport: new TcpTransport({ host: '192.168.1.100', port: 8080 }),
    profile: ProfileStandardConfig,
    getMessageInfo,
    onError: (error) => console.error('SDK error:', error),
});

// Register a codec so handlers receive decoded messages. Without one they receive the
// raw payload bytes (Uint8Array).
sdk.registerCodec({
    getMsgId: () => Status.MSG_ID,
    deserialize: (data) => Status.deserialize(data),
});

// Subscribe to messages by ID; subscribe() returns an unsubscribe function
const unsubscribe = sdk.subscribe<Status>(Status.MSG_ID, (msg) => {
    console.log(`Status: ${msg.value}`);
});

await sdk.connect();

// Send a message, or send a request and await the matching reply
await sdk.send(new Status({ value: 1 }));
// const reply = await sdk.request<Pong>(ping, Pong.MSG_ID, { timeout: 2 });
```

`onError` receives transport errors, exceptions thrown by handlers and deserialization failures; without it they are only logged when `debug: true`.

`send` and `sendRaw` take optional `{ seq, sysId, compId }` for profiles that carry those fields (`sdk.send(msg, { seq: 5 })` or `sdk.send(msg, msgId, { seq: 5 })`). `sdk.diagnostics` returns a snapshot of the receive counters (CRC failures, length errors, sequence gaps, system frames).

## Heartbeat

Pass `node` to let the SDK own a `SystemNode` (see [Heartbeat](/struct-frame/extended-features/heartbeat/)). Received system messages go to the node before any message-id dispatch, and application messages reach `subscribe` handlers as before. While connected, a `setInterval` timer drives the heartbeat. The timer stops on `disconnect()` or when the transport closes. Frames go out through the SDK's transport, and `send` uses the node's transmit sequence unless you pass `seq`.

```typescript no-compile
import { WIRE_HASH } from './generated/ts';  // every package together

const sdk = new StructFrameSdk({
    transport, profile: ProfileNetworkConfig, getMessageInfo,
    node: {
        sysId: 1, compId: 1, wireHash: WIRE_HASH,
        heartbeat: { enabled: true, intervalMs: 1000, statsEvery: 10 },
        events: {
            onPeerUp: (p) => console.log(`peer ${p.sysId}/${p.compId} up`),
            onPeerDown: (p) => console.log(`peer ${p.sysId}/${p.compId} down`),
            onSchemaMismatch: (p, hash) => console.warn(`peer ${p.sysId} has schema ${hash}`),
        },
    },
});
await sdk.connect();

sdk.node!.state = NodeState.Active;   // reported in the heartbeats
console.log(sdk.node!.peers, sdk.diagnostics);
```

Options: `pollIntervalMs` (timer period, default 10 ms) and `clock` (a millisecond clock; defaults to `performance.now()`). A node frame written while the transport is disconnected is refused and uses no sequence number. Without `node` the SDK ignores system messages and behaves as before.

## Latency and link tests

Every node answers Pings (`sdk.node!.respondToPing`, on by default). With a node, `sdk.latency(count, intervalMs, padding, options)` sends `count` Pings `intervalMs` apart, waits for the Pongs and resolves to a `LatencyReport` (`sent`, `received`, `lost`, `late`, `minUs`, `maxUs`, `meanUs`, `p50Us`, `p95Us`, `p99Us`, `jitterUs`). The options are `target` (`[sys, comp]`, default any node), `timeoutMs` (default 1000) and `clockUs`. Without a node it rejects.

```typescript no-compile
const report = await sdk.latency(20, 10, 32, { target: [2, 1] });
console.log(`p50 ${report.p50Us} us, p99 ${report.p99Us} us, lost ${report.lost}`);
```

The sans-IO classes behind it work with any `SystemNode`, including the SDK's: `LatencyProbe`, and for throughput and integrity sessions `LinkTestResponder` (serves sessions, sets the link-test capability bit) and `LinkTestRunner` (starts one: `start(mode, options)`, `stop()`, then `result` / `onDone`). All are exported from the runtime's `index`.

## Transports

### UDP

```typescript no-compile
import { UdpTransport } from './generated/ts/struct-frame-sdk';

const transport = new UdpTransport({ remoteHost: '192.168.1.100', remotePort: 8080 });
await transport.connect();
```

### TCP

```typescript no-compile
import { TcpTransport } from './generated/ts/struct-frame-sdk';

const transport = new TcpTransport({ host: '192.168.1.100', port: 8080 });
await transport.connect();
```

### WebSocket

```typescript no-compile
import { WebSocketTransport } from './generated/ts/struct-frame-sdk';

const transport = new WebSocketTransport({ url: 'ws://localhost:8080' });
await transport.connect();
```

### Serial (Node.js only)

```typescript no-compile
import { SerialTransport } from './generated/ts/struct-frame-sdk';

const transport = new SerialTransport({ path: '/dev/ttyUSB0', baudRate: 115200 });
await transport.connect();
```

## Browser vs Node.js

The generated messages, the framing runtime (`index`), `SystemNode`, the latency and link-test
services, `StructFrameSdk` and `WebSocketTransport` run in browsers and workers as well as in
Node.js, and type-check without `@types/node`. The TCP, UDP and serial transports need Node.js
(`net`, `dgram`, `serialport`).

Messages and frames live in the runtime's `Buffer` (`bytes.ts`): Node's own `Buffer` under
Node.js, and where there is none a `ByteBuffer`, a `Uint8Array` with the Buffer methods the
runtime uses (`readUInt16LE`, `writeFloatLE`, `toString('utf8')`, `copy`, `equals`, ...). Generated
code imports it from there and never touches a global, so the same files work in both places,
and Node.js keeps its native `Buffer`. Anything that takes bytes also takes a plain `Uint8Array`.

In a browser bundle, import the SDK and the WebSocket transport from their own modules: the
`struct-frame-sdk` index also loads the Node-only transports.

```typescript no-compile
import { StructFrameSdk } from './generated/ts/struct-frame-sdk/struct-frame-sdk';
import { WebSocketTransport } from './generated/ts/struct-frame-sdk/websocket-transport';
import { ProfileStandardConfig } from './generated/ts';
import { Status, getMessageInfo } from './generated/ts/status.structframe';

const sdk = new StructFrameSdk({
    transport: new WebSocketTransport({ url: 'wss://robot.local:8080' }),
    profile: ProfileStandardConfig,
    getMessageInfo,
});
sdk.registerCodec({ getMsgId: () => Status.MSG_ID, deserialize: (data) => Status.deserialize(data) });
sdk.subscribe<Status>(Status.MSG_ID, (msg) => console.log(msg.value));
await sdk.connect();
```

`tests/test_tsjs_browser.py` type-checks all of this without Node's types, runs the generated
round-trip programs with the global `Buffer` deleted, and compares `ByteBuffer` with Node's
`Buffer` operation by operation.
