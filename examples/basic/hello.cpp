// Encode two messages into a Standard-profile byte stream and decode them again.
//
//   struct-frame examples/basic/hello.sf --build-cpp --cpp-path out/cpp
//   g++ -std=c++20 -Iout/cpp examples/basic/hello.cpp -o hello && ./hello
#include <cstdio>

#include "frame_profiles.hpp"
#include "hello.structframe.hpp"

using namespace structframe;

int main() {
  // ---- encode ----
  uint8_t tx[256];
  ProfileStandardWriter writer(tx, sizeof(tx));

  hello::Pose pose{};
  pose.pitch = 100.0f;
  pose.yaw_rate = -1.45f;
  pose.sample = 4883;
  writer.write(pose);

  hello::Heartbeat hb{};
  hb.id = 23;
  hb.type = hello::VehicleType::Quadcopter;
  writer.write(hb);
  std::printf("encoded %zu bytes\n", writer.size());

  // ---- decode: feed bytes as they arrive (here, all at once) ----
  ProfileStandardAccumulatingReader reader(hello::get_message_info);
  reader.add_data(tx, writer.size());

  // try_next keeps going past corrupt frames; it stops when the data is used up.
  FrameMsgInfo frame;
  while (reader.try_next(frame)) {
    if (!frame.valid) continue;
    if (frame.msg_id == hello::Pose::MSG_ID) {
      hello::Pose decoded;
      decoded.deserialize(frame);
      std::printf("pose: pitch=%.1f yaw_rate=%.2f sample=%u\n", decoded.pitch, decoded.yaw_rate,
                  static_cast<unsigned>(decoded.sample));
    } else if (frame.msg_id == hello::Heartbeat::MSG_ID) {
      hello::Heartbeat decoded;
      decoded.deserialize(frame);
      std::printf("heartbeat: id=%u type=%u\n", static_cast<unsigned>(decoded.id),
                  static_cast<unsigned>(decoded.type));
    }
  }
  return 0;
}
