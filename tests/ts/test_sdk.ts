/**
 * Subscribe / dispatch tests for the TypeScript StructFrameSdk (section 6.3)
 *
 * Uses a MockTransport and a real frame-parser backed by ProfileStandard
 * encoding/decoding to verify that subscribed handlers are invoked with the
 * correct payload when framed data arrives over the transport.
 */

import { BasicTypesMessage, getMessageInfo } from '../generated/ts/serialization-test.structframe';
import {
  BufferWriter,
  ProfileNetworkConfig,
  ProfileStandardConfig,
  parseFrameWithCrc,
} from '../generated/ts/frame-profiles';
import { StructFrameSdk } from '../generated/ts/struct-frame-sdk/struct-frame-sdk';
import { ITransport } from '../generated/ts/struct-frame-sdk/transport';

// =============================================================================
// Mock transport
// =============================================================================

class MockTransport implements ITransport {
  private dataCallback?: (data: Uint8Array) => void;
  private errorCallback?: (error: Error) => void;
  private closeCallback?: () => void;

  public readonly sentData: Uint8Array[] = [];
  private _connected = false;

  async connect(): Promise<void> { this._connected = true; }
  async disconnect(): Promise<void> { this._connected = false; }
  async send(data: Uint8Array): Promise<number> { this.sentData.push(data); return data.length; }

  isConnected(): boolean { return this._connected; }

  onData(callback: (data: Uint8Array) => void): void { this.dataCallback = callback; }
  onError(callback: (error: Error) => void): void { this.errorCallback = callback; }
  onClose(callback: () => void): void { this.closeCallback = callback; }

  /** Simulate incoming data from the peer. */
  injectData(data: Uint8Array): void { this.dataCallback?.(data); }
}

// =============================================================================
// Helpers
// =============================================================================

function encodeBasicTypes(regularInt: number, flag: boolean): Uint8Array {
  const msg = new BasicTypesMessage({ regularInt, flag });
  const writer = new BufferWriter(ProfileStandardConfig, 512);
  writer.write(msg);
  return writer.data();
}

function makeSdk(transport: MockTransport): StructFrameSdk {
  return new StructFrameSdk({
    transport,
    profile: ProfileStandardConfig,
    getMessageInfo,
  });
}

// =============================================================================
// Test infrastructure
// =============================================================================

let passed = 0;
let failed = 0;

