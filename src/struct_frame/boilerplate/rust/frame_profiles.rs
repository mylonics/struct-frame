// Frame Profiles - Pre-defined Header + Payload combinations (Rust)
// Mirrors frame_profiles.h from C boilerplate

use alloc::{vec, vec::Vec};

use crate::frame_base::{fletcher_checksum, fletcher_checksum_ext, FrameMsgInfo, FrameMsgStatus, MessageInfo, ParserDiagnostics, StructFrameMessage};
use crate::frame_headers::{
    get_basic_second_start_byte, get_tiny_start_byte, HeaderConfig, HeaderType,
    BASIC_START_BYTE, HEADER_BASIC_CONFIG, HEADER_NONE_CONFIG, HEADER_TINY_CONFIG,
};
use crate::payload_types::{
    PayloadConfig, PAYLOAD_DEFAULT_CONFIG, PAYLOAD_EXTENDED_CONFIG,
    PAYLOAD_EXTENDED_MULTI_SYSTEM_STREAM_CONFIG, PAYLOAD_MINIMAL_CONFIG,
};
use crate::system_frames;

/// Profile configuration - combines a HeaderConfig with a PayloadConfig.
#[derive(Debug, Clone, Copy)]
pub struct ProfileConfig {
    pub header: HeaderConfig,
    pub payload: PayloadConfig,
}

impl ProfileConfig {
    pub const fn new(header: HeaderConfig, payload: PayloadConfig) -> Self {
        ProfileConfig { header, payload }
    }

    /// Total header size (start bytes + payload header fields)
    #[inline]
    pub fn header_size(&self) -> usize {
        self.header.num_start_bytes as usize + self.payload.header_size()
    }

    /// Footer size (CRC bytes)
    #[inline]
    pub fn footer_size(&self) -> usize {
        self.payload.footer_size()
    }

    /// Total overhead
    #[inline]
    pub fn overhead(&self) -> usize {
        self.header_size() + self.footer_size()
    }

    /// Compute start byte1 for this profile
    #[inline]
    pub fn computed_start_byte1(&self) -> u8 {
        if self.header.encodes_payload_type && self.header.num_start_bytes == 1 {
            get_tiny_start_byte(self.payload.payload_type as u8)
        } else {
            self.header.start_byte1
        }
    }

    /// Compute start byte2 for this profile (Basic headers only)
    #[inline]
    pub fn computed_start_byte2(&self) -> u8 {
        if self.header.encodes_payload_type && self.header.num_start_bytes == 2 {
            get_basic_second_start_byte(self.payload.payload_type as u8)
        } else {
            0
        }
    }
}

// Pre-defined profile configurations

/// Profile Standard: Basic + Default
/// Frame: [0x90] [0x71] [LEN] [MSG_ID] [PAYLOAD] [CRC1] [CRC2]
pub const PROFILE_STANDARD_CONFIG: ProfileConfig =
    ProfileConfig::new(HEADER_BASIC_CONFIG, PAYLOAD_DEFAULT_CONFIG);

/// Profile Sensor: Tiny + Minimal
/// Frame: [0x70] [MSG_ID] [PAYLOAD]
pub const PROFILE_SENSOR_CONFIG: ProfileConfig =
    ProfileConfig::new(HEADER_TINY_CONFIG, PAYLOAD_MINIMAL_CONFIG);

/// Profile IPC: None + Minimal
/// Frame: [MSG_ID] [PAYLOAD]
pub const PROFILE_IPC_CONFIG: ProfileConfig =
    ProfileConfig::new(HEADER_NONE_CONFIG, PAYLOAD_MINIMAL_CONFIG);

/// Profile Bulk: Basic + Extended
/// Frame: [0x90] [0x74] [LEN_LO] [LEN_HI] [PKG_ID] [MSG_ID] [PAYLOAD] [CRC1] [CRC2]
pub const PROFILE_BULK_CONFIG: ProfileConfig =
    ProfileConfig::new(HEADER_BASIC_CONFIG, PAYLOAD_EXTENDED_CONFIG);

/// Profile Network: Basic + ExtendedMultiSystemStream
pub const PROFILE_NETWORK_CONFIG: ProfileConfig =
    ProfileConfig::new(HEADER_BASIC_CONFIG, PAYLOAD_EXTENDED_MULTI_SYSTEM_STREAM_CONFIG);

// =============================================================================
// Helpers
// =============================================================================

/// Max representable payload length for a given number of length bytes.
pub(crate) fn max_payload_for_length_bytes(length_bytes: u8) -> usize {
    match length_bytes {
        1 => 255,
        2 => 65535,
        _ => 0,
    }
}

// =============================================================================
// encode_with_crc
// =============================================================================

/// Encode a message with CRC into a buffer.
///
/// Returns the number of bytes written, or 0 on error (buffer too small,
/// payload exceeds length-field capacity, or msg_id > 255 on a profile
/// without a pkg_id field).
#[inline]
#[allow(clippy::too_many_arguments)] // one argument per frame field, as in the C runtime
pub fn encode_with_crc(
    config: &ProfileConfig,
    buffer: &mut [u8],
    seq: u8,
    sys_id: u8,
    comp_id: u8,
    pkg_id: u8,
    msg_id: u8,
    payload: &[u8],
    magic1: u8,
    magic2: u8,
) -> usize {
    // A2: reject oversized payloads before corrupting the length field
    if config.payload.has_length {
        let max_len = max_payload_for_length_bytes(config.payload.length_bytes);
        if payload.len() > max_len {
            return 0;
        }
    }

    let header_size = config.header_size();
    let footer_size = config.footer_size();
    let total_size = header_size + footer_size + payload.len();

    if buffer.len() < total_size {
        return 0;
    }

    let mut idx = 0;

    // Write start bytes
    if config.header.num_start_bytes >= 1 {
        buffer[idx] = config.computed_start_byte1();
        idx += 1;
    }
    if config.header.num_start_bytes >= 2 {
        buffer[idx] = config.computed_start_byte2();
        idx += 1;
    }

    let crc_start = idx;

    // Write optional fields before length
    if config.payload.has_seq {
        buffer[idx] = seq;
        idx += 1;
    }
    if config.payload.has_sys_id {
        buffer[idx] = sys_id;
        idx += 1;
    }
    if config.payload.has_comp_id {
        buffer[idx] = comp_id;
        idx += 1;
    }

    // Write length field
    if config.payload.has_length {
        if config.payload.length_bytes == 1 {
            buffer[idx] = payload.len() as u8;
            idx += 1;
        } else {
            buffer[idx] = (payload.len() & 0xFF) as u8;
            buffer[idx + 1] = ((payload.len() >> 8) & 0xFF) as u8;
            idx += 2;
        }
    }

    // Write package ID
    if config.payload.has_pkg_id {
        buffer[idx] = pkg_id;
        idx += 1;
    }

    // Write message ID
    buffer[idx] = msg_id;
    idx += 1;

    // Write payload
    buffer[idx..idx + payload.len()].copy_from_slice(payload);
    idx += payload.len();

    // Calculate and write CRC
    if config.payload.has_crc {
        let ck = fletcher_checksum(&buffer[crc_start..idx], magic1, magic2);
        buffer[idx] = ck.byte1;
        buffer[idx + 1] = ck.byte2;
        idx += 2;
    }

    idx
}

