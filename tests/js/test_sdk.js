/**
 * Subscribe / dispatch tests for the JavaScript StructFrameSdk (section 6.3)
 *
 * Uses a MockTransport and a real frame-parser backed by ProfileStandard
 * encoding/decoding to verify that subscribed handlers are invoked with the
 * correct payload when framed data arrives over the transport.
 */

'use strict';

const { BasicTypesMessage, getMessageInfo } = require('../generated/js/serialization-test.structframe');
const { ProfileStandardConfig, ProfileNetworkConfig, BufferWriter, parseFrameWithCrc } = require('../generated/js/frame-profiles');
const { StructFrameSdk } = require('../generated/js/struct-frame-sdk/struct-frame-sdk');

// =============================================================================
// Mock transport
// =============================================================================

class MockTransport {
  constructor() {
    this._dataCallback = null;
    this._errorCallback = null;
    this._closeCallback = null;
    this.sentData = [];
    this._connected = false;
  }

  async connect() { this._connected = true; }
  async disconnect() { this._connected = false; }
  async send(data) { this.sentData.push(data); return data.length; }
  isConnected() { return this._connected; }
  onData(cb) { this._dataCallback = cb; }
  onError(cb) { this._errorCallback = cb; }
  onClose(cb) { this._closeCallback = cb; }

  /** Simulate incoming data from the peer. */
  injectData(data) { if (this._dataCallback) this._dataCallback(data); }
}

// =============================================================================
// Helpers
// =============================================================================

function encodeBasicTypes(regularInt, flag) {
  const msg = new BasicTypesMessage({ regularInt, flag });
  const writer = new BufferWriter(ProfileStandardConfig, 512);
  writer.write(msg);
  return writer.data();
}

function makeSdk(transport) {
  return new StructFrameSdk({ transport, profile: ProfileStandardConfig, getMessageInfo });
}

// =============================================================================
// Test infrastructure
// =============================================================================

let passed = 0;
let failed = 0;

function assert(name, condition) {
  console.log(`  ${condition ? 'PASS' : 'FAIL'}  ${name}`);
  if (condition) passed++; else failed++;
}

// =============================================================================
// Tests
// =============================================================================