function assert(name: string, condition: boolean): void {
  const ok = condition;
  console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${name}`);
  if (ok) passed++; else failed++;
}

// =============================================================================
// Tests
// =============================================================================

function testSubscribeAndDispatch(): void {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  let receivedPayload: Uint8Array | null = null;
  let receivedMsgId: number | null = null;
  let decoded: any = null;

  sdk.subscribe<Uint8Array>(BasicTypesMessage._msgid, (payload, msgId) => {
    receivedPayload = payload;
    receivedMsgId = msgId;
    decoded = BasicTypesMessage.deserialize(Buffer.from(payload));
  });

  transport.injectData(encodeBasicTypes(777, true));

  assert('subscribe: handler invoked on DataReceived', receivedPayload !== null);
  assert('subscribe: msgId matches BasicTypesMessage._msgid',
    receivedMsgId === BasicTypesMessage._msgid);
  assert('subscribe: regularInt field preserved', decoded?.regularInt === 777);
  assert('subscribe: flag field preserved', decoded?.flag === true);
}

function testMultipleHandlers(): void {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  let countA = 0, countB = 0;
  let lastA: any = null;
  let lastB: any = null;
  sdk.subscribe(BasicTypesMessage._msgid, (payload: Uint8Array) => {
    countA++;
    lastA = BasicTypesMessage.deserialize(Buffer.from(payload));
  });
  sdk.subscribe(BasicTypesMessage._msgid, (payload: Uint8Array) => {
    countB++;
    lastB = BasicTypesMessage.deserialize(Buffer.from(payload));
  });

  transport.injectData(encodeBasicTypes(1, false));

  assert('multiple handlers: first handler fires', countA === 1);
  assert('multiple handlers: second handler fires', countB === 1);
  assert('multiple handlers: first handler payload correct', lastA?.regularInt === 1);
  assert('multiple handlers: second handler payload correct', lastB?.regularInt === 1);
}

function testUnsubscribe(): void {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  let count = 0;
  let lastRegularInt = -1;
  const unsubscribe = sdk.subscribe(BasicTypesMessage._msgid, (payload: Uint8Array) => {
    count++;
    lastRegularInt = BasicTypesMessage.deserialize(Buffer.from(payload)).regularInt;
  });

  transport.injectData(encodeBasicTypes(1, false));
  assert('unsubscribe: handler fires before unsubscribe', count === 1);
  assert('unsubscribe: payload captured before unsubscribe', lastRegularInt === 1);

  unsubscribe();

  transport.injectData(encodeBasicTypes(2, true));
  assert('unsubscribe: handler silent after unsubscribe', count === 1);
  assert('unsubscribe: payload remains unchanged after unsubscribe', lastRegularInt === 1);
}

function testNoHandlerForUnregisteredId(): void {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  // Subscribe but then unsubscribe so no handler is active
  const unsub = sdk.subscribe(BasicTypesMessage._msgid, () => {});
  unsub();

  let errorThrown = false;
  try {
    transport.injectData(encodeBasicTypes(1, false));
  } catch {
    errorThrown = true;
  }

  assert('no handler: injecting data with no subscriber does not throw', !errorThrown);
}

function testWithCodecDeserializesMessage(): void {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  // Register a codec so the handler receives a deserialized object
  sdk.registerCodec({
    getMsgId: () => BasicTypesMessage._msgid,
    deserialize: (data: Uint8Array) => BasicTypesMessage.deserialize(Buffer.from(data)),
  });

  let decoded: BasicTypesMessage | null = null;
  sdk.subscribe<BasicTypesMessage>(BasicTypesMessage._msgid, (msg) => {
    decoded = msg;
  });

  transport.injectData(encodeBasicTypes(999, true));

  assert('codec: handler receives deserialized message', decoded !== null);
  assert('codec: regularInt field correct', (decoded as any)?.regularInt === 999);
  assert('codec: flag field correct', (decoded as any)?.flag === true);
}

async function testSendRawFramesThroughTransport(): Promise<void> {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  const payloadMsg = new BasicTypesMessage({ regularInt: 42, flag: true });
  const payload = payloadMsg.serialize();

  const sendResult = await sdk.sendRaw(BasicTypesMessage._msgid, payload);

  assert('sendRaw: transport.send was invoked', transport.sentData.length === 1);
  assert('sendRaw: result.success is true', sendResult.success === true);
  assert('sendRaw: attemptedBytes equals bytesWritten', sendResult.attemptedBytes === sendResult.bytesWritten);
  const sentFrame = transport.sentData[0];
  const parsed = parseFrameWithCrc(ProfileStandardConfig, sentFrame, getMessageInfo);
  assert('sendRaw: emitted frame parses as valid', parsed.valid === true);
  assert('sendRaw: emitted frame msgId preserved', parsed.msgId === BasicTypesMessage._msgid);
  assert('sendRaw: emitted frame payload preserved',
    Buffer.from(parsed.msgData).equals(Buffer.from(payload)));
}

/**
 * Lifecycle parity with the C# `TestThrowingHandlerDoesNotStopSiblings` test:
 * a handler that throws must not prevent sibling handlers from running, nor
 * escape into the transport callback.
 */
function testThrowingHandlerDoesNotStopSiblings(): void {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  let siblingFired = false;
  sdk.subscribe(BasicTypesMessage._msgid, () => { throw new Error('boom'); });
  sdk.subscribe(BasicTypesMessage._msgid, () => { siblingFired = true; });

  let errorThrown = false;
  try {
    transport.injectData(encodeBasicTypes(1, false));
  } catch {
    errorThrown = true;
  }

  assert('handler isolation: throwing handler does not propagate', !errorThrown);
  assert('handler isolation: sibling handler still fires', siblingFired);
}

async function testSendOptionsWithoutNode(): Promise<void> {
  const transport = new MockTransport();
  const sdk = new StructFrameSdk({ transport, profile: ProfileNetworkConfig, getMessageInfo });
  await sdk.send(new BasicTypesMessage({ regularInt: 5 }), { seq: 42, sysId: 7, compId: 9 });
  const parsed = parseFrameWithCrc(ProfileNetworkConfig, transport.sentData[0], getMessageInfo);
  assert('send options: frame valid', parsed.valid === true);
  assert('send options: seq / sysId / compId written',
    parsed.sequence === 42 && parsed.systemId === 7 && parsed.componentId === 9);
  await sdk.send(new BasicTypesMessage({ regularInt: 5 }));
  const plain = parseFrameWithCrc(ProfileNetworkConfig, transport.sentData[1], getMessageInfo);
  assert('send options: defaults unchanged without options',
    plain.sequence === 0 && plain.systemId === 0 && plain.componentId === 0);
  assert('diagnostics: exposed without a node', sdk.diagnostics.cntCrcFailures === 0);
}

// -- SDK with a SystemNode (heartbeat) -----------------------------------------

/** One end of an in-memory link: send() delivers synchronously to the connected peer. */
class LoopbackTransport extends MockTransport {
  peer?: LoopbackTransport;
  async send(data: Uint8Array): Promise<number> {
    await super.send(data);
    if (this.peer?.isConnected()) this.peer.injectData(data.slice());
    return data.length;
  }
}

function makeNodeSdk(transport: LoopbackTransport, sysId: number, clock: () => number,
                     events: string[]): StructFrameSdk {
  return new StructFrameSdk({
    transport, profile: ProfileNetworkConfig, getMessageInfo,
    node: {
      sysId, compId: 1, wireHash: 0x1234, clock, pollIntervalMs: 1,
      heartbeat: { enabled: true, intervalMs: 100 },
      events: {
        onPeerUp: (p) => events.push(`peer_up ${p.sysId} ${p.compId}`),
        onPeerDown: (p) => events.push(`peer_down ${p.sysId} ${p.compId}`),
      },
    },
  });
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

async function testNodeHeartbeatPair(): Promise<void> {
  let now = 0;
  const clock = () => now;
  const ta = new LoopbackTransport();
  const tb = new LoopbackTransport();
  ta.peer = tb;
  tb.peer = ta;
  const eventsA: string[] = [];
  const eventsB: string[] = [];
  const a = makeNodeSdk(ta, 1, clock, eventsA);
  const b = makeNodeSdk(tb, 2, clock, eventsB);

  let received: BasicTypesMessage | null = null;
  b.subscribe<Uint8Array>(BasicTypesMessage._msgid, (payload) => {
    received = BasicTypesMessage.deserialize(Buffer.from(payload));
  });

  await b.connect();   // first poll: b's heartbeat is sent, a is not connected yet
  await a.connect();   // a's first heartbeat reaches b
  assert('node: connect sends the first heartbeat', ta.sentData.length === 1);
  assert('node: b sees peer_up for a', eventsB.includes('peer_up 1 1'));
  now = 100;
  await sleep(30);     // the poll timer sends the next heartbeats
  assert('node: timer sends the next heartbeat', ta.sentData.length === 2 && tb.sentData.length >= 2);
  assert('node: a sees peer_up for b', eventsA.includes('peer_up 2 1'));
  assert('node: peer table filled', a.node!.peers.length === 1 && a.node!.peers[0].sysId === 2);

  const result = await a.send(new BasicTypesMessage({ regularInt: 321, flag: true }));
  assert('node: send succeeds', result.success === true && result.bytesWritten === result.attemptedBytes);
  assert('node: app message still dispatched', (received as BasicTypesMessage | null)?.regularInt === 321);
  const appFrame = parseFrameWithCrc(ProfileNetworkConfig, ta.sentData[2], getMessageInfo);
  assert('node: send shares the node sequence (heartbeats 0, 1 then app 2)',
    appFrame.valid === true && appFrame.sequence === 2 && appFrame.systemId === 1);
  await a.send(new BasicTypesMessage({ regularInt: 1 }), { seq: 200 });
  const explicit = parseFrameWithCrc(ProfileNetworkConfig, ta.sentData[3], getMessageInfo);
  assert('node: an explicit seq is used as given', explicit.sequence === 200);

  const diag = b.diagnostics as any;
  assert('node: diagnostics count system, valid and rx frames',
    diag.cntSystemFrames >= 2 && diag.rxFrames >= 3 && diag.cntValidFrames === diag.rxFrames && diag.cntCrcFailures === 0);

  await a.disconnect();
  const sentAtDisconnect = ta.sentData.length;
  now = 1000;
  await sleep(20);
  assert('node: disconnect stops the poll timer', ta.sentData.length === sentAtDisconnect);
  assert('node: b reports a down after k x interval', eventsB.includes('peer_down 1 1'));
  await b.disconnect();
}

async function testNodeWriteRefusedWhenDisconnected(): Promise<void> {
  const t = new LoopbackTransport();
  const sdk = makeNodeSdk(t, 1, () => 0, []);
  const result = await sdk.send(new BasicTypesMessage({ regularInt: 1 }));
  assert('node: send while disconnected is refused', result.success === false && t.sentData.length === 0);
  await t.connect();
  await sdk.send(new BasicTypesMessage({ regularInt: 1 }));
  const frame = parseFrameWithCrc(ProfileNetworkConfig, t.sentData[0], getMessageInfo);
  assert('node: a refused send uses no sequence number', frame.sequence === 0);
}

async function testNodeLatency(): Promise<void> {
  const ta = new LoopbackTransport();
  const tb = new LoopbackTransport();
  ta.peer = tb;
  tb.peer = ta;
  const a = makeNodeSdk(ta, 1, () => 0, []);
  const b = makeNodeSdk(tb, 2, () => 0, []);
  await a.connect();
  await b.connect();
  // 100 us per frame a has sent: a Ping's round trip spans exactly its own frame.
  const clockUs = () => 100 * ta.sentData.length;
  const r = await a.latency(5, 1, 8, { target: [2, 1], clockUs });
  assert('latency: every Ping answered', r.sent === 5 && r.received === 5 && r.lost === 0 && r.late === 0);
  assert('latency: round trips from the given microsecond clock',
    r.minUs === 100 && r.maxUs === 100 && r.p50Us === 100 && r.meanUs === 100 && r.jitterUs === 0);
  const other = await a.latency(2, 1, 0, { target: [9, 1], timeoutMs: 20 });
  assert('latency: Pings for an absent node are lost after the timeout',
    other.sent === 2 && other.received === 0 && other.lost === 2);
  let rejected = false;
  try {
    await makeSdk(new MockTransport()).latency(1);
  } catch {
    rejected = true;
  }
  assert('latency: an SDK without a node rejects', rejected);
  await a.disconnect();
  await b.disconnect();
}

// =============================================================================
// Main
// =============================================================================

async function main(): Promise<void> {
  console.log();
  console.log('========================================');
  console.log('SDK SUBSCRIBE/DISPATCH TESTS - TypeScript');
  console.log('========================================');
  console.log();

  testSubscribeAndDispatch();
  testMultipleHandlers();
  testUnsubscribe();
  testNoHandlerForUnregisteredId();
  testWithCodecDeserializesMessage();
  await testSendRawFramesThroughTransport();
  testThrowingHandlerDoesNotStopSiblings();
  await testSendOptionsWithoutNode();
  await testNodeHeartbeatPair();
  await testNodeWriteRefusedWhenDisconnected();
  await testNodeLatency();

  console.log();
  console.log('========================================');
  console.log(`Summary: ${passed}/${passed + failed} tests passed`);
  console.log('========================================');
  console.log();

  process.exit(failed > 0 ? 1 : 0);
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