/// Encode a message with CRC and extension-aware checksum.
///
/// Same as encode_with_crc but accepts base_size for the extension-aware CRC algorithm.
/// When base_size == payload.len(), produces identical output to encode_with_crc.
#[allow(clippy::too_many_arguments)]
#[inline]
pub fn encode_with_crc_ext(
    config: &ProfileConfig,
    buffer: &mut [u8],
    seq: u8,
    sys_id: u8,
    comp_id: u8,
    pkg_id: u8,
    msg_id: u8,
    payload: &[u8],
    magic1: u8,
    magic2: u8,
    base_size: usize,
) -> usize {
    // A2: reject oversized payloads before corrupting the length field
    if config.payload.has_length {
        let max_len = max_payload_for_length_bytes(config.payload.length_bytes);
        if payload.len() > max_len {
            return 0;
        }
    }

    let header_size = config.header_size();
    let footer_size = config.footer_size();
    let total_size = header_size + footer_size + payload.len();

    if buffer.len() < total_size {
        return 0;
    }

    let mut idx = 0;

    if config.header.num_start_bytes >= 1 {
        buffer[idx] = config.computed_start_byte1();
        idx += 1;
    }
    if config.header.num_start_bytes >= 2 {
        buffer[idx] = config.computed_start_byte2();
        idx += 1;
    }

    let crc_start = idx;

    if config.payload.has_seq { buffer[idx] = seq; idx += 1; }
    if config.payload.has_sys_id { buffer[idx] = sys_id; idx += 1; }
    if config.payload.has_comp_id { buffer[idx] = comp_id; idx += 1; }

    if config.payload.has_length {
        if config.payload.length_bytes == 1 {
            buffer[idx] = payload.len() as u8; idx += 1;
        } else {
            buffer[idx] = (payload.len() & 0xFF) as u8;
            buffer[idx + 1] = ((payload.len() >> 8) & 0xFF) as u8;
            idx += 2;
        }
    }

    if config.payload.has_pkg_id { buffer[idx] = pkg_id; idx += 1; }
    buffer[idx] = msg_id; idx += 1;

    buffer[idx..idx + payload.len()].copy_from_slice(payload);
    idx += payload.len();

    if config.payload.has_crc {
        let ck = if config.payload.has_length && base_size < payload.len() {
            let overhead_in_crc = idx - crc_start - payload.len();
            let base_end = crc_start + overhead_in_crc + base_size;
            fletcher_checksum_ext(&buffer[crc_start..base_end], &buffer[base_end..idx], magic1, magic2)
        } else {
            fletcher_checksum(&buffer[crc_start..idx], magic1, magic2)
        };
        buffer[idx] = ck.byte1;
        buffer[idx + 1] = ck.byte2;
        idx += 2;
    }

    idx
}

/// Encode a minimal message (no length, no CRC) into a buffer.
///
/// Returns the number of bytes written, or 0 on error.
#[inline]
pub fn encode_minimal(
    config: &ProfileConfig,
    buffer: &mut [u8],
    msg_id: u8,
    payload: &[u8],
) -> usize {
    let header_size = config.header_size();
    let total_size = header_size + payload.len();

    if buffer.len() < total_size {
        return 0;
    }

    let mut idx = 0;

    // Write start bytes
    if config.header.num_start_bytes >= 1 {
        buffer[idx] = config.computed_start_byte1();
        idx += 1;
    }
    if config.header.num_start_bytes >= 2 {
        buffer[idx] = config.computed_start_byte2();
        idx += 1;
    }

    // Write message ID
    buffer[idx] = msg_id;
    idx += 1;

    // Write payload
    buffer[idx..idx + payload.len()].copy_from_slice(payload);
    idx += payload.len();

    idx
}

// =============================================================================
// parse_with_crc / parse_minimal
// =============================================================================

/// Parse a frame with CRC from a buffer.
///
/// Returns FrameMsgInfo with valid=true if parsing succeeded.
/// Sets status to WaitingForStart on bad start bytes, Collecting on insufficient data.
#[inline]
pub fn parse_with_crc(
    config: &ProfileConfig,
    buffer: &[u8],
    get_message_info: &dyn Fn(u16) -> Option<MessageInfo>,
) -> FrameMsgInfo {
    let header_size = config.header_size();
    let footer_size = config.footer_size();
    let overhead = header_size + footer_size;

    if buffer.len() < overhead {
        // B2: not enough data yet
        return FrameMsgInfo { status: FrameMsgStatus::Collecting, ..FrameMsgInfo::invalid() };
    }

    let mut idx = 0;

    // Verify start bytes — B2: WaitingForStart on mismatch
    if config.header.num_start_bytes >= 1 {
        if buffer[idx] != config.computed_start_byte1() {
            return FrameMsgInfo { status: FrameMsgStatus::WaitingForStart, ..FrameMsgInfo::invalid() };
        }
        idx += 1;
    }
    if config.header.num_start_bytes >= 2 {
        if buffer[idx] != config.computed_start_byte2() {
            return FrameMsgInfo { status: FrameMsgStatus::WaitingForStart, ..FrameMsgInfo::invalid() };
        }
        idx += 1;
    }

    let crc_start = idx;
    let mut seq = 0u8;
    let mut sys_id = 0u8;
    let mut comp_id = 0u8;

    // Skip optional fields
    if config.payload.has_seq {
        seq = buffer[idx];
        idx += 1;
    }
    if config.payload.has_sys_id {
        sys_id = buffer[idx];
        idx += 1;
    }
    if config.payload.has_comp_id {
        comp_id = buffer[idx];
        idx += 1;
    }

    // Read length field
    let msg_len = if config.payload.has_length {
        if config.payload.length_bytes == 1 {
            let l = buffer[idx] as usize;
            idx += 1;
            l
        } else {
            let l = (buffer[idx] as usize) | ((buffer[idx + 1] as usize) << 8);
            idx += 2;
            l
        }
    } else {
        0
    };

    // Read message ID (high byte is pkg_id when has_pkg_id, low byte is msg_id)
    let mut msg_id: u16 = 0;
    let mut pkg_id: u8 = 0;
    if config.payload.has_pkg_id {
        pkg_id = buffer[idx];
        msg_id = (buffer[idx] as u16) << 8;
        idx += 1;
    }
    msg_id |= buffer[idx] as u16;
    let _ = idx;  // idx no longer needed after reading msg_id

    // Verify total size — B2: Collecting if not enough data
    let total_size = overhead + msg_len;
    if buffer.len() < total_size {
        return FrameMsgInfo { status: FrameMsgStatus::Collecting, ..FrameMsgInfo::invalid() };
    }

    // Message id 0 (package 0) carries a system message: the first payload byte is its
    // SYS_MSG_ID, which selects the magic bytes and the allowed length.
    let sys_info = if msg_id == system_frames::SYSTEM_MSG_ID {
        let info = if msg_len >= 1 {
            system_frames::message_info(buffer[header_size] as u16)
                .filter(|info| msg_len > info.min_size && msg_len - 1 <= info.size)
        } else {
            None
        };
        if info.is_none() {
            // Rejected: dropped whole (the length field keeps the framing aligned).
            return FrameMsgInfo {
                msg_len,
                frame_size: total_size,
                status: FrameMsgStatus::SyncRecovery,
                is_system: true,
                ..FrameMsgInfo::invalid()
            };
        }
        info
    } else {
        None
    };

    // Verify CRC (extension-aware)
    if config.payload.has_crc {
        let crc_len = total_size - crc_start - footer_size;
        let (magic1, magic2, base_size) = match sys_info {
            Some(info) => (info.magic1, info.magic2, msg_len),
            None => match get_message_info(msg_id) {
                Some(info) => (info.magic1, info.magic2, info.base_size),
                None => (0, 0, msg_len),
            },
        };
        let ck = if config.payload.has_length && base_size < msg_len {
            let overhead_in_crc = crc_len - msg_len;
            let base_end = crc_start + overhead_in_crc + base_size;
            fletcher_checksum_ext(
                &buffer[crc_start..base_end],
                &buffer[base_end..crc_start + crc_len],
                magic1,
                magic2,
            )
        } else {
            fletcher_checksum(&buffer[crc_start..crc_start + crc_len], magic1, magic2)
        };
        if ck.byte1 != buffer[total_size - 2] || ck.byte2 != buffer[total_size - 1] {
            return FrameMsgInfo {
                valid: false,
                msg_id,
                msg_len,
                frame_size: total_size,
                package_id: pkg_id,
                sequence: seq,
                system_id: sys_id,
                component_id: comp_id,
                status: FrameMsgStatus::CrcFailure,
                ..FrameMsgInfo::invalid()
            };
        }
    }

    // Extract payload bytes (a system message's start after its SYS_MSG_ID byte)
    let (msg_id, data_start, msg_len) = if sys_info.is_some() {
        (buffer[header_size] as u16, header_size + 1, msg_len - 1)
    } else {
        (msg_id, header_size, msg_len)
    };
    let msg_data = buffer[data_start..data_start + msg_len].to_vec();

    FrameMsgInfo {
        valid: true,
        msg_id,
        msg_len,
        frame_size: total_size,
        package_id: pkg_id,
        sequence: seq,
        system_id: sys_id,
        component_id: comp_id,
        msg_data,
        variable_encoding: Some(config.payload.has_length),
        is_system: sys_info.is_some(),
        ..Default::default()
    }
}

