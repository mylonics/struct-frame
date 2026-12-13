// JavaScript node driver: replays a node script from stdin and prints the transcript.
//
// The script and transcript formats are specified in tests/node/README.md; every language's
// driver must print the same transcript for the same script (tests/test_node_cross_lang.py).
// Runs the compiled runtime (boilerplate/js is built from the TypeScript source), so this
// covers TypeScript too.
const fs = require('fs');
const path = require('path');
const sf = require(path.join(__dirname, '..', '..', '..', 'src', 'struct_frame', 'boilerplate', 'js', 'index.js'));

// Application messages: id -> [size, magic1, magic2], as in tests/fuzz/corpus.py.
const TABLE = { 1: [8, 11, 22], 2: [32, 33, 44], 3: [100, 55, 66], 4: [1, 77, 88], 5: [200, 99, 111] };
const PROFILES = {
  standard: sf.ProfileStandardConfig, sensor: sf.ProfileSensorConfig, ipc: sf.ProfileIPCConfig,
  bulk: sf.ProfileBulkConfig, network: sf.ProfileNetworkConfig,
};

function getInfo(id) {
  const e = TABLE[id];
  return e ? { size: e[0], minSize: e[0], magic1: e[1], magic2: e[2], baseSize: e[0] } : undefined;
}

// A minimal message object for encodeMessage: id, magic bytes and the raw payload.
function appMessage(msgId, payload) {
  const [, m1, m2] = TABLE[msgId];
  return { getMsgId: () => msgId, getMagic1: () => m1, getMagic2: () => m2, _buffer: payload };
}

const num = (s) => Number(BigInt(s));   // decimal or 0x hex

function kv(words) {
  const out = {};
  for (const w of words) {
    const i = w.indexOf('=');
    out[w.slice(0, i)] = num(w.slice(i + 1));
  }
  return out;
}

const hex = (bytes) => Buffer.from(bytes).toString('hex');
const unhex = (s) => new Uint8Array(Buffer.from(s, 'hex'));
const hash = (h) => '0x' + (h >>> 0).toString(16).padStart(8, '0');

// The `event linktest_done ...` line of a finished session (shared with the relay harness).
function linktestDone(runner, res) {
  const r = res.report;
  if (r === null) return `event linktest_done ${runner.state} ${res.status}`;
  return `event linktest_done ${runner.state} ${res.status} ${r.framesReceived} ${r.framesCorrupted} ` +
    `${r.framesLost} ${r.framesDuplicate} ${r.framesReordered} ${r.bytesReceived} ${r.firstToLastUs} ` +
    `${r.crcFailures} ${r.syncRecoveries}`;
}

