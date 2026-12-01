// JavaScript node harness: node sf_node_harness.js <sys> <comp> <interval_ms> [k]
//
// Runs a SystemNode on the Network profile with heartbeats enabled over binary stdin/stdout,
// using the real monotonic clock, and prints its events on stderr (one line each, the node
// driver's `event ...` format, tests/node/README.md). Used by tests/harness/relay.py.
// Runs the compiled runtime (boilerplate/js is built from the TypeScript source).
const path = require('path');
const { performance } = require('perf_hooks');
const sf = require(path.join(__dirname, '..', '..', '..', 'src', 'struct_frame', 'boilerplate', 'js', 'index.js'));

function main() {
  const [sysId, compId, interval] = process.argv.slice(2, 5).map(Number);
  const k = process.argv.length > 5 ? Number(process.argv[5]) : 3;

  // stdout is a pipe: raw Buffers only. While a write is still queued (backpressure) or the
  // pipe is gone, further frames are refused ("would block") rather than buffered.
  let blocked = false;
  let broken = false;
  process.stdout.on('drain', () => { blocked = false; });
  process.stdout.on('error', () => { broken = true; });
  const write = (frame) => {
    if (blocked || broken) return false;
    try {
      if (!process.stdout.write(Buffer.from(frame.buffer, frame.byteOffset, frame.byteLength))) blocked = true;
      return true;
    } catch (e) {
      broken = true;
      return false;
    }
  };
  const event = (text) => process.stderr.write(text + '\n');
  process.stderr.on('error', () => {});

  const node = new sf.SystemNode(sf.ProfileNetworkConfig, undefined, write, {
    sysId, compId,
    heartbeat: new sf.HeartbeatConfig({ enabled: true, intervalMs: interval, timeoutFactor: k }),
  });
  node.state = sf.sfSystem.NodeState.Active;
  const hash = (h) => '0x' + (h >>> 0).toString(16).padStart(8, '0');
  node.events = {
    onPeerUp: (p) => event(`event peer_up ${p.sysId} ${p.compId}`),
    onPeerDown: (p) => event(`event peer_down ${p.sysId} ${p.compId}`),
    onRestart: (p) => event(`event restart ${p.sysId} ${p.compId} ${p.counter} ${p.uptimeMs}`),
    onStateChange: (p, old) => event(`event state_change ${p.sysId} ${p.compId} ${old} ${p.state}`),
    onSchemaMismatch: (p, h) => event(`event schema_mismatch ${p.sysId} ${p.compId} ${hash(h)}`),
  };

  const start = performance.now();
  const nowMs = () => Math.floor(performance.now() - start) >>> 0;

  let timer = null;
  const finish = () => {
    if (timer !== null) clearInterval(timer);
    timer = null;
    process.stdin.pause();
  };
  process.stdin.on('data', (chunk) => node.feed(new Uint8Array(chunk.buffer, chunk.byteOffset, chunk.length), nowMs()));
  process.stdin.on('end', finish);
  process.stdin.on('close', finish);
  process.stdin.on('error', finish);

  event('ready');
  timer = setInterval(() => node.poll(nowMs()), 2);
}

main();