/// Parse a minimal frame (no length, no CRC) from a buffer.
/// Sets status to WaitingForStart or Collecting on failure.
#[inline]
pub fn parse_minimal(
    config: &ProfileConfig,
    buffer: &[u8],
    get_message_info: &dyn Fn(u16) -> Option<MessageInfo>,
) -> FrameMsgInfo {
    let header_size = config.header_size();

    if buffer.len() < header_size {
        return FrameMsgInfo { status: FrameMsgStatus::Collecting, ..FrameMsgInfo::invalid() };
    }

    let mut idx = 0;

    // Verify start bytes
    if config.header.num_start_bytes >= 1 {
        if buffer[idx] != config.computed_start_byte1() {
            return FrameMsgInfo { status: FrameMsgStatus::WaitingForStart, ..FrameMsgInfo::invalid() };
        }
        idx += 1;
    }
    if config.header.num_start_bytes >= 2 {
        if buffer[idx] != config.computed_start_byte2() {
            return FrameMsgInfo { status: FrameMsgStatus::WaitingForStart, ..FrameMsgInfo::invalid() };
        }
        idx += 1;
    }

    // Read message ID
    let mut msg_id = buffer[idx] as u16;
    let mut data_start = header_size;
    let is_system = msg_id == system_frames::SYSTEM_MSG_ID;

    let msg_len = if is_system {
        // A system message: the next byte is its SYS_MSG_ID, which gives the size. Without a
        // length field there is no tail: the payload is exactly the fixed fields.
        if buffer.len() < data_start + 1 {
            return FrameMsgInfo { status: FrameMsgStatus::Collecting, ..FrameMsgInfo::invalid() };
        }
        msg_id = buffer[data_start] as u16;
        data_start += 1;
        match system_frames::message_info(msg_id) {
            Some(info) => info.min_size,
            None => {
                return FrameMsgInfo {
                    status: FrameMsgStatus::WaitingForStart,
                    is_system: true,
                    ..FrameMsgInfo::invalid()
                }
            }
        }
    } else {
        // Get message length from callback
        match get_message_info(msg_id) {
            Some(info) => info.size,
            None => return FrameMsgInfo { status: FrameMsgStatus::WaitingForStart, ..FrameMsgInfo::invalid() },
        }
    };
    let total_size = data_start + msg_len;

    if buffer.len() < total_size {
        return FrameMsgInfo { status: FrameMsgStatus::Collecting, ..FrameMsgInfo::invalid() };
    }

    // Extract payload bytes
    let msg_data = buffer[data_start..total_size].to_vec();

    FrameMsgInfo {
        valid: true,
        msg_id,
        msg_len,
        frame_size: total_size,
        msg_data,
        variable_encoding: Some(false),
        is_system,
        ..Default::default()
    }
}

// =============================================================================
// encode_message_crc / encode_message_minimal — C1: zero-allocation encode
// =============================================================================

/// High-level: encode any StructFrameMessage with CRC using a profile config.
/// Uses variable-length pack() for variable messages (for profiles with length field).
/// C1: packs directly into the output buffer — no intermediate Vec allocation.
///
/// `pkg_id` is ignored: the package byte comes from the high byte of `M::MSG_ID`, as in
/// every other runtime. Sequence, system and component IDs are written as 0; use
/// `encode_message_crc_ext` to set them.
pub fn encode_message_crc<M: StructFrameMessage>(
    config: &ProfileConfig,
    buffer: &mut [u8],
    msg: &M,
    pkg_id: u8,
) -> usize {
    let _ = pkg_id;
    encode_message_crc_ext(config, buffer, msg, 0, 0, 0)
}

/// `encode_message_crc` with the sequence number and system/component IDs carried by
/// the profiles that have those fields (e.g. Network); ignored by the others.
pub fn encode_message_crc_ext<M: StructFrameMessage>(
    config: &ProfileConfig,
    buffer: &mut [u8],
    msg: &M,
    seq: u8,
    sys_id: u8,
    comp_id: u8,
) -> usize {
    // A2: reject msg_id > 255 on profiles that have no pkg_id field
    if !config.payload.has_pkg_id && M::MSG_ID > 255 {
        return 0;
    }

    let actual_pkg_id = (M::MSG_ID >> 8) as u8;
    let msg_id_byte = (M::MSG_ID & 0xFF) as u8;

    // Compute header/footer to find where the payload window starts
    let header_size = config.header_size();
    let footer_size = config.footer_size();
    // We need at least header + MAX_SIZE + footer to guarantee enough room for pack()
    let min_needed = header_size + M::MAX_SIZE + footer_size;
    if buffer.len() < min_needed {
        return 0;
    }

    // Pack directly into the payload window of the output buffer
    let payload_window = &mut buffer[header_size..header_size + M::MAX_SIZE];
    let payload_len = msg.pack(payload_window);

    // A2: payload_len must fit in the length field
    if config.payload.has_length {
        let max_len = max_payload_for_length_bytes(config.payload.length_bytes);
        if payload_len > max_len {
            return 0;
        }
    }

    // Now write header before the payload and CRC after it using the low-level helper.
    // We call encode_with_crc_ext on the full buffer, but the payload was already
    // written into place — copy it to a stack-temp so we can hand the whole buffer to
    // encode_with_crc_ext which expects an empty destination.
    // Rather than a temp copy, we rebuild directly (mirrors encode_with_crc_ext logic):
    let total_size = header_size + payload_len + footer_size;
    let mut idx = 0usize;

    if config.header.num_start_bytes >= 1 {
        buffer[idx] = config.computed_start_byte1();
        idx += 1;
    }
    if config.header.num_start_bytes >= 2 {
        buffer[idx] = config.computed_start_byte2();
        idx += 1;
    }

    let crc_start = idx;

    if config.payload.has_seq { buffer[idx] = seq; idx += 1; }
    if config.payload.has_sys_id { buffer[idx] = sys_id; idx += 1; }
    if config.payload.has_comp_id { buffer[idx] = comp_id; idx += 1; }

    if config.payload.has_length {
        if config.payload.length_bytes == 1 {
            buffer[idx] = payload_len as u8; idx += 1;
        } else {
            buffer[idx] = (payload_len & 0xFF) as u8;
            buffer[idx + 1] = ((payload_len >> 8) & 0xFF) as u8;
            idx += 2;
        }
    }

    if config.payload.has_pkg_id { buffer[idx] = actual_pkg_id; idx += 1; }
    buffer[idx] = msg_id_byte; idx += 1;

    // Payload already in place at buffer[header_size..header_size+payload_len]
    debug_assert_eq!(idx, header_size);
    idx += payload_len;

    if config.payload.has_crc {
        let ck = if config.payload.has_length && M::BASE_SIZE < payload_len {
            let overhead_in_crc = idx - crc_start - payload_len;
            let base_end = crc_start + overhead_in_crc + M::BASE_SIZE;
            fletcher_checksum_ext(
                &buffer[crc_start..base_end],
                &buffer[base_end..idx],
                M::MAGIC1,
                M::MAGIC2,
            )
        } else {
            fletcher_checksum(&buffer[crc_start..idx], M::MAGIC1, M::MAGIC2)
        };
        buffer[idx] = ck.byte1;
        buffer[idx + 1] = ck.byte2;
        idx += 2;
    }

    debug_assert_eq!(idx, total_size);
    idx
}