function main() {
  const out = [];
  let profile = 'standard';
  let nodeArgs = {};
  let hbArgs = null;
  let node = null;
  let fail = 0;
  let clock = 0n;
  let probe = null;
  let runner = null;

  const write = (frame) => {
    if (fail > 0) {
      fail--;
      out.push(`blocked ${hex(frame)}`);
      return false;
    }
    out.push(`tx ${hex(frame)}`);
    return true;
  };

  const build = () => {
    const hb = hbArgs ?? {};
    const n = new sf.SystemNode(PROFILES[profile], getInfo, write, {
      sysId: nodeArgs.sys ?? 0, compId: nodeArgs.comp ?? 0, wireHash: nodeArgs.wire_hash ?? 0,
      maxPeers: hb.max_peers ?? 16,
      heartbeat: new sf.HeartbeatConfig({
        enabled: hbArgs ? Boolean(hb.enabled ?? 1) : false,
        intervalMs: hb.interval ?? 1000, nodeType: hb.node_type ?? 0,
        statsEvery: hb.stats_every ?? 0, timeoutFactor: hb.k ?? 3,
      }),
    });
    n.events = {
      onPeerUp: (p) => out.push(`event peer_up ${p.sysId} ${p.compId}`),
      onPeerDown: (p) => out.push(`event peer_down ${p.sysId} ${p.compId}`),
      onRestart: (p) => out.push(`event restart ${p.sysId} ${p.compId} ${p.counter} ${p.uptimeMs}`),
      onStateChange: (p, old) => out.push(`event state_change ${p.sysId} ${p.compId} ${old} ${p.state}`),
      onSchemaMismatch: (p, h) => out.push(`event schema_mismatch ${p.sysId} ${p.compId} ${hash(h)}`),
      onLinkStats: (p, s) => out.push(
        `event link_stats ${p.sysId} ${p.compId} ${s.rxBytes} ${s.txBytes} ${s.rxFrames} ${s.txFrames} ` +
        `${s.crcFailures} ${s.syncRecoveries} ${s.seqGaps} ${s.lenErrors}`),
    };
    return n;
  };

  for (const raw of fs.readFileSync(0, 'utf8').split(/\r?\n/)) {
    const words = raw.split('#', 1)[0].split(/\s+/).filter((w) => w);
    if (words.length === 0) continue;
    const [cmd, ...args] = words;
    if (cmd === 'profile') {
      profile = args[0];
    } else if (cmd === 'node') {
      nodeArgs = kv(args);
    } else if (cmd === 'heartbeat') {
      hbArgs = kv(args);
    } else {
      if (node === null) node = build();
      if (cmd === 'state') {
        node.state = num(args[0]);
      } else if (cmd === 'feed') {
        for (const f of node.feed(unhex(args.slice(1).join('')), num(args[0]))) {
          out.push(`app ${f.msgId} ${hex(f.msgData.subarray(0, f.msgLen))}`);
        }
      } else if (cmd === 'poll') {
        node.poll(num(args[0]));
      } else if (cmd === 'writefail') {
        fail = num(args[0]);
      } else if (cmd === 'send') {
        node.send(appMessage(num(args[0]), unhex(args[1])));
      } else if (cmd === 'clock_us') {
        clock = BigInt(args[0]);
      } else if (cmd === 'pingresp') {
        node.respondToPing = Boolean(num(args[0]));
      } else if (cmd === 'probe') {
        const a = kv(args);
        probe = new sf.LatencyProbe(node, () => clock, {
          target: [a.target_sys ?? 0, a.target_comp ?? 0], padding: a.padding ?? 0,
          timeoutUs: a.timeout_us ?? 1000000,
        });
        probe.onPong = (seq, rtt) => out.push(`event pong ${seq} ${rtt}`);
      } else if (cmd === 'ping') {
        probe.send();
      } else if (cmd === 'expire') {
        probe.expire();
      } else if (cmd === 'latency') {
        out.push(sf.formatLatencyReport(probe.report()));
      } else if (cmd === 'linktest_responder') {
        new sf.LinkTestResponder(node);
      } else if (cmd === 'runner') {
        const a = kv(args);
        const r = new sf.LinkTestRunner(node, () => clock, [a.target_sys ?? 0, a.target_comp ?? 0]);
        r.onAck = (status, maxTail) => out.push(`event linktest_ack ${status} ${maxTail}`);
        r.onDone = (res) => out.push(linktestDone(r, res));
        runner = r;
      } else if (cmd === 'linktest_start') {
        const a = kv(args);
        runner.start(a.mode ?? 0, {
          testId: a.test_id ?? 1, seed: a.seed ?? 1, payloadSize: a.payload_size ?? 64,
          frameCount: a.frame_count ?? 0, durationMs: a.duration_ms ?? 0, rateHz: a.rate_hz ?? 0,
        });
      } else if (cmd === 'linktest_stop') {
        runner.stop();
      } else if (cmd === 'prbs') {
        const [seed, testId, seq, n] = args.map(num);
        out.push(`prbs ${hex(sf.prbs(seed, testId, seq, n))}`);
      } else if (cmd === 'peers') {
        for (const p of node.peers) {
          out.push(`peer ${p.sysId} ${p.compId} ${p.up ? 1 : 0} ${p.counter} ${p.uptimeMs} ` +
            `${p.intervalMs} ${p.state} ${hash(p.wireHash)} ${p.nodeType} ${p.flags} ` +
            `${p.lost} ${p.lastMs}`);
        }
      } else {
        process.stderr.write(`unknown command '${cmd}'\n`);
        process.exit(1);
      }
    }
  }
  if (node === null) node = build();
  const d = node.diagnostics;
  out.push(`diag ${d.cntCrcFailures} ${d.cntLenErrors} ${d.cntSeqGaps} ${d.cntSystemFrames} ` +
    `${d.cntSystemRejected} ${d.rxFrames} ${d.rxBytes} ${d.txFrames} ${d.txBytes} ${d.peersDropped}`);
  process.stdout.write(out.map((l) => l + '\n').join(''));
}

main();