function testSubscribeAndDispatch() {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  let receivedPayload = null;
  let receivedMsgId = null;
  let decoded = null;

  sdk.subscribe(BasicTypesMessage._msgid, (payload, msgId) => {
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

function testMultipleHandlers() {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  let countA = 0, countB = 0;
  let lastA = null;
  let lastB = null;
  sdk.subscribe(BasicTypesMessage._msgid, (payload) => {
    countA++;
    lastA = BasicTypesMessage.deserialize(Buffer.from(payload));
  });
  sdk.subscribe(BasicTypesMessage._msgid, (payload) => {
    countB++;
    lastB = BasicTypesMessage.deserialize(Buffer.from(payload));
  });

  transport.injectData(encodeBasicTypes(1, false));

  assert('multiple handlers: first handler fires', countA === 1);
  assert('multiple handlers: second handler fires', countB === 1);
  assert('multiple handlers: first handler payload correct', lastA?.regularInt === 1);
  assert('multiple handlers: second handler payload correct', lastB?.regularInt === 1);
}

function testUnsubscribe() {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  let count = 0;
  let lastRegularInt = -1;
  const unsub = sdk.subscribe(BasicTypesMessage._msgid, (payload) => {
    count++;
    lastRegularInt = BasicTypesMessage.deserialize(Buffer.from(payload)).regularInt;
  });

  transport.injectData(encodeBasicTypes(1, false));
  assert('unsubscribe: handler fires before unsubscribe', count === 1);
  assert('unsubscribe: payload captured before unsubscribe', lastRegularInt === 1);

  unsub();

  transport.injectData(encodeBasicTypes(2, true));
  assert('unsubscribe: handler silent after unsubscribe', count === 1);
  assert('unsubscribe: payload remains unchanged after unsubscribe', lastRegularInt === 1);
}

function testNoHandlerForUnregisteredId() {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  // Subscribe then immediately unsubscribe
  const unsub = sdk.subscribe(BasicTypesMessage._msgid, () => {});
  unsub();

  let errorThrown = false;
  try {
    transport.injectData(encodeBasicTypes(1, false));
  } catch (_) {
    errorThrown = true;
  }

  assert('no handler: injecting data with no subscriber does not throw', !errorThrown);
}

function testWithCodecDeserializesMessage() {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  sdk.registerCodec({
    getMsgId: () => BasicTypesMessage._msgid,
    deserialize: (data) => BasicTypesMessage.deserialize(Buffer.from(data)),
  });

  let decoded = null;
  sdk.subscribe(BasicTypesMessage._msgid, (msg) => { decoded = msg; });

  transport.injectData(encodeBasicTypes(999, true));

  assert('codec: handler receives deserialized message', decoded !== null);
  assert('codec: regularInt field correct', decoded?.regularInt === 999);
  assert('codec: flag field correct', decoded?.flag === true);
}

function testSendRaw() {
  const transport = new MockTransport();
  const sdk = makeSdk(transport);

  const msg = new BasicTypesMessage({ regularInt: 42 });
  const payload = msg.serialize();

  // sendRaw is async; drive it to completion before asserting
  return sdk.sendRaw(BasicTypesMessage._msgid, payload).then((result) => {
    assert('sendRaw: transport.send was invoked', transport.sentData.length === 1);
    assert('sendRaw: result.success is true', result.success === true);
    assert('sendRaw: attemptedBytes equals bytesWritten', result.attemptedBytes === result.bytesWritten);
    const sentFrame = transport.sentData[0];
    const parsed = parseFrameWithCrc(ProfileStandardConfig, sentFrame, getMessageInfo);
    assert('sendRaw: emitted frame parses as valid', parsed.valid === true);
    assert('sendRaw: emitted frame msgId preserved', parsed.msgId === BasicTypesMessage._msgid);
    assert('sendRaw: emitted frame payload preserved',
      Buffer.from(parsed.msgData).equals(Buffer.from(payload)));
  });
}

/**
 * Lifecycle parity with the C# `TestThrowingHandlerDoesNotStopSiblings` test:
 * a handler that throws must not prevent sibling handlers from running, nor
 * escape into the transport callback.
 */
function testThrowingHandlerDoesNotStopSiblings() {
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

async function testSendOptionsWithoutNode() {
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
  async send(data) {
    await super.send(data);
    if (this.peer && this.peer.isConnected()) this.peer.injectData(data.slice());
    return data.length;
  }
}

function makeNodeSdk(transport, sysId, clock, events) {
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

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function testNodeHeartbeatPair() {
  let now = 0;
  const clock = () => now;
  const ta = new LoopbackTransport();
  const tb = new LoopbackTransport();
  ta.peer = tb;
  tb.peer = ta;
  const eventsA = [];
  const eventsB = [];
  const a = makeNodeSdk(ta, 1, clock, eventsA);
  const b = makeNodeSdk(tb, 2, clock, eventsB);

  let received = null;
  b.subscribe(BasicTypesMessage._msgid, (payload) => {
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
  assert('node: peer table filled', a.node.peers.length === 1 && a.node.peers[0].sysId === 2);

  const result = await a.send(new BasicTypesMessage({ regularInt: 321, flag: true }));
  assert('node: send succeeds', result.success === true && result.bytesWritten === result.attemptedBytes);
  assert('node: app message still dispatched', received !== null && received.regularInt === 321);
  const appFrame = parseFrameWithCrc(ProfileNetworkConfig, ta.sentData[2], getMessageInfo);
  assert('node: send shares the node sequence (heartbeats 0, 1 then app 2)',
    appFrame.valid === true && appFrame.sequence === 2 && appFrame.systemId === 1);
  await a.send(new BasicTypesMessage({ regularInt: 1 }), { seq: 200 });
  const explicit = parseFrameWithCrc(ProfileNetworkConfig, ta.sentData[3], getMessageInfo);
  assert('node: an explicit seq is used as given', explicit.sequence === 200);

  const diag = b.diagnostics;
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

async function testNodeWriteRefusedWhenDisconnected() {
  const t = new LoopbackTransport();
  const sdk = makeNodeSdk(t, 1, () => 0, []);
  const result = await sdk.send(new BasicTypesMessage({ regularInt: 1 }));
  assert('node: send while disconnected is refused', result.success === false && t.sentData.length === 0);
  await t.connect();
  await sdk.send(new BasicTypesMessage({ regularInt: 1 }));
  const frame = parseFrameWithCrc(ProfileNetworkConfig, t.sentData[0], getMessageInfo);
  assert('node: a refused send uses no sequence number', frame.sequence === 0);
}

async function testNodeLatency() {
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

console.log();
console.log('========================================');
console.log('SDK SUBSCRIBE/DISPATCH TESTS - JavaScript');
console.log('========================================');
console.log();

testSubscribeAndDispatch();
testMultipleHandlers();
testUnsubscribe();
testNoHandlerForUnregisteredId();
testWithCodecDeserializesMessage();
testThrowingHandlerDoesNotStopSiblings();

// The async tests run last, in order, then the process exits
testSendRaw()
  .then(testSendOptionsWithoutNode)
  .then(testNodeHeartbeatPair)
  .then(testNodeWriteRefusedWhenDisconnected)
  .then(testNodeLatency)
  .then(() => {
    console.log();
    console.log('========================================');
    console.log(`Summary: ${passed}/${passed + failed} tests passed`);
    console.log('========================================');
    console.log();
    process.exit(failed > 0 ? 1 : 0);
  })
  .catch((error) => {
    console.error(error);
    process.exit(1);
  });