/// High-level: encode any StructFrameMessage minimal (no CRC) using a profile config.
/// Uses fixed-size pack_max_size() so the receiver can determine size without a length field.
/// C1: packs directly into the output buffer — no intermediate Vec allocation.
pub fn encode_message_minimal<M: StructFrameMessage>(
    config: &ProfileConfig,
    buffer: &mut [u8],
    msg: &M,
) -> usize {
    // A2: reject msg_id > 255 when no pkg_id field
    if !config.payload.has_pkg_id && M::MSG_ID > 255 {
        return 0;
    }

    let header_size = config.header_size();
    let total_size = header_size + M::MAX_SIZE;
    if buffer.len() < total_size {
        return 0;
    }

    // Pack directly into the payload window, then write start bytes + msg_id
    let payload_len = msg.pack_max_size(&mut buffer[header_size..header_size + M::MAX_SIZE]);

    let mut idx = 0usize;
    if config.header.num_start_bytes >= 1 {
        buffer[idx] = config.computed_start_byte1();
        idx += 1;
    }
    if config.header.num_start_bytes >= 2 {
        buffer[idx] = config.computed_start_byte2();
        idx += 1;
    }
    buffer[idx] = (M::MSG_ID & 0xFF) as u8;
    idx += 1;

    debug_assert_eq!(idx, header_size);
    idx + payload_len
}

// =============================================================================
// encode_message / parse_frame — config-dispatched entry points
// Matches the Python/TS/C# single-function API: one call, profile decides path.
// =============================================================================

/// Encode any StructFrameMessage using the profile config.
/// Dispatches to encode_message_crc or encode_message_minimal based on config.has_crc.
/// Returns the number of bytes written, or 0 on error.
#[inline]
pub fn encode_message<M: StructFrameMessage>(
    config: &ProfileConfig,
    buffer: &mut [u8],
    msg: &M,
    pkg_id: u8,
) -> usize {
    if config.payload.has_crc {
        encode_message_crc(config, buffer, msg, pkg_id)
    } else {
        encode_message_minimal(config, buffer, msg)
    }
}

/// Parse one frame from a buffer using the profile config.
/// Dispatches to parse_with_crc or parse_minimal based on config.has_crc.
pub fn parse_frame(
    config: &ProfileConfig,
    buffer: &[u8],
    get_message_info: &dyn Fn(u16) -> Option<MessageInfo>,
) -> FrameMsgInfo {
    if config.payload.has_crc {
        parse_with_crc(config, buffer, get_message_info)
    } else {
        parse_minimal(config, buffer, get_message_info)
    }
}

// =============================================================================
// BufferWriter - Encode multiple frames with automatic offset tracking
// =============================================================================

/// Writer for encoding multiple frames into a buffer
pub struct BufferWriter {
    config: ProfileConfig,
    data: Vec<u8>,
    offset: usize,
}

impl BufferWriter {
    pub fn new(config: ProfileConfig, capacity: usize) -> Self {
        BufferWriter {
            config,
            data: vec![0u8; capacity],
            offset: 0,
        }
    }

    /// Write one frame using the writer's profile (checksummed or minimal, whichever the
    /// profile is). Returns the bytes written, or 0 when the frame does not fit or the
    /// profile cannot carry the message ID.
    pub fn write<M: StructFrameMessage>(&mut self, msg: &M) -> usize {
        self.write_ext(msg, 0, 0, 0)
    }

    /// `write` with the sequence number and system/component IDs (used by profiles that
    /// carry them, such as Network).
    pub fn write_ext<M: StructFrameMessage>(&mut self, msg: &M, seq: u8, sys_id: u8, comp_id: u8) -> usize {
        let buf = &mut self.data[self.offset..];
        let written = if self.config.payload.has_crc || self.config.payload.has_length {
            encode_message_crc_ext(&self.config, buf, msg, seq, sys_id, comp_id)
        } else {
            encode_message_minimal(&self.config, buf, msg)
        };
        self.offset += written;
        written
    }

    /// Discard everything written so far.
    pub fn reset(&mut self) {
        self.offset = 0;
    }

    /// Write a message (with CRC) to the buffer. Prefer `write`, which picks the encoding
    /// from the profile.
    pub fn write_crc<M: StructFrameMessage>(&mut self, msg: &M, pkg_id: u8) -> usize {
        let buf = &mut self.data[self.offset..];
        let written = encode_message_crc(&self.config, buf, msg, pkg_id);
        self.offset += written;
        written
    }

    /// Write a minimal message (no CRC) to the buffer
    pub fn write_minimal<M: StructFrameMessage>(&mut self, msg: &M) -> usize {
        let buf = &mut self.data[self.offset..];
        let written = encode_message_minimal(&self.config, buf, msg);
        self.offset += written;
        written
    }

    /// Get the encoded data
    pub fn data(&self) -> &[u8] {
        &self.data[..self.offset]
    }

    /// Get the number of bytes written
    pub fn size(&self) -> usize {
        self.offset
    }
}

// =============================================================================
// BufferReader - Parse multiple frames from a buffer (B1: advance past bad frames)
// =============================================================================

/// Reader for parsing multiple frames from a buffer
pub struct BufferReader {
    config: ProfileConfig,
    data: Vec<u8>,
    offset: usize,
    deliver_system_frames: bool,
}

impl BufferReader {
    pub fn new(config: ProfileConfig, data: Vec<u8>) -> Self {
        BufferReader { config, data, offset: 0, deliver_system_frames: false }
    }

    /// Return system messages (`is_system`) from `next()` instead of skipping them.
    pub fn set_deliver_system_frames(&mut self, deliver: bool) {
        self.deliver_system_frames = deliver;
    }

    /// Get the next frame event from the buffer.
    ///
    /// Matches the cross-language BufferReader drain contract: returns Some(...)
    /// while forward progress is made — a valid frame, a complete-but-CRC-failed
    /// frame (status CrcFailure, skipped in full), or a SyncRecovery event for
    /// skipped garbage bytes. Returns None only when the buffer is drained or a
    /// trailing partial frame remains (Collecting).
    ///
    /// Canonical drain loop:
    ///   while let Some(f) = reader.next(&get_message_info) {
    ///       if f.valid { handle(f); } // else CrcFailure or SyncRecovery
    ///   }
    pub fn next(&mut self, get_message_info: &dyn Fn(u16) -> Option<MessageInfo>) -> Option<FrameMsgInfo> {
        loop {
            let result = self.next_event(get_message_info)?;
            if result.valid && result.is_system && !self.deliver_system_frames {
                continue;
            }
            return Some(result);
        }
    }

