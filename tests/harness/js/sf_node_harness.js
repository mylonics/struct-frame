// JavaScript node harness: node sf_node_harness.js <sys> <comp> <interval_ms> [k] [mode ...]
//
// Runs a SystemNode on the Network profile with heartbeats enabled over binary stdin/stdout,
// using the real monotonic clock, and prints its events on stderr (one line each, the node
// driver's `event ...` format, tests/node/README.md). Used by tests/harness/relay.py.
// Runs the compiled runtime (boilerplate/js is built from the TypeScript source).
//
// Modes (after k), as in the Python harness:
//   none: answer Pings (always on) and serve link tests (LinkTestResponder).
//   latency <count> <target_sys> <target_comp> [padding]: once the target is up, send count
//     Pings 10 ms apart, wait 500 ms, expire, print the `latency ...` line and exit.
//   linktest <mode> <frames> <payload> <target_sys> <target_comp>: once the target is up, run
//     one link-test session (UPLINK 0, DOWNLINK 1, ECHO 2; rate unlimited), stop 300 ms after
//     the sending side is done, print the `event linktest_done ...` line and exit.
const path = require('path');
const { performance } = require('perf_hooks');
const sf = require(path.join(__dirname, '..', '..', '..', 'src', 'struct_frame', 'boilerplate', 'js', 'index.js'));

function main() {
  const [sysId, compId, interval] = process.argv.slice(2, 5).map(Number);
  const k = process.argv.length > 5 ? Number(process.argv[5]) : 3;
  const mode = process.argv.slice(6);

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
  const nowUs = () => Math.floor((performance.now() - start) * 1000);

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

  if (mode.length === 0) new sf.LinkTestResponder(node);
  event('ready');
  timer = setInterval(() => node.poll(nowMs()), 2);

  // Print the last line, then exit once stderr has taken it (pipes are asynchronous on macOS).
  const exit = (text, code) => {
    finish();
    process.stderr.write(text + '\n', () => process.exit(code));
  };
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  // Wait until cond() holds or `timeout` ms passed; stdin data and the poll timer run meanwhile.
  const wait = async (cond, timeout) => {
    const end = performance.now() + timeout;
    while (timer !== null && performance.now() < end) {
      if (cond()) return true;
      await sleep(2);
    }
    return false;
  };
  const targetUp = (tsys, tcomp) => node.peers.some((p) => p.sysId === tsys && p.compId === tcomp && p.up);

  if (mode[0] === 'latency') {
    const [count, tsys, tcomp] = mode.slice(1, 4).map(Number);
    const padding = mode.length > 4 ? Number(mode[4]) : 0;
    const probe = new sf.LatencyProbe(node, nowUs, { target: [tsys, tcomp], padding, timeoutUs: 400000 });
    (async () => {
      if (!(await wait(() => targetUp(tsys, tcomp), 10000))) return exit('error target not up', 2);
      for (let i = 0; i < count; i++) {
        probe.send();
        await wait(() => false, 10);
      }
      await wait(() => probe.outstanding === 0, 500);
      probe.expire();
      return exit(sf.formatLatencyReport(probe.report()), 0);
    })();
  } else if (mode[0] === 'linktest') {
    const [lmode, frames, payload, tsys, tcomp] = mode.slice(1, 6).map(Number);
    const runner = new sf.LinkTestRunner(node, nowUs, [tsys, tcomp]);
    (async () => {
      if (!(await wait(() => targetUp(tsys, tcomp), 10000))) return exit('error target not up', 2);
      runner.start(lmode, { testId: 1, seed: 0xC0FFEE, payloadSize: payload, frameCount: frames });
      if (!(await wait(() => runner.state !== 'starting', 2000))) return exit('error no ack', 2);
      await wait(() => runner.state !== 'running' || runner.sendingDone, 30000);
      if (lmode !== sf.sfSystem.LinkTestMode.Uplink) {
        // DOWNLINK/ECHO: give the last frames time to arrive.
        const counter = runner.counter;
        await wait(() => counter !== null && counter.received >= frames, 5000);
      }
      await wait(() => false, 300);
      runner.stop();
      await wait(() => runner.state === 'done' || runner.state === 'failed', 2000);
      const res = runner.result;
      const r = res ? res.report : null;
      if (r === null) return exit(`event linktest_done ${runner.state} ${runner.status}`, 0);
      return exit(`event linktest_done ${runner.state} ${res.status} ${r.framesReceived} ${r.framesCorrupted} ` +
        `${r.framesLost} ${r.framesDuplicate} ${r.framesReordered} ${r.bytesReceived} ` +
        `${r.firstToLastUs} ${r.crcFailures} ${r.syncRecoveries}`, 0);
    })();
  }
}

main();
