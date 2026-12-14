// Jazzer.js (coverage-guided, libFuzzer engine) harness for the JavaScript runtime's
// AccumulatingReader. The JavaScript runtime is compiled from the TypeScript source, so
// this covers TypeScript too.
//
//   cd tests/fuzz/js && npm ci
//   python ../make_seed_corpus.py corpus
//   npx jazzer fuzz_parser corpus --sync -- -max_total_time=60 -max_len=4096
//
// Every input is fed to every profile two ways: split in two addData() calls (the
// cross-buffer path), and byte by byte (stream mode, system messages delivered). Besides
// any exception, the harness fails when a reader does not drain or reports a frame whose
// length exceeds its data. The message table matches tests/fuzz/corpus.py.
const path = require('path');

const fp = require(path.join(__dirname, '..', '..', '..', 'src', 'struct_frame', 'boilerplate', 'js', 'frame-profiles.js'));

const TABLE = { 1: [8, 11, 22], 2: [32, 33, 44], 3: [100, 55, 66], 4: [1, 77, 88], 5: [200, 99, 111] };
const CONFIGS = [fp.ProfileStandardConfig, fp.ProfileSensorConfig, fp.ProfileIPCConfig,
  fp.ProfileBulkConfig, fp.ProfileNetworkConfig];

function getInfo(id) {
  const e = TABLE[id];
  return e ? { size: e[0], minSize: e[0], magic1: e[1], magic2: e[2] } : undefined;
}

// Invariants of any reported frame. (A valid frame may be longer than the table says --
// a newer sender's extension fields -- or carry an unknown id, so neither is checked.)
function check(r) {
  if (!r || !r.valid) return;
  if (r.msgLen > r.msgData.length) {
    throw new Error(`frame msgLen ${r.msgLen} exceeds its data (${r.msgData.length} bytes)`);
  }
}

function drain(reader, budget) {
  // Every call either returns null or consumes at least one byte, so a reader holding
  // `budget` bytes must be drained after that many calls.
  for (let i = 0; i <= budget; i++) {
    const r = reader.tryNext();
    if (r === null) return;
    check(r);
  }
  throw new Error('reader did not drain');
}

module.exports.fuzz = function (data) {
  if (data.length === 0) return;
  const bytes = new Uint8Array(data);
  const mid = bytes.length >> 1;
  for (const cfg of CONFIGS) {
    const reader = new fp.AccumulatingReader(cfg, getInfo, 1024, false);
    reader.addData(bytes.subarray(0, mid));
    drain(reader, bytes.length + 1);
    reader.addData(bytes.subarray(mid));
    drain(reader, bytes.length + 1);

    const stream = new fp.AccumulatingReader(cfg, getInfo, 1024, true);
    for (const b of bytes) check(stream.pushByte(b));
  }
};