    fn next_event(&mut self, get_message_info: &dyn Fn(u16) -> Option<MessageInfo>) -> Option<FrameMsgInfo> {
        if self.offset >= self.data.len() {
            return None;
        }
        let remaining = &self.data[self.offset..];
        let result = if self.config.payload.has_crc {
            parse_with_crc(&self.config, remaining, get_message_info)
        } else {
            parse_minimal(&self.config, remaining, get_message_info)
        };

        if result.valid {
            self.offset += result.frame_size;
            return Some(result);
        }

        // Complete-but-invalid frame (CRC failure, rejected system message): surface it and
        // skip past it, so frames after a corrupt one are still delivered.
        if result.frame_size > 0 {
            self.offset += result.frame_size;
            return Some(result);
        }

        if result.status == FrameMsgStatus::Collecting {
            // Trailing partial frame — leave offset unchanged.
            return None;
        }

        // Bad start byte / unknown msg_id: skip to the next candidate start position
        // and surface a SyncRecovery event so drain loops keep advancing.
        let advance = self.find_next_start_byte_offset(remaining).max(1);
        self.offset += advance;
        let mut sync = FrameMsgInfo::invalid();
        sync.status = FrameMsgStatus::SyncRecovery;
        sync.frame_size = advance;
        Some(sync)
    }

    /// Drain-loop alias matching the AccumulatingReader / cross-language naming.
    pub fn try_next(&mut self, get_message_info: &dyn Fn(u16) -> Option<MessageInfo>) -> Option<FrameMsgInfo> {
        self.next(get_message_info)
    }

    /// Find the offset of the next possible start-byte sequence within `buf` starting at index 1.
    fn find_next_start_byte_offset(&self, buf: &[u8]) -> usize {
        match self.config.header.header_type {
            HeaderType::None => 1,
            HeaderType::Tiny => {
                let sb = self.config.computed_start_byte1();
                buf[1..].iter().position(|&b| b == sb).map(|p| p + 1).unwrap_or(buf.len())
            }
            HeaderType::Basic => {
                let sb2 = self.config.computed_start_byte2();
                for i in 1..buf.len().saturating_sub(1) {
                    if buf[i] == BASIC_START_BYTE && buf[i + 1] == sb2 {
                        return i;
                    }
                }
                if buf.last() == Some(&BASIC_START_BYTE) {
                    buf.len().saturating_sub(1)
                } else {
                    buf.len()
                }
            }
        }
    }
}

// =============================================================================
// AccumulatingReader - Parse from streaming data
// C2: head-pointer drain (no memmove per frame; compact only at threshold)
// A6: IPC/None-header resync
// A7: buffer overflow cap + early-reject on corrupted length
// =============================================================================

/// Type of the generated `get_message_info` functions.
pub type MessageInfoFn = fn(u16) -> Option<MessageInfo>;

/// Accumulating reader that handles partial messages across buffer boundaries.
///
/// Create it with `with_message_info` to use `frames()`, `next_frame()` and `push()`, which
/// need no callback argument:
///
/// ```ignore
/// let mut reader = AccumulatingReader::with_message_info(PROFILE_STANDARD_CONFIG, 4096, get_message_info);
/// reader.add_data(&bytes);
/// for frame in reader.frames().filter(|f| f.valid) {
///     if frame.msg_id == Status::MSG_ID { let s = Status::deserialize(&frame); }
/// }
/// ```
pub struct AccumulatingReader {
    config: ProfileConfig,
    buffer: Vec<u8>,
    /// Logical start of unconsumed data.
    head: usize,
    /// Maximum bytes to hold before enforcing overflow policy.
    capacity: usize,
    /// Diagnostic counters (stream mode)
    diagnostics: ParserDiagnostics,
    /// Last seen sequence number for gap detection
    last_seq: Option<u8>,
    /// True when the buffered bytes represent an incomplete frame awaiting more data.
    partial_pending: bool,
    /// Message-info function used by `frames()`, `next_frame()` and `push()`.
    message_info: Option<MessageInfoFn>,
    /// System messages (id-0 frames) are counted and skipped unless `deliver_system_frames`.
    deliver_system_frames: bool,
}

/// Iterator over the frames buffered in an `AccumulatingReader`; see `AccumulatingReader::frames`.
pub struct Frames<'a> {
    reader: &'a mut AccumulatingReader,
}

impl<'a> Iterator for Frames<'a> {
    type Item = FrameMsgInfo;

    fn next(&mut self) -> Option<FrameMsgInfo> {
        self.reader.next_frame()
    }
}

impl AccumulatingReader {
    pub fn new(config: ProfileConfig, capacity: usize) -> Self {
        AccumulatingReader {
            config,
            buffer: Vec::with_capacity(capacity),
            head: 0,
            capacity,
            diagnostics: ParserDiagnostics::default(),
            last_seq: None,
            partial_pending: false,
            message_info: None,
            deliver_system_frames: false,
        }
    }

    /// Return system messages (`is_system`) from `next()`/`push_byte()` instead of only
    /// counting them (`cnt_system_frames`).
    pub fn set_deliver_system_frames(&mut self, deliver: bool) {
        self.deliver_system_frames = deliver;
    }

    /// A reader that remembers the message-info function (normally the generated
    /// `get_message_info`), so `frames()`, `next_frame()` and `push()` need no argument.
    pub fn with_message_info(config: ProfileConfig, capacity: usize, message_info: MessageInfoFn) -> Self {
        let mut reader = Self::new(config, capacity);
        reader.message_info = Some(message_info);
        reader
    }

    /// Set or replace the function used by `frames()`, `next_frame()` and `push()`.
    pub fn set_message_info(&mut self, message_info: MessageInfoFn) {
        self.message_info = Some(message_info);
    }

    /// `try_next` with the stored message-info function. Without one, every checksummed
    /// frame fails its checksum (the checksum includes per-message magic bytes).
    pub fn next_frame(&mut self) -> Option<FrameMsgInfo> {
        match self.message_info {
            Some(f) => self.next(&f),
            None => self.next(&|_| None),
        }
    }

    /// `push_byte` with the stored message-info function.
    pub fn push(&mut self, byte: u8) -> Option<FrameMsgInfo> {
        match self.message_info {
            Some(f) => self.push_byte(byte, &f),
            None => self.push_byte(byte, &|_| None),
        }
    }

