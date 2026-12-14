/**
 * Encode two messages into a Standard-profile byte stream and decode them again.
 *
 *   struct-frame examples/basic/hello.sf --build-js --js-path out/js
 *   cp examples/basic/hello.js out/js/ && node out/js/hello.js
 */
const { AccumulatingReader, BufferWriter, ProfileStandardConfig } = require('./frame-profiles');
const { Heartbeat, Pose, VehicleType, getMessageInfo, decodeMessage } = require('./hello.structframe');

// ---- encode ----
const writer = new BufferWriter(ProfileStandardConfig, 256);
writer.write(new Pose({ pitch: 100, yawRate: -1.45, sample: 4883 }));
writer.write(new Heartbeat({ id: 23, type: VehicleType.Quadcopter }));
const stream = writer.data();
console.log(`encoded ${stream.length} bytes`);

// ---- decode: add chunks as they arrive; tryNext() returns null once they are used up ----
const reader = new AccumulatingReader(ProfileStandardConfig, getMessageInfo);
reader.addData(stream);
let frame;
while ((frame = reader.tryNext()) !== null) {
  const msg = decodeMessage(frame); // undefined for corrupt frames and unknown IDs
  if (msg instanceof Pose) {
    console.log(`pose: pitch=${msg.pitch.toFixed(1)} yawRate=${msg.yawRate.toFixed(2)} sample=${msg.sample}`);
  } else if (msg instanceof Heartbeat) {
    console.log(`heartbeat: id=${msg.id} type=${msg.type}`);
  }
}
