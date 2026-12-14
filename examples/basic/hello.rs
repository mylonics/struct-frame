//! Encode two messages into a Standard-profile byte stream and decode them again.
//!
//!   struct-frame examples/basic/hello.sf --build-rust --rust-path out/rust
//!   cargo new hello && cp examples/basic/hello.rs hello/src/main.rs
//!   (add `struct_frame_sdk = { path = "../out/rust" }` under [dependencies]) && cargo run
use struct_frame_sdk::hello::{Heartbeat, Pose, VehicleType};
use struct_frame_sdk::prelude::*;

fn main() {
    // ---- encode ----
    let mut writer = BufferWriter::new(PROFILE_STANDARD_CONFIG, 256);
    writer.write(&Pose { pitch: 100.0, yaw_rate: -1.45, sample: 4883 });
    writer.write(&Heartbeat { id: 23, r#type: VehicleType::QUADCOPTER });
    println!("encoded {} bytes", writer.data().len());

    // ---- decode: add chunks as they arrive; frames() stops once they are used up ----
    let mut reader = AccumulatingReader::with_message_info(
        PROFILE_STANDARD_CONFIG, 1024, struct_frame_sdk::get_message_info);
    reader.add_data(writer.data());
    for frame in reader.frames().filter(|f| f.valid) {
        if frame.msg_id == Pose::MSG_ID {
            if let Some(pose) = Pose::deserialize(&frame) {
                println!("pose: pitch={:.1} yaw_rate={:.2} sample={}", pose.pitch, pose.yaw_rate, pose.sample);
            }
        } else if frame.msg_id == Heartbeat::MSG_ID {
            if let Some(hb) = Heartbeat::deserialize(&frame) {
                println!("heartbeat: id={} type={}", hb.id, hb.r#type as u8);
            }
        }
    }
}