    /// Drain the buffered frames. Yields corrupt-frame and resync events too (with
    /// `valid == false`), like `try_next`, so filter on `valid`.
    pub fn frames(&mut self) -> Frames<'_> {
        Frames { reader: self }
    }

    /// Get a snapshot of the current diagnostic counters.
    pub fn diagnostics(&self) -> ParserDiagnostics {
        self.diagnostics
    }

    /// The profile this reader parses.
    pub fn config(&self) -> &ProfileConfig {
        &self.config
    }

    /// Reset all diagnostic counters to zero.
    pub fn reset_diagnostics(&mut self) {
        self.diagnostics = ParserDiagnostics::default();
    }

    /// Add data to the internal buffer.
    /// A7: when adding would exceed capacity, compact first; if still full, drop with diagnostic.
    pub fn add_data(&mut self, data: &[u8]) {
        // Compact first to reclaim drained space
        if self.head > 0 {
            self.buffer.drain(..self.head);
            self.head = 0;
        }
        let available = self.capacity.saturating_sub(self.buffer.len());
        if data.len() <= available {
            self.buffer.extend_from_slice(data);
        } else {
            // Partial fill to capacity, drop the rest
            self.buffer.extend_from_slice(&data[..available]);
            let dropped = data.len() - available;
            self.diagnostics.cnt_failed_bytes += dropped as u32;
            self.diagnostics.cnt_sync_recoveries += 1;
        }
    }

    fn buf(&self) -> &[u8] {
        &self.buffer[self.head..]
    }

    /// Number of unread bytes currently buffered.
    pub fn remaining(&self) -> usize {
        self.buf().len()
    }

    /// True when there are unread bytes buffered.
    pub fn has_more(&self) -> bool {
        self.remaining() > 0
    }

    /// True when parsing reached a trailing incomplete frame and is waiting for more data.
    pub fn has_partial(&self) -> bool {
        self.partial_pending && self.has_more()
    }

    /// Number of bytes currently buffered for a trailing incomplete frame.
    pub fn partial_size(&self) -> usize {
        if self.has_partial() {
            self.remaining()
        } else {
            0
        }
    }

    /// Try to parse one progress-making item.
    ///
    /// Returns Some(...) while forward progress is made (valid frame, CRC-failed
    /// frame, or SyncRecovery skip), and None when only trailing partial data
    /// remains or the buffer is drained.
    pub fn try_next(&mut self, get_message_info: &dyn Fn(u16) -> Option<MessageInfo>) -> Option<FrameMsgInfo> {
        self.next(get_message_info)
    }

    /// Compact the buffer if head is past half capacity, to avoid growing indefinitely.
    fn maybe_compact(&mut self) {
        if self.head >= self.capacity / 2 {
            self.buffer.drain(..self.head);
            self.head = 0;
        }
    }

    /// Drain `n` bytes from the logical front of the buffer.
    fn drain_head(&mut self, n: usize) {
        self.head = (self.head + n).min(self.buffer.len());
        self.maybe_compact();
    }

    /// When the buffer is full but parsing still cannot make a decision (e.g. a
    /// corrupted length field claims more bytes than the reader's capacity), the
    /// pending frame can never complete. Force a resync past the stuck prefix so
    /// the reader does not wedge permanently: drain to the next start-byte
    /// candidate after the head (at least one byte).
    fn forced_resync_if_full(&mut self) -> Option<FrameMsgInfo> {
        if self.buf().len() < self.capacity && !self.claims_oversize_frame() {
            return None;
        }
        let buf = self.buf();
        let drain = match self.config.header.header_type {
            HeaderType::None => 1,
            HeaderType::Tiny => {
                let sb = self.config.computed_start_byte1();
                buf[1..]
                    .iter()
                    .position(|&b| b == sb)
                    .map(|p| p + 1)
                    .unwrap_or(buf.len())
            }
            HeaderType::Basic => {
                let sb2 = get_basic_second_start_byte(self.config.payload.payload_type as u8);
                Self::scan_for_basic_start(&buf[1..], sb2)
                    .map(|p| p + 1)
                    .unwrap_or(buf.len())
            }
        }
        .max(1);

        self.diagnostics.cnt_sync_recoveries += 1;
        self.diagnostics.cnt_failed_bytes += drain as u32;
        self.partial_pending = false;
        self.drain_head(drain);

        let mut sync = FrameMsgInfo::invalid();
        sync.status = FrameMsgStatus::SyncRecovery;
        sync.frame_size = drain;
        Some(sync)
    }

    /// True when the header at the buffer head claims a frame that cannot fit in the reader's
    /// capacity (typically a corrupted length field). Only profiles with a length field carry
    /// such a claim. The caller resyncs immediately, as a byte-by-byte parser would, instead of
    /// waiting for the buffer to fill with good data behind the bogus header.
    fn claims_oversize_frame(&self) -> bool {
        let buf = self.buf();
        let cfg = &self.config;
        if !cfg.payload.has_length || buf.len() < cfg.header_size() {
            return false;
        }
        let mut off = cfg.header.num_start_bytes as usize;
        if cfg.payload.has_seq { off += 1; }
        if cfg.payload.has_sys_id { off += 1; }
        if cfg.payload.has_comp_id { off += 1; }
        let payload_len = if cfg.payload.length_bytes == 1 {
            buf[off] as usize
        } else {
            buf[off] as usize | ((buf[off + 1] as usize) << 8)
        };
        cfg.overhead() + payload_len > self.capacity
    }

    /// Increment cnt_len_errors when the frame at the buffer head carries a length
    /// field outside the [min_size, size] range for its message — matching the
    /// stream-mode counter semantics of the other language parsers.
    /// A8: mirrors the C++ / TS check — only errors on out-of-range lengths. A system
    /// message's (id 0) length is checked when it is parsed (cnt_system_rejected).
    fn record_len_error_if_any(&mut self, get_message_info: &dyn Fn(u16) -> Option<MessageInfo>) {
        if !self.starts_with_possible_frame() || !self.config.payload.has_length {
            return;
        }
        let buf = self.buf();
        let header_size = self.config.header_size();
        if buf.len() < header_size {
            return;
        }
        let mut len_offset = self.config.header.num_start_bytes as usize;
        if self.config.payload.has_seq {
            len_offset += 1;
        }
        if self.config.payload.has_sys_id {
            len_offset += 1;
        }
        if self.config.payload.has_comp_id {
            len_offset += 1;
        }
        let msg_len = if self.config.payload.length_bytes == 1 {
            buf[len_offset] as usize
        } else {
            (buf[len_offset] as usize) | ((buf[len_offset + 1] as usize) << 8)
        };
        let mut id_offset = len_offset + self.config.payload.length_bytes as usize;
        let mut full_msg_id: u16 = 0;
        if self.config.payload.has_pkg_id && buf.len() > id_offset {
            full_msg_id = (buf[id_offset] as u16) << 8;
            id_offset += 1;
        }
        if buf.len() > id_offset {
            full_msg_id |= buf[id_offset] as u16;
            if full_msg_id == system_frames::SYSTEM_MSG_ID {
                return;
            }
            if let Some(info) = get_message_info(full_msg_id) {
                if msg_len > info.size || msg_len < info.min_size {
                    self.diagnostics.cnt_len_errors += 1;
                }
            }
        }
    }

    /// Returns true if the buffer front starts with the expected start-byte sequence
    fn starts_with_possible_frame(&self) -> bool {
        let buf = self.buf();
        if buf.is_empty() {
            return false;
        }
        match self.config.header.header_type {
            HeaderType::None => true,
            HeaderType::Tiny => {
                buf[0] == get_tiny_start_byte(self.config.payload.payload_type as u8)
            }
            HeaderType::Basic => {
                buf.len() >= 2
                    && buf[0] == BASIC_START_BYTE
                    && buf[1] == get_basic_second_start_byte(self.config.payload.payload_type as u8)
            }
        }
    }

    /// Returns the number of bytes to drain to re-align the buffer to the next
    /// possible start-byte position (0 means "wait for more data"). Message id 0 is never
    /// looked up in `get_message_info` (a frame that reaches this point with id 0 is a
    /// rejected system message on a minimal profile, sized like an unknown id).
    fn bytes_to_drain_for_resync(&self, get_message_info: &dyn Fn(u16) -> Option<MessageInfo>) -> usize {
        let get_message_info = |id: u16| {
            if id == system_frames::SYSTEM_MSG_ID { None } else { get_message_info(id) }
        };
        let buf = self.buf();
        if buf.is_empty() {
            return 0;
        }
        match self.config.header.header_type {
            // A6: for None-header profiles, drain 1 on unknown msg_id instead of stalling
            HeaderType::None => {
                if buf.is_empty() {
                    return 0;
                }
                // The msg_id byte is the first byte
                let msg_id = buf[0] as u16;
                match get_message_info(msg_id) {
                    Some(info) => {
                        // Known msg_id — wait until full frame is present
                        let total = 1 + info.size; // header_size=1 (msg_id) for None+Minimal
                        if buf.len() < total { 0 } else { 1 } // resync past this bad frame
                    }
                    None => 1, // Unknown msg_id: drain to search for valid next frame
                }
            }
            HeaderType::Tiny => {
                let start_byte =
                    get_tiny_start_byte(self.config.payload.payload_type as u8);
                if self.starts_with_possible_frame() {
                    if self.config.payload.has_length {
                        let header_size = 1 + self.config.payload.header_size();
                        let footer_size = self.config.footer_size();
                        if buf.len() < header_size {
                            return 0; // Wait for more data
                        }
                        // A7: validate length against get_message_info before waiting
                        let len_offset = 1usize;
                        let msg_len = if self.config.payload.length_bytes == 1 {
                            buf[len_offset] as usize
                        } else {
                            (buf[len_offset] as usize) | ((buf[len_offset + 1] as usize) << 8)
                        };
                        // Peek at msg_id to validate length early
                        if buf.len() >= header_size {
                            let id_offset = 1 + self.config.payload.length_bytes as usize
                                + if self.config.payload.has_pkg_id { 1 } else { 0 };
                            if buf.len() > id_offset {
                                let mut full_id: u16 = 0;
                                let mut off = 1 + self.config.payload.length_bytes as usize;
                                if self.config.payload.has_pkg_id && buf.len() > off {
                                    full_id = (buf[off] as u16) << 8;
                                    off += 1;
                                }
                                if buf.len() > off {
                                    full_id |= buf[off] as u16;
                                    if let Some(info) = get_message_info(full_id) {
                                        // A7: corrupted length → resync immediately
                                        if msg_len > info.size || msg_len < info.min_size {
                                            let search_from = 1;
                                            return buf[search_from..].iter()
                                                .position(|&b| b == start_byte)
                                                .map(|p| search_from + p)
                                                .unwrap_or(buf.len());
                                        }
                                    }
                                }
                            }
                        }
                        if buf.len() < header_size + msg_len + footer_size {
                            return 0; // Wait for more data
                        }
                    } else {
                        // No length field: use get_message_info
                        let header_size = 1 + self.config.payload.header_size();
                        if buf.len() < header_size {
                            return 0;
                        }
                        let msg_id = buf[header_size - 1] as u16;
                        if let Some(info) = get_message_info(msg_id) {
                            let total = header_size + info.size + self.config.footer_size();
                            if buf.len() < total {
                                return 0;
                            }
                            // Full frame present but parse failed — fall through to drain
                        } else {
                            return 1; // Unknown msg_id
                        }
                    }
                }
                let search_from = if self.starts_with_possible_frame() { 1 } else { 0 };
                // D3: removed the dead `self.buffer.last() == Some(&start_byte)` arm;
                // position() already handles the last-byte case correctly.
                buf[search_from..].iter()
                    .position(|&b| b == start_byte)
                    .map(|p| search_from + p)
                    .unwrap_or(buf.len())
            }
            HeaderType::Basic => {
                let second_start =
                    get_basic_second_start_byte(self.config.payload.payload_type as u8);
                if self.starts_with_possible_frame() {
                    if self.config.payload.has_length {
                        let header_size = 2 + self.config.payload.header_size();
                        let footer_size = self.config.footer_size();
                        if buf.len() < header_size {
                            return 0;
                        }
                        let len_offset = 2usize;
                        let msg_len = if self.config.payload.length_bytes == 1 {
                            buf[len_offset] as usize
                        } else {
                            (buf[len_offset] as usize) | ((buf[len_offset + 1] as usize) << 8)
                        };
                        // A7: validate length against get_message_info
                        if buf.len() >= header_size {
                            let mut off = 2 + self.config.payload.length_bytes as usize;
                            if self.config.payload.has_pkg_id && buf.len() > off {
                                let pkg = (buf[off] as u16) << 8;
                                off += 1;
                                if buf.len() > off {
                                    let full_id = pkg | buf[off] as u16;
                                    if let Some(info) = get_message_info(full_id) {
                                        if msg_len > info.size || msg_len < info.min_size {
                                            return Self::scan_for_basic_start(&buf[1..], second_start)
                                                .map(|p| p + 1)
                                                .unwrap_or(buf.len());
                                        }
                                    }
                                }
                            } else if buf.len() > off {
                                let full_id = buf[off] as u16;
                                if let Some(info) = get_message_info(full_id) {
                                    if msg_len > info.size || msg_len < info.min_size {
                                        return Self::scan_for_basic_start(&buf[1..], second_start)
                                            .map(|p| p + 1)
                                            .unwrap_or(buf.len());
                                    }
                                }
                            }
                        }
                        if buf.len() < header_size + msg_len + footer_size {
                            return 0;
                        }
                    } else {
                        // D2: no-length Basic header — mirror Tiny logic with get_message_info
                        let header_size = 2 + self.config.payload.header_size();
                        if buf.len() < header_size {
                            return 0;
                        }
                        let msg_id = buf[header_size - 1] as u16;
                        if let Some(info) = get_message_info(msg_id) {
                            let total = header_size + info.size + self.config.footer_size();
                            if buf.len() < total {
                                return 0;
                            }
                            // Full frame present but parse failed — fall through to scan
                        } else {
                            // Unknown msg_id: scan for next start pair
                            return Self::scan_for_basic_start(&buf[1..], second_start)
                                .map(|p| p + 1)
                                .unwrap_or(buf.len());
                        }
                    }
                }
                let search_from = if self.starts_with_possible_frame() { 1 } else { 0 };
                Self::scan_for_basic_start(&buf[search_from..], second_start)
                    .map(|p| search_from + p)
                    .unwrap_or(buf.len())
            }
        }
    }

    fn scan_for_basic_start(buf: &[u8], second_start: u8) -> Option<usize> {
        for i in 0..buf.len().saturating_sub(1) {
            if buf[i] == BASIC_START_BYTE && buf[i + 1] == second_start {
                return Some(i);
            }
        }
        if buf.last() == Some(&BASIC_START_BYTE) {
            Some(buf.len().saturating_sub(1))
        } else {
            None
        }
    }

    /// Push a single byte and attempt to extract a complete frame.
    ///
    /// Unlike `next()`/`try_next()` (which fold "waiting for start" and
    /// "collecting" into `None` for drain-loop ergonomics), `push_byte()` always
    /// returns `Some(FrameMsgInfo)` with `status` reflecting the parser's current
    /// state (`WaitingForStart`, `Collecting`, `CrcFailure`, `SyncRecovery`, or a
    /// valid frame) and a diagnostics snapshot attached -- matching the
    /// `push_byte`/`pushByte` contract in the other six languages.
    pub fn push_byte(&mut self, byte: u8, get_message_info: &dyn Fn(u16) -> Option<MessageInfo>) -> Option<FrameMsgInfo> {
        // A byte that doesn't match start_byte1, pushed when nothing is
        // buffered yet, is "still waiting for a start byte" -- there isn't
        // enough information yet to justify a sync-recovery drain (nothing was
        // ever accumulated). This matches the other six languages' explicit
        // per-byte state machine, where the reader stays in "looking for
        // start" without penalty until a byte actually begins a candidate
        // frame. Once more bytes accumulate without resolving,
        // parse_with_status's normal resync logic (below) takes over as before.
        let fresh_start = self.buf().is_empty();
        let mismatched_start = self.config.header.num_start_bytes >= 1
            && byte != self.config.computed_start_byte1();
        self.add_data(&[byte]);
        if fresh_start && mismatched_start {
            let mut r = FrameMsgInfo::invalid();
            r.status = FrameMsgStatus::WaitingForStart;
            r.diagnostics = Some(self.diagnostics);
            return Some(r);
        }
        let result = self.parse_with_status(get_message_info);
        if result.valid && result.is_system && !self.deliver_system_frames {
            let mut r = FrameMsgInfo::invalid();
            r.status = FrameMsgStatus::WaitingForStart;
            r.diagnostics = Some(self.diagnostics);
            return Some(r);
        }
        Some(result)
    }

    /// Get the next complete frame, or None if not enough data yet.
    /// Automatically re-synchronizes past noise or partial frames.
    /// System messages are returned (`is_system`) only after `set_deliver_system_frames(true)`;
    /// otherwise they are counted (`cnt_system_frames`) and skipped.
    pub fn next(&mut self, get_message_info: &dyn Fn(u16) -> Option<MessageInfo>) -> Option<FrameMsgInfo> {
        loop {
            let result = self.parse_with_status(get_message_info);
            if result.valid && result.is_system && !self.deliver_system_frames {
                continue;
            }
            return if result.valid || result.frame_size > 0 || result.status == FrameMsgStatus::SyncRecovery {
                Some(result)
            } else {
                None
            };
        }
    }

    /// Core parse step shared by `next()` and `push_byte()`. Always returns a
    /// `FrameMsgInfo` reflecting the current status with a diagnostics snapshot
    /// attached; `next()`/`try_next()` filter `WaitingForStart`/`Collecting` down
    /// to `None` to preserve the drain-loop contract (see their doc comments),
    /// while `push_byte()` returns it directly.
    fn parse_with_status(&mut self, get_message_info: &dyn Fn(u16) -> Option<MessageInfo>) -> FrameMsgInfo {
        if self.buf().is_empty() {
            self.partial_pending = false;
            let mut r = FrameMsgInfo::invalid();
            r.status = FrameMsgStatus::WaitingForStart;
            r.diagnostics = Some(self.diagnostics);
            return r;
        }

        let mut result = if self.config.payload.has_crc {
            parse_with_crc(&self.config, self.buf(), get_message_info)
        } else {
            parse_minimal(&self.config, self.buf(), get_message_info)
        };

        if result.valid {
            let frame_size = result.frame_size;
            self.diagnostics.cnt_valid_frames += 1;
            if result.is_system {
                self.diagnostics.cnt_system_frames += 1;
            }

            // Check for sequence gap on profiles that carry a sequence number. System
            // messages share the sequence space of application frames.
            if self.config.payload.has_seq {
                let seq = self.buf()[self.config.header.num_start_bytes as usize];
                if let Some(last) = self.last_seq {
                    if seq != last.wrapping_add(1) {
                        self.diagnostics.cnt_seq_gaps += 1;
                    }
                }
                self.last_seq = Some(seq);
            }

            self.record_len_error_if_any(get_message_info);
            self.partial_pending = false;
            self.drain_head(frame_size);
            result.diagnostics = Some(self.diagnostics);
            return result;
        }

        // Complete-but-invalid frame (a CRC failure, or a rejected system message: unknown
        // SYS_MSG_ID or a length outside its limits): surface it and advance past it.
        if result.frame_size > 0 {
            if result.is_system && result.status == FrameMsgStatus::SyncRecovery {
                self.diagnostics.cnt_system_rejected += 1;
            } else if self.config.payload.has_crc {
                self.diagnostics.cnt_crc_failures += 1;
            }
            self.diagnostics.cnt_failed_bytes += result.frame_size as u32;
            self.diagnostics.cnt_sync_recoveries += 1;
            self.record_len_error_if_any(get_message_info);
            self.partial_pending = false;
            self.drain_head(result.frame_size);
            result.diagnostics = Some(self.diagnostics);
            return result;
        }

        if result.status == FrameMsgStatus::Collecting {
            // A frame whose claimed size exceeds the reader capacity can never
            // complete — resync past the stuck prefix instead of wedging.
            if let Some(mut sync) = self.forced_resync_if_full() {
                sync.diagnostics = Some(self.diagnostics);
                return sync;
            }
            self.partial_pending = true;
            result.diagnostics = Some(self.diagnostics);
            return result;
        }

        // Not a frame start, or an unknown message id (a system message with an unknown
        // SYS_MSG_ID on a minimal profile is counted as rejected, then resynced like any).
        let bytes_to_drain = self.bytes_to_drain_for_resync(get_message_info);
        if bytes_to_drain > 0 && result.is_system {
            self.diagnostics.cnt_system_rejected += 1;
        }
        if bytes_to_drain == 0 {
            if let Some(mut sync) = self.forced_resync_if_full() {
                sync.diagnostics = Some(self.diagnostics);
                return sync;
            }
            self.partial_pending = true;
            result.diagnostics = Some(self.diagnostics);
            return result;
        }

        // Record diagnostics before draining
        self.record_len_error_if_any(get_message_info);

        self.diagnostics.cnt_failed_bytes += bytes_to_drain as u32;
        self.diagnostics.cnt_sync_recoveries += 1;
        self.partial_pending = false;
        self.drain_head(bytes_to_drain);

        let mut sync = FrameMsgInfo::invalid();
        sync.status = FrameMsgStatus::SyncRecovery;
        sync.frame_size = bytes_to_drain;
        sync.diagnostics = Some(self.diagnostics);
        sync
    }
}

