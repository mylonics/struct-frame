// System messages: struct-frame's own messages (heartbeat, ping, link tests, RPC).
//
// A system message is an ordinary frame of the active profile whose message id is 0 (and
// whose package id is 0 on profiles that have one). The first payload byte is the system
// message id (see `sf_system`), followed by the message's fixed fields and an optional raw
// tail:
//
//     <profile header, MSG_ID = 0> [SYS_MSG_ID] fixed fields [tail] <profile CRC, if any>
//
// The length field, where the profile has one, counts the whole payload (1 + fixed + tail).
// The CRC is the profile's Fletcher-16 with the *system message's* magic bytes mixed in, and
// the sequence, system and component ids are the profile's own header fields, so system
// messages share the sender's sequence space with its application frames.
//
// Some system messages carry a raw tail after their fixed fields (ping padding, link-test
// data, RPC payloads). A tail needs a length field: on length-less profiles (Minimal) every
// system message is sent with an empty tail, and a reader sizes the frame from SYS_MSG_ID
// (1 + fixed size).

use alloc::{vec, vec::Vec};

use crate::frame_base::{FrameMsgInfo, MessageInfo, StructFrameMessage};
use crate::frame_profiles::{encode_with_crc, max_payload_for_length_bytes, ProfileConfig};
use crate::sf_system;

/// Application message id that carries system messages. Schemas cannot declare it.
pub const SYSTEM_MSG_ID: u16 = 0;
/// Largest tail accepted after a system message's fixed fields.
pub const MAX_TAIL: usize = sf_system::MAX_TAIL as usize;

/// System message ids that may carry a tail.
pub const TAIL_MESSAGES: [u16; 5] = [
    <sf_system::Ping as StructFrameMessage>::MSG_ID,
    <sf_system::Pong as StructFrameMessage>::MSG_ID,
    <sf_system::LinkTestData as StructFrameMessage>::MSG_ID,
    <sf_system::RpcRequest as StructFrameMessage>::MSG_ID,
    <sf_system::RpcResponse as StructFrameMessage>::MSG_ID,
];

/// Size limits and magic bytes of a system message, for the frame readers (sizes exclude the
/// SYS_MSG_ID byte). `min_size` is the fixed size; `size` also allows MAX_TAIL for the
/// messages that take a tail; `base_size == size` so the CRC is never extension-split.
pub fn message_info(msg_id: u16) -> Option<MessageInfo> {
    let info = sf_system::get_message_info(msg_id)?;
    let fixed = info.size;
    let largest = fixed + if TAIL_MESSAGES.contains(&msg_id) { MAX_TAIL } else { 0 };
    Some(MessageInfo::new_variable(largest, info.magic1, info.magic2, largest, fixed))
}

/// Largest tail `config` can carry after system message `sys_msg_id`: 0 when the message
/// takes no tail or the profile has no length field, else
/// `min(MAX_TAIL, max_payload - 1 - fixed)`.
pub fn tail_limit(config: &ProfileConfig, sys_msg_id: u16) -> usize {
    let info = match sf_system::get_message_info(sys_msg_id) {
        Some(info) => info,
        None => return 0,
    };
    if !TAIL_MESSAGES.contains(&sys_msg_id) || !config.payload.has_length {
        return 0;
    }
    let max_payload = max_payload_for_length_bytes(config.payload.length_bytes);
    MAX_TAIL.min(max_payload.saturating_sub(1 + info.size))
}

/// Encode a system message (and its tail) as an id-0 frame of `config`.
/// Returns the frame size, or 0 (never truncating) when `M` is not a system message, a tail
/// is given for a message that takes none or on a profile without a length field, the tail
/// is over `tail_limit`, or the buffer is too small.
pub fn encode<M: StructFrameMessage>(
    config: &ProfileConfig,
    buffer: &mut [u8],
    msg: &M,
    tail: &[u8],
    seq: u8,
    sys_id: u8,
    comp_id: u8,
) -> usize {
    match message_info(M::MSG_ID) {
        Some(info) if info.min_size == M::MAX_SIZE && info.magic1 == M::MAGIC1 && info.magic2 == M::MAGIC2 => {}
        _ => return 0,
    };
    if !tail.is_empty() && tail.len() > tail_limit(config, M::MSG_ID) {
        return 0;
    }
    let mut payload = vec![0u8; 1 + M::MAX_SIZE + tail.len()];
    payload[0] = M::MSG_ID as u8;
    if msg.pack_max_size(&mut payload[1..1 + M::MAX_SIZE]) != M::MAX_SIZE {
        return 0;
    }
    payload[1 + M::MAX_SIZE..].copy_from_slice(tail);
    // Message id 0, package 0; the plain checksum (base size = whole payload).
    encode_with_crc(config, buffer, seq, sys_id, comp_id, 0, SYSTEM_MSG_ID as u8, &payload, M::MAGIC1, M::MAGIC2)
}

/// The fixed fields and the tail of a valid system message returned by a reader
/// (`frame.is_system`; `msg_data` starts after the SYS_MSG_ID byte), or None when it is not
/// one.
pub fn split(frame: &FrameMsgInfo) -> Option<(&[u8], &[u8])> {
    if !frame.valid || !frame.is_system {
        return None;
    }
    let info = message_info(frame.msg_id)?;
    if frame.msg_data.len() < info.min_size {
        return None;
    }
    Some(frame.msg_data.split_at(info.min_size))
}

/// Decode the system message `M` and the tail of a valid system message.
pub fn decode<M: StructFrameMessage>(frame: &FrameMsgInfo) -> Option<(M, Vec<u8>)> {
    if frame.msg_id != M::MSG_ID {
        return None;
    }
    let (fixed, tail) = split(frame)?;
    Some((M::unpack(fixed)?, tail.to_vec()))
}