// =============================================================================
// Profile-specific type aliases
// =============================================================================

/// Create a standard profile writer
pub fn new_standard_writer(capacity: usize) -> BufferWriter {
    BufferWriter::new(PROFILE_STANDARD_CONFIG, capacity)
}

/// Create a sensor profile writer
pub fn new_sensor_writer(capacity: usize) -> BufferWriter {
    BufferWriter::new(PROFILE_SENSOR_CONFIG, capacity)
}

/// Create an IPC profile writer
pub fn new_ipc_writer(capacity: usize) -> BufferWriter {
    BufferWriter::new(PROFILE_IPC_CONFIG, capacity)
}

/// Create a bulk profile writer
pub fn new_bulk_writer(capacity: usize) -> BufferWriter {
    BufferWriter::new(PROFILE_BULK_CONFIG, capacity)
}

/// Create a network profile writer
pub fn new_network_writer(capacity: usize) -> BufferWriter {
    BufferWriter::new(PROFILE_NETWORK_CONFIG, capacity)
}

/// Create a standard profile accumulating reader
pub fn new_standard_reader(capacity: usize) -> AccumulatingReader {
    AccumulatingReader::new(PROFILE_STANDARD_CONFIG, capacity)
}

/// Create a sensor profile accumulating reader
pub fn new_sensor_reader(capacity: usize) -> AccumulatingReader {
    AccumulatingReader::new(PROFILE_SENSOR_CONFIG, capacity)
}

/// Create an IPC profile accumulating reader
pub fn new_ipc_reader(capacity: usize) -> AccumulatingReader {
    AccumulatingReader::new(PROFILE_IPC_CONFIG, capacity)
}

/// Create a bulk profile accumulating reader
pub fn new_bulk_reader(capacity: usize) -> AccumulatingReader {
    AccumulatingReader::new(PROFILE_BULK_CONFIG, capacity)
}

/// Create a network profile accumulating reader
pub fn new_network_reader(capacity: usize) -> AccumulatingReader {
    AccumulatingReader::new(PROFILE_NETWORK_CONFIG, capacity)
}
