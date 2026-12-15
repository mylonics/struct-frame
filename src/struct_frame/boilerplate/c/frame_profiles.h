/* Frame Profiles - Pre-defined Header + Payload combinations (C) */
/* 
 * This file provides ready-to-use encode/parse functions for frame format profiles.
 * It builds on the generic frame encoding/parsing infrastructure, composing
 * header configurations with payload configurations.
 *
 * Standard Profiles:
 * - Profile Standard: Basic + Default (General serial/UART)
 * - Profile Sensor: Tiny + Minimal (Low-bandwidth sensors)
 * - Profile IPC: None + Minimal (Trusted inter-process communication)
 * - Profile Bulk: Basic + Extended (Large data transfers with package namespacing)
 * - Profile Network: Basic + ExtendedMultiSystemStream (Multi-system networked communication)
 */

#pragma once

#include "frame_base.h"
#include "frame_headers.h"
#include "payload_types.h"

/* System messages (struct-frame's own heartbeat, ping, link tests, RPC) are ordinary frames
 * of the active profile with message id 0 (package 0 on profiles with a package byte):
 *   <profile header, MSG_ID = 0> [SYS_MSG_ID] fixed fields [tail] <profile CRC, if any>
 * The length field counts 1 + fixed + tail; the CRC mixes in the system message's magic
 * bytes; SEQ/SYS/COMP are the profile's own header fields. Without a length field there is
 * no tail and the frame is sized from SYS_MSG_ID. Define SF_DISABLE_SYSTEM_FRAMES to compile
 * the support out: id 0 is then an ordinary (unknown) application message id. */
#ifndef SF_DISABLE_SYSTEM_FRAMES
#include "sf_system_info.h"
#endif

/*===========================================================================
 * Profile Configuration - Composed from Header + Payload configs
 *===========================================================================*/

/**
 * Profile configuration - combines header type with payload type
 * Derived fields are computed from the component configs.
 */
typedef struct profile_config {
    header_config_t header;
    payload_config_t payload;
} profile_config_t;

/* Helper to calculate total header size (start bytes + payload header fields) */
static inline uint8_t profile_header_size(const profile_config_t* config) {
    return config->header.num_start_bytes + payload_config_header_size(&config->payload);
}

/* Helper to calculate footer size */
static inline uint8_t profile_footer_size(const profile_config_t* config) {
    return payload_config_footer_size(&config->payload);
}

/* Helper to calculate total overhead */
static inline uint8_t profile_overhead(const profile_config_t* config) {
    return profile_header_size(config) + profile_footer_size(config);
}

/* First start byte of a profile (a Tiny header's only byte carries the payload type). */
static inline uint8_t profile_start_byte1(const profile_config_t* config) {
    if (config->header.encodes_payload_type && config->header.num_start_bytes == 1) {
        return get_tiny_start_byte((uint8_t)config->payload.payload_type);
    }
    return config->header.start_byte1;
}

/* Second start byte of a profile (a Basic header's second byte carries the payload type). */
static inline uint8_t profile_start_byte2(const profile_config_t* config) {
    if (config->header.encodes_payload_type && config->header.num_start_bytes == 2) {
        return get_basic_second_start_byte((uint8_t)config->payload.payload_type);
    }
    return config->header.start_byte2;
}

/* True when the complete header at the start of frame has message id 0 (package 0): the
 * frame is a system-message candidate. Always false with SF_DISABLE_SYSTEM_FRAMES. */
static inline bool _sf_is_system_candidate(const profile_config_t* config, const uint8_t* frame) {
#ifndef SF_DISABLE_SYSTEM_FRAMES
    size_t hs = profile_header_size(config);
    if (config->payload.has_pkg_id) {
        return frame[hs - 2] == 0 && frame[hs - 1] == SF_SYSTEM_MSG_ID;
    }
    return frame[hs - 1] == SF_SYSTEM_MSG_ID;
#else
    (void)config;
    (void)frame;
    return false;
#endif
}

#ifndef SF_DISABLE_SYSTEM_FRAMES
/* Info of system message sys_msg_id when size bytes (fixed fields plus tail) fit it; false for
 * an unknown id or a length outside the message's limits. */
static inline bool _sf_system_message_info(uint8_t sys_msg_id, size_t size, message_info_t* info) {
    return sf_system_frame_message_info(sys_msg_id, info) && size >= info->min_size &&
           size <= info->size;
}
#endif

/*===========================================================================
 * Pre-defined Profile Configurations
 *===========================================================================*/

/* Profile Standard: Basic + Default */
static const profile_config_t PROFILE_STANDARD_CONFIG = {
    .header = HEADER_BASIC_CONFIG_INIT,
    .payload = PAYLOAD_DEFAULT_CONFIG_INIT
};

/* Profile Sensor: Tiny + Minimal */
static const profile_config_t PROFILE_SENSOR_CONFIG = {
    .header = HEADER_TINY_CONFIG_INIT,
    .payload = PAYLOAD_MINIMAL_CONFIG_INIT
};

/* Profile IPC: None + Minimal */
static const profile_config_t PROFILE_IPC_CONFIG = {
    .header = HEADER_NONE_CONFIG_INIT,
    .payload = PAYLOAD_MINIMAL_CONFIG_INIT
};

/* Profile Bulk: Basic + Extended */
static const profile_config_t PROFILE_BULK_CONFIG = {
    .header = HEADER_BASIC_CONFIG_INIT,
    .payload = PAYLOAD_EXTENDED_CONFIG_INIT
};

/* Profile Network: Basic + ExtendedMultiSystemStream */
static const profile_config_t PROFILE_NETWORK_CONFIG = {
    .header = HEADER_BASIC_CONFIG_INIT,
    .payload = PAYLOAD_EXTENDED_MULTI_SYSTEM_STREAM_CONFIG_INIT
};

/*===========================================================================
 * Generic Encode/Parse Functions
 *===========================================================================*/

/**
 * Generic encode function for frames with CRC (Default, Extended, etc.)
 * Uses the profile configuration to encode any supported frame type.
 */
/**
 * Encode a frame with CRC, extension-aware variant. base_size is the size of
 * the message's non-extension portion (use payload_size when the message
 * has no extensions). The CRC is computed via
 * frame_fletcher_checksum_with_magic_ext, which mixes base bytes, the magic
 * pair, then the extension bytes — so legacy messages (base_size ==
 * payload_size) produce byte-identical wire output to the pre-extension
 * format.
 */
static inline size_t profile_encode_with_crc_ext(
    const profile_config_t* config,
    uint8_t* buffer, size_t buffer_size,
    uint8_t seq, uint8_t sys_id, uint8_t comp_id,
    uint8_t pkg_id, uint16_t msg_id,
    const uint8_t* payload_data, size_t payload_size,
    size_t base_size,
    uint8_t magic1, uint8_t magic2) {
    
    uint8_t header_size = profile_header_size(config);
    uint8_t footer_size = profile_footer_size(config);
    /* The wire carries a 1-byte message id. Profiles with a package-id byte take the
     * high byte of a package-qualified id from pkg_id (the caller passes the low byte
     * as msg_id, or the full id, which is narrowed here). Profiles without one cannot
     * represent a larger id: refuse rather than truncate. */
    if (!config->payload.has_pkg_id && msg_id > 0xFF) {
        return 0;
    }

    size_t overhead = header_size + footer_size;
    size_t total_size = overhead + payload_size;
    size_t max_payload = (config->payload.length_bytes == 1) ? 255 : 65535;
    
    if (buffer_size < total_size || payload_size > max_payload) {
        return 0;
    }
    
    size_t idx = 0;
    
    /* Write start bytes (the payload type is folded in for Tiny/Basic headers) */
    if (config->header.num_start_bytes >= 1) {
        buffer[idx++] = profile_start_byte1(config);
    }
    if (config->header.num_start_bytes >= 2) {
        buffer[idx++] = profile_start_byte2(config);
    }
    
    size_t crc_start = idx;  /* CRC calculation starts after start bytes */
    
    /* Write optional fields before length */
    if (config->payload.has_seq) {
        buffer[idx++] = seq;
    }
    if (config->payload.has_sys_id) {
        buffer[idx++] = sys_id;
    }
    if (config->payload.has_comp_id) {
        buffer[idx++] = comp_id;
    }
    
    /* Write length field */
    if (config->payload.has_length) {
        if (config->payload.length_bytes == 1) {
            buffer[idx++] = (uint8_t)(payload_size & 0xFF);
        } else {
            buffer[idx++] = (uint8_t)(payload_size & 0xFF);
            buffer[idx++] = (uint8_t)((payload_size >> 8) & 0xFF);
        }
    }
    
    /* Write package ID if present */
    if (config->payload.has_pkg_id) {
        buffer[idx++] = pkg_id;
    }
    
    /* Write message ID (low byte; the high byte is the package id above) */
    buffer[idx++] = (uint8_t)(msg_id & 0xFF);

    /* Write payload (already in place when it was serialized into
     * buffer_writer_payload_slot) */
    if (payload_size > 0 && payload_data != NULL) {
        if (payload_data != buffer + idx) {
            memcpy(buffer + idx, payload_data, payload_size);
        }
        idx += payload_size;
    }

    /* Calculate and write CRC */
    if (config->payload.has_crc) {
        size_t crc_len = idx - crc_start;
        /* effective_base is the offset within the CRC input at which the
         * payload's extension portion begins. The base portion includes the
         * pre-payload overhead (seq/sys_id/comp_id/length/pkg_id/msg_id) plus
         * the message's non-extension fields. For profiles without a length
         * field, extension bytes cannot be truncated on receive, so the
         * post-magic mix collapses into the pre-magic mix (silent fallback).
         */
        size_t effective_base = crc_len;
        if (config->payload.has_length && base_size <= payload_size) {
            effective_base = (crc_len - payload_size) + base_size;
        }
        frame_checksum_t ck = frame_fletcher_checksum_with_magic_ext(
            buffer + crc_start, effective_base, crc_len, magic1, magic2);
        buffer[idx++] = ck.byte1;
        buffer[idx++] = ck.byte2;
    }
    
    return idx;
}

/**
 * Backwards-compatible wrapper: no extension support (base_size == payload_size).
 * Existing code may continue to call this; for messages without
 * `option extensions_start = N;` the result is byte-identical to the
 * extension-aware variant.
 */
static inline size_t profile_encode_with_crc(
    const profile_config_t* config,
    uint8_t* buffer, size_t buffer_size,
    uint8_t seq, uint8_t sys_id, uint8_t comp_id,
    uint8_t pkg_id, uint16_t msg_id,
    const uint8_t* payload_data, size_t payload_size,
    uint8_t magic1, uint8_t magic2) {
    return profile_encode_with_crc_ext(
        config, buffer, buffer_size,
        seq, sys_id, comp_id, pkg_id, msg_id,
        payload_data, payload_size, payload_size,
        magic1, magic2);
}

/**
 * Generic encode function for minimal frames (no length, no CRC)
 */
static inline size_t profile_encode_minimal(
    const profile_config_t* config,
    uint8_t* buffer, size_t buffer_size,
    uint16_t msg_id,
    const uint8_t* payload_data, size_t payload_size) {
    
    /* The wire carries a 1-byte message id (the package id travels separately).
     * Refuse to truncate: a larger id means the caller picked the wrong profile. */
    if (msg_id > 0xFF) {
        return 0;
    }

    uint8_t header_size = profile_header_size(config);
    size_t total_size = header_size + payload_size;
    
    if (buffer_size < total_size) {
        return 0;
    }
    
    size_t idx = 0;
    
    /* Write start bytes */
    if (config->header.num_start_bytes >= 1) {
        /* First/only start byte may encode payload type for tiny headers */
        if (config->header.header_type == HEADER_TINY && config->header.encodes_payload_type) {
            buffer[idx++] = get_tiny_start_byte((uint8_t)config->payload.payload_type);
        } else {
            buffer[idx++] = config->header.start_byte1;
        }
    }
    if (config->header.num_start_bytes >= 2) {
        buffer[idx++] = config->header.start_byte2;
    }
    
    /* Write message ID */
    buffer[idx++] = (uint8_t)msg_id;
    
    /* Write payload (already in place when it was serialized into
     * buffer_writer_payload_slot) */
    if (payload_size > 0 && payload_data != NULL) {
        if (payload_data != buffer + idx) {
            memcpy(buffer + idx, payload_data, payload_size);
        }
        idx += payload_size;
    }
    
    return idx;
}

/**
 * Generic parse function for frames with CRC
 */
static inline frame_msg_info_t profile_parse_with_crc(
    const profile_config_t* config,
    const uint8_t* buffer, size_t length,
    bool (*get_message_info_func)(uint16_t, message_info_t*)) {
    
    frame_msg_info_t result = frame_msg_info_empty();
    uint8_t header_size = profile_header_size(config);
    uint8_t footer_size = profile_footer_size(config);
    size_t overhead = header_size + footer_size;
    
    if (length < overhead) {
        return result;
    }
    
    /* Verify start bytes (the payload type is folded in for Tiny/Basic headers) */
    size_t idx = 0;
    if (config->header.num_start_bytes >= 1 && buffer[idx++] != profile_start_byte1(config)) {
        result.status = FRAME_MSG_STATUS_WAITING_FOR_START;
        return result;
    }
    if (config->header.num_start_bytes >= 2 && buffer[idx++] != profile_start_byte2(config)) {
        result.status = FRAME_MSG_STATUS_WAITING_FOR_START;
        return result;
    }

    size_t crc_start = idx;

    /* Optional fields before length */
    if (config->payload.has_seq) result.sequence = buffer[idx++];
    if (config->payload.has_sys_id) result.system_id = buffer[idx++];
    if (config->payload.has_comp_id) result.component_id = buffer[idx++];

    /* Read length field */
    size_t msg_len = 0;
    if (config->payload.has_length) {
        if (config->payload.length_bytes == 1) {
            msg_len = buffer[idx++];
        } else {
            msg_len = buffer[idx] | ((size_t)buffer[idx + 1] << 8);
            idx += 2;
        }
    }

    /* Read message ID (16-bit: high byte is pkg_id when has_pkg_id, low byte is msg_id) */
    uint16_t msg_id = 0;
    if (config->payload.has_pkg_id) {
        result.package_id = buffer[idx];
        msg_id = (uint16_t)(buffer[idx++] << 8);  /* pkg_id (high byte) */
    }
    msg_id |= buffer[idx++];  /* msg_id (low byte) */

    /* Verify total size */
    size_t total_size = overhead + msg_len;
    if (length < total_size) {
        result.status = FRAME_MSG_STATUS_COLLECTING;
        return result;
    }

#ifndef SF_DISABLE_SYSTEM_FRAMES
    /* Message id 0 (package 0) carries a system message: the first payload byte is its
     * SYS_MSG_ID, which selects the magic bytes and the allowed length. */
    message_info_t sys_info;
    bool is_system = false;
    if (msg_id == SF_SYSTEM_MSG_ID) {
        if (msg_len < 1 || !_sf_system_message_info(buffer[header_size], msg_len - 1, &sys_info)) {
            /* Rejected: dropped whole (the length field keeps the framing aligned). */
            result.is_system = true;
            result.msg_len = msg_len;
            result.frame_size = total_size;
            result.status = FRAME_MSG_STATUS_SYNC_RECOVERY;
            return result;
        }
        is_system = true;
    }
#endif

    /* Verify CRC */
    if (config->payload.has_crc) {
        size_t crc_len = total_size - crc_start - footer_size;

        /* Get magic numbers and base size for this message type */
        uint8_t magic1 = 0, magic2 = 0;
        size_t base_size = 0;
        bool have_info = false;
#ifndef SF_DISABLE_SYSTEM_FRAMES
        if (is_system) {
            /* Never extension-split: the whole payload is the base. */
            magic1 = sys_info.magic1;
            magic2 = sys_info.magic2;
        } else
#endif
        if (get_message_info_func) {
            message_info_t info;
            if (get_message_info_func(msg_id, &info)) {
                magic1 = info.magic1;
                magic2 = info.magic2;
                base_size = info.base_size;
                have_info = true;
            }
        }

        /* effective_base mirrors the encoder logic: split the CRC input at
         * the offset where extension payload bytes begin. For non-length
         * profiles, base_size equals total payload size so the split is a
         * no-op and the result is identical to the pre-extension format.
         */
        size_t effective_base = crc_len;
        if (have_info && config->payload.has_length && base_size <= msg_len) {
            effective_base = (crc_len - msg_len) + base_size;
        }
        frame_checksum_t ck = frame_fletcher_checksum_with_magic_ext(
            buffer + crc_start, effective_base, crc_len, magic1, magic2);
        if (ck.byte1 != buffer[total_size - 2] || ck.byte2 != buffer[total_size - 1]) {
            result.frame_size = total_size;
            result.status = FRAME_MSG_STATUS_CRC_FAILURE;
            return result;
        }
    }

    /* Extract message data (a system message's starts after its SYS_MSG_ID byte) */
    size_t data_start = header_size;
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if (is_system) {
        result.is_system = true;
        msg_id = buffer[data_start];
        data_start++;
        msg_len--;
    }
#endif

    result.valid = true;
    result.msg_id = msg_id;
    result.msg_len = msg_len;
    result.msg_data = _sf_mutable_view(buffer + data_start);
    result.frame_size = total_size;

    return result;
}

/**
 * Generic parse function for minimal frames (requires get_message_info callback)
 */
static inline frame_msg_info_t profile_parse_minimal(
    const profile_config_t* config,
    const uint8_t* buffer, size_t length,
    bool (*get_message_info)(uint16_t msg_id, message_info_t* info)) {
    
    frame_msg_info_t result = frame_msg_info_empty();
    uint8_t header_size = profile_header_size(config);
    
    if (length < header_size) {
        return result;
    }
    
    /* Verify start bytes */
    size_t idx = 0;
    if (config->header.num_start_bytes >= 1) {
        uint8_t expected_start1 = config->header.start_byte1;
        if (config->header.header_type == HEADER_TINY && config->header.encodes_payload_type) {
            expected_start1 = get_tiny_start_byte((uint8_t)config->payload.payload_type);
        }
        if (buffer[idx++] != expected_start1) {
            result.status = FRAME_MSG_STATUS_WAITING_FOR_START;
            return result;
        }
    }
    if (config->header.num_start_bytes >= 2 && buffer[idx++] != config->header.start_byte2) {
        result.status = FRAME_MSG_STATUS_WAITING_FOR_START;
        return result;
    }

    /* Read message ID */
    uint8_t msg_id = buffer[idx];
    size_t data_start = header_size;

    size_t msg_len = 0;
    message_info_t info;
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if (msg_id == SF_SYSTEM_MSG_ID) {
        /* A system message: the next byte is its SYS_MSG_ID, which gives the size. Without
         * a length field there is no tail: the payload is exactly the fixed fields. */
        if (length < data_start + 1) {
            result.status = FRAME_MSG_STATUS_COLLECTING;
            return result;
        }
        result.is_system = true;
        msg_id = buffer[data_start];
        if (!sf_system_frame_message_info(msg_id, &info)) {
            result.status = FRAME_MSG_STATUS_WAITING_FOR_START;
            return result;
        }
        msg_len = info.min_size;
        data_start++;
    } else
#endif
    {
        /* Get message length from callback. An unknown msg_id means this position is not a
         * frame start: report WAITING_FOR_START so readers resync. */
        if (!get_message_info || !get_message_info(msg_id, &info)) {
            result.status = FRAME_MSG_STATUS_WAITING_FOR_START;
            return result;
        }
        msg_len = info.size;
    }

    size_t total_size = data_start + msg_len;
    if (length < total_size) {
        result.status = FRAME_MSG_STATUS_COLLECTING;
        return result;
    }

    result.valid = true;
    result.msg_id = msg_id;
    result.msg_len = msg_len;
    result.msg_data = _sf_mutable_view(buffer + data_start);
    result.frame_size = total_size;

    return result;
}

/*===========================================================================
 * Config-dispatched entry points — match Python/TS/C# single-function API
 *===========================================================================*/

/**
 * Encode a frame using the profile config.
 * Dispatches to profile_encode_with_crc_ext or profile_encode_minimal based on
 * config->payload.has_crc. Matches the Python encode_message() / TS encodeMessage()
 * / C# FrameEncoder.Encode() calling convention.
 */
static inline size_t profile_encode_message(
    const profile_config_t* config,
    uint8_t* buffer, size_t buffer_size,
    uint8_t seq, uint8_t sys_id, uint8_t comp_id, uint8_t pkg_id,
    uint16_t msg_id, const uint8_t* payload_data, size_t payload_size,
    size_t base_size, uint8_t magic1, uint8_t magic2)
{
    if (config->payload.has_crc) {
        return profile_encode_with_crc_ext(config, buffer, buffer_size,
            seq, sys_id, comp_id, pkg_id, msg_id,
            payload_data, payload_size, base_size, magic1, magic2);
    } else {
        return profile_encode_minimal(config, buffer, buffer_size, msg_id, payload_data, payload_size);
    }
}

/**
 * Parse one frame from a buffer using the profile config.
 * Dispatches to profile_parse_with_crc or profile_parse_minimal based on
 * config->payload.has_crc. Matches the Python / TS / C# single parse entry point.
 */
static inline frame_msg_info_t profile_parse(
    const profile_config_t* config,
    const uint8_t* buffer, size_t length,
    bool (*get_message_info_func)(uint16_t msg_id, message_info_t* info))
{
    if (config->payload.has_crc || config->payload.has_length) {
        return profile_parse_with_crc(config, buffer, length, get_message_info_func);
    } else {
        return profile_parse_minimal(config, buffer, length, get_message_info_func);
    }
}

/*===========================================================================
 * System messages - encode, and helpers shared by the readers
 *===========================================================================*/

#ifndef SF_DISABLE_SYSTEM_FRAMES
/* Largest tail config can carry after system message sys_msg_id: 0 when the message takes no
 * tail or the profile has no length field, else min(SF_SYSTEM_FRAME_MAX_TAIL, room left in
 * the length field after the SYS_MSG_ID byte and the fixed fields). */
static inline size_t profile_system_tail_limit(const profile_config_t* config, uint8_t sys_msg_id) {
    message_info_t info;
    if (!sf_system_frame_message_info(sys_msg_id, &info) || info.size == info.min_size ||
        !config->payload.has_length) {
        return 0;
    }
    size_t max_payload = (config->payload.length_bytes == 1) ? 255 : 65535;
    if (max_payload < 1 + info.min_size) return 0;
    size_t room = max_payload - 1 - info.min_size;
    size_t max_tail = info.size - info.min_size;
    return room < max_tail ? room : max_tail;
}

/**
 * Encode system message sys_msg_id, with its serialized fixed fields and an optional raw tail
 * (Ping, Pong, LinkTestData, RpcRequest, RpcResponse), as an id-0 frame of config:
 * payload [SYS_MSG_ID] fixed tail, package 0, the message's magic bytes, no extension split.
 * fixed and tail may already sit in buffer (fixed at buffer + profile_header_size(config) + 1,
 * the tail right after it).
 * Returns the frame size, or 0 when the message is unknown, fixed_size is not its fixed size,
 * the tail is not allowed or longer than profile_system_tail_limit(), or the buffer is too
 * small.
 */
static inline size_t profile_encode_system_frame(
    const profile_config_t* config,
    uint8_t* buffer, size_t buffer_size,
    uint8_t seq, uint8_t sys_id, uint8_t comp_id,
    uint8_t sys_msg_id,
    const uint8_t* fixed, size_t fixed_size,
    const uint8_t* tail, size_t tail_size)
{
    message_info_t info;
    if (!sf_system_frame_message_info(sys_msg_id, &info) || fixed_size != info.min_size) {
        return 0;
    }
    if (tail_size > profile_system_tail_limit(config, sys_msg_id)) {
        return 0;
    }
    size_t header_size = profile_header_size(config);
    size_t payload_size = 1 + fixed_size + tail_size;
    if (buffer_size < header_size + payload_size + profile_footer_size(config)) {
        return 0;
    }
    uint8_t* slot = buffer + header_size;
    if (tail_size > 0 && tail != slot + 1 + fixed_size) memmove(slot + 1 + fixed_size, tail, tail_size);
    if (fixed_size > 0 && fixed != slot + 1) memmove(slot + 1, fixed, fixed_size);
    slot[0] = sys_msg_id;
    if (config->payload.has_crc || config->payload.has_length) {
        return profile_encode_with_crc_ext(config, buffer, buffer_size, seq, sys_id, comp_id, 0,
                                           SF_SYSTEM_MSG_ID, slot, payload_size, payload_size,
                                           info.magic1, info.magic2);
    }
    return profile_encode_minimal(config, buffer, buffer_size, SF_SYSTEM_MSG_ID, slot, payload_size);
}

/* The tail of a valid system message (the bytes after the message's fixed fields). */
static inline const uint8_t* sf_system_frame_tail(const frame_msg_info_t* frame, size_t* tail_size) {
    message_info_t info;
    *tail_size = 0;
    if (!frame->valid || !frame->is_system || !sf_system_frame_message_info(frame->msg_id, &info) ||
        frame->msg_len < info.min_size) {
        return NULL;
    }
    *tail_size = frame->msg_len - info.min_size;
    return frame->msg_data + info.min_size;
}
#endif /* SF_DISABLE_SYSTEM_FRAMES */

/* Index of the next byte in buf[begin, end) equal to the start byte sb1, or end when there is
 * none. */
static inline size_t _sf_find_start(const uint8_t* buf, size_t begin, size_t end, uint8_t sb1) {
    if (begin >= end) return end;
    const void* p = memchr(buf + begin, (int)sb1, end - begin);
    return p ? (size_t)((const uint8_t*)p - buf) : end;
}

/*===========================================================================
 * BufferReader - Iterate through multiple frames in a buffer
 *===========================================================================*/

typedef struct buffer_reader {
    const profile_config_t* config;
    const uint8_t* buffer;
    size_t size;
    size_t offset;
    bool (*get_message_info)(uint16_t msg_id, message_info_t* info);
    /* System messages (id-0 frames): skipped unless deliver_system_frames (see
     * buffer_reader_set_deliver_system_frames). */
    bool deliver_system_frames;
} buffer_reader_t;

static inline void buffer_reader_init(
    buffer_reader_t* reader,
    const profile_config_t* config,
    const uint8_t* buffer,
    size_t size,
    bool (*get_message_info)(uint16_t msg_id, message_info_t* info))
{
    reader->config = config;
    reader->buffer = buffer;
    reader->size = size;
    reader->offset = 0;
    reader->get_message_info = get_message_info;
    reader->deliver_system_frames = false;
}

/* Return system messages (is_system) from buffer_reader_next() instead of skipping them. */
static inline void buffer_reader_set_deliver_system_frames(buffer_reader_t* reader, bool deliver) {
    reader->deliver_system_frames = deliver;
}

static inline frame_msg_info_t _buffer_reader_next_frame(buffer_reader_t* reader)
{
    frame_msg_info_t result = frame_msg_info_empty();

    if (reader->offset >= reader->size) {
        return result;
    }

    const uint8_t* remaining = reader->buffer + reader->offset;
    size_t remaining_size = reader->size - reader->offset;

    /* Minimal profiles parse even without a message-info callback: system messages are
     * sized from their SYS_MSG_ID, application ids are then unknown (resync). */
    result = profile_parse(reader->config, remaining, remaining_size, reader->get_message_info);

    if (result.frame_size > 0) {
        /* Advance past complete frames — valid, CRC-failed or rejected system messages */
        reader->offset += result.frame_size;
    } else if (result.status == FRAME_MSG_STATUS_WAITING_FOR_START) {
        /* Head byte is not a valid start — scan forward to next start byte,
         * reporting a SyncRecovery event so try_next() keeps advancing. */
        size_t old_offset = reader->offset;
        if (reader->config->header.num_start_bytes >= 1) {
            reader->offset = _sf_find_start(reader->buffer, reader->offset + 1, reader->size,
                                            profile_start_byte1(reader->config));
        } else {
            /* No start bytes (e.g. IPC profile): advance one byte and retry so a
             * single unknown msg_id doesn't discard the rest of the buffer. */
            reader->offset += 1;
        }
        result.status = FRAME_MSG_STATUS_SYNC_RECOVERY;
        result.frame_size = reader->offset - old_offset;
    }
    /* COLLECTING: leave offset unchanged — frame is incomplete (normal end-of-buffer) */

    return result;
}

/* Parse the next frame. System messages are returned (is_system) only with
 * buffer_reader_set_deliver_system_frames(reader, true); otherwise they are skipped. Complete
 * but invalid frames (CRC failures, rejected system messages) are returned with frame_size
 * set and skipped whole. */
static inline frame_msg_info_t buffer_reader_next(buffer_reader_t* reader)
{
    for (;;) {
        frame_msg_info_t result = _buffer_reader_next_frame(reader);
        if (result.valid && result.is_system && !reader->deliver_system_frames) continue;
        return result;
    }
}

static inline void buffer_reader_reset(buffer_reader_t* reader) { reader->offset = 0; }
static inline size_t buffer_reader_offset(const buffer_reader_t* reader) { return reader->offset; }
static inline size_t buffer_reader_remaining(const buffer_reader_t* reader) {
    return reader->size > reader->offset ? reader->size - reader->offset : 0;
}
static inline bool buffer_reader_has_more(const buffer_reader_t* reader) {
    return reader->offset < reader->size;
}

/* Try to parse the next frame, returning true while forward progress is made
 * (valid frame, CRC-failed frame, or resync bytes skipped).  Returns false only
 * when the buffer is drained or only a trailing partial frame remains.
 * Canonical drain loop:
 *   frame_msg_info_t f;
 *   while (buffer_reader_try_next(&reader, &f)) {
 *       if (f.valid) handle(f); // else CrcFailure or SyncRecovery
 *   } */
static inline bool buffer_reader_try_next(buffer_reader_t* reader, frame_msg_info_t* out) {
    *out = buffer_reader_next(reader);
    return out->valid || out->frame_size > 0;
}

/*===========================================================================
 * BufferWriter - Encode multiple frames with automatic offset tracking
 *===========================================================================*/

typedef struct buffer_writer {
    const profile_config_t* config;
    uint8_t* buffer;
    size_t capacity;
    size_t offset;
} buffer_writer_t;

static inline void buffer_writer_init(
    buffer_writer_t* writer,
    const profile_config_t* config,
    uint8_t* buffer,
    size_t capacity)
{
    writer->config = config;
    writer->buffer = buffer;
    writer->capacity = capacity;
    writer->offset = 0;
}

static inline size_t buffer_writer_write_ext(
    buffer_writer_t* writer,
    uint16_t msg_id,
    const uint8_t* payload,
    size_t payload_size,
    uint8_t seq,
    uint8_t sys_id,
    uint8_t comp_id,
    uint8_t pkg_id,
    size_t base_size,
    uint8_t magic1,
    uint8_t magic2)
{
    size_t remaining = writer->capacity - writer->offset;
    size_t written;
    
    if (writer->config->payload.has_crc || writer->config->payload.has_length) {
        written = profile_encode_with_crc_ext(
            writer->config,
            writer->buffer + writer->offset,
            remaining,
            seq, sys_id, comp_id, pkg_id, msg_id,
            payload, payload_size, base_size, magic1, magic2);
    } else {
        written = profile_encode_minimal(
            writer->config,
            writer->buffer + writer->offset,
            remaining,
            msg_id, payload, payload_size);
    }
    
    if (written > 0) {
        writer->offset += written;
    }
    
    return written;
}

/* Backwards-compatible wrapper: callers that don't know base_size pass
 * payload_size implicitly (no extension support). Identical wire output to
 * the extension-aware variant for messages without extensions. */
static inline size_t buffer_writer_write(
    buffer_writer_t* writer,
    uint16_t msg_id,
    const uint8_t* payload,
    size_t payload_size,
    uint8_t seq,
    uint8_t sys_id,
    uint8_t comp_id,
    uint8_t pkg_id,
    uint8_t magic1,
    uint8_t magic2)
{
    return buffer_writer_write_ext(writer, msg_id, payload, payload_size,
                                   seq, sys_id, comp_id, pkg_id,
                                   payload_size, magic1, magic2);
}

/* Where the payload of the next frame goes, so a message can be serialized straight into
 * the writer's buffer (the generated <Type>_write helpers do this). Returns NULL when a frame
 * carrying max_payload bytes would not fit. Pass the returned pointer as the payload of
 * buffer_writer_write_ext; it is not copied again. */
static inline uint8_t* buffer_writer_payload_slot(buffer_writer_t* writer, size_t max_payload) {
    size_t needed = (size_t)profile_overhead(writer->config) + max_payload;
    if (writer->offset > writer->capacity || writer->capacity - writer->offset < needed) {
        return NULL;
    }
    return writer->buffer + writer->offset + profile_header_size(writer->config);
}

static inline void buffer_writer_reset(buffer_writer_t* writer) { writer->offset = 0; }
static inline size_t buffer_writer_size(const buffer_writer_t* writer) { return writer->offset; }
static inline size_t buffer_writer_remaining(const buffer_writer_t* writer) {
    return writer->capacity > writer->offset ? writer->capacity - writer->offset : 0;
}
static inline uint8_t* buffer_writer_data(buffer_writer_t* writer) { return writer->buffer; }

/*===========================================================================
 * AccumulatingReader - Unified parser for buffer and byte-by-byte streaming
 *===========================================================================*/

typedef enum accumulating_reader_state {
    ACC_STATE_IDLE = 0,
    ACC_STATE_LOOKING_FOR_START1 = 1,
    ACC_STATE_LOOKING_FOR_START2 = 2,
    ACC_STATE_COLLECTING_HEADER = 3,
    ACC_STATE_COLLECTING_PAYLOAD = 4,
    ACC_STATE_BUFFER_MODE = 5
} accumulating_reader_state_t;

typedef struct accumulating_reader {
    const profile_config_t* config;
    bool (*get_message_info)(uint16_t msg_id, message_info_t* info);

    uint8_t* internal_buffer;
    size_t buffer_size;
    size_t internal_data_len;
    size_t expected_frame_size;
    size_t bytes_appended_to_internal; /* bytes copied from current buffer into internal buffer this add_data() call */
    accumulating_reader_state_t state;

    /* Cached per-profile constants so the per-byte push path doesn't recompute
     * them on every call. */
    uint8_t cached_start_byte1;
    uint8_t cached_start_byte2;
    uint8_t cached_header_size;

    const uint8_t* current_buffer;
    size_t current_size;
    size_t current_offset;

    /* Diagnostic counters (stream mode) */
    frame_parser_diagnostics_t diagnostics;
    uint8_t last_seq;
    bool last_seq_valid;

    /* System messages are id-0 frames of this profile and share its sequence space; they are
     * counted and skipped unless deliver_system_frames
     * (accumulating_reader_set_deliver_system_frames). */
    bool deliver_system_frames;
} accumulating_reader_t;

static inline void accumulating_reader_init(
    accumulating_reader_t* reader,
    const profile_config_t* config,
    uint8_t* internal_buffer,
    size_t buffer_size,
    bool (*get_message_info)(uint16_t msg_id, message_info_t* info))
{
    reader->config = config;
    reader->get_message_info = get_message_info;
    reader->internal_buffer = internal_buffer;
    reader->buffer_size = buffer_size;
    reader->internal_data_len = 0;
    reader->expected_frame_size = 0;
    reader->bytes_appended_to_internal = 0;
    reader->state = ACC_STATE_IDLE;

    /* Precompute the per-profile constants used on every push_byte() call. */
    reader->cached_start_byte1 = config->header.start_byte1;
    reader->cached_start_byte2 = config->header.start_byte2;
    if (config->header.header_type == HEADER_TINY && config->header.encodes_payload_type) {
        reader->cached_start_byte1 = get_tiny_start_byte((uint8_t)config->payload.payload_type);
    }
    if (config->header.header_type == HEADER_BASIC && config->header.encodes_payload_type) {
        reader->cached_start_byte2 = get_basic_second_start_byte((uint8_t)config->payload.payload_type);
    }
    reader->cached_header_size = profile_header_size(config);
    reader->current_buffer = NULL;
    reader->current_size = 0;
    reader->current_offset = 0;
    memset(&reader->diagnostics, 0, sizeof(reader->diagnostics));
    reader->last_seq = 0;
    reader->last_seq_valid = false;

    reader->deliver_system_frames = false;
}

/* Return system messages (is_system) from next()/push_byte() instead of only counting them. */
static inline void accumulating_reader_set_deliver_system_frames(accumulating_reader_t* reader, bool deliver) {
    reader->deliver_system_frames = deliver;
}

/* Count a complete frame that is skipped whole: a CRC failure, or a rejected system message
 * (unknown SYS_MSG_ID or a length outside its limits). */
static inline void _acc_count_dropped_frame(accumulating_reader_t* reader, const frame_msg_info_t* frame) {
    if (frame->is_system && frame->status == FRAME_MSG_STATUS_SYNC_RECOVERY) {
        reader->diagnostics.cnt_system_rejected++;
    } else if (reader->config->payload.has_crc) {
        reader->diagnostics.cnt_crc_failures++;
    }
    reader->diagnostics.cnt_failed_bytes += (uint32_t)frame->frame_size;
    reader->diagnostics.cnt_sync_recoveries++;
}

static inline size_t _acc_find_start(const accumulating_reader_t* reader, const uint8_t* buf,
                                     size_t begin, size_t end) {
    return _sf_find_start(buf, begin, end, reader->cached_start_byte1);
}

static inline void accumulating_reader_add_data(
    accumulating_reader_t* reader,
    const uint8_t* buffer,
    size_t size)
{
    reader->current_buffer = buffer;
    reader->current_size = size;
    reader->current_offset = 0;
    reader->state = ACC_STATE_BUFFER_MODE;
    reader->bytes_appended_to_internal = 0;

    if (reader->internal_data_len > 0 && buffer != NULL) {
        size_t space_available = reader->buffer_size - reader->internal_data_len;
        size_t bytes_to_copy = (size < space_available) ? size : space_available;
        memcpy(reader->internal_buffer + reader->internal_data_len, buffer, bytes_to_copy);
        reader->internal_data_len += bytes_to_copy;
        reader->bytes_appended_to_internal = bytes_to_copy;
    }
}

/* Forward declaration */
static inline frame_msg_info_t _acc_parse_buffer(
    const accumulating_reader_t* reader,
    const uint8_t* buffer,
    size_t size);

/* Record per-frame diagnostics for a complete frame consumed in buffer mode,
 * matching the stream-mode (push_byte) counter semantics:
 *  - cnt_len_errors when the header length is outside [min_size, size]
 *  - cnt_seq_gaps on valid frames (system messages included: one shared sequence space)
 *    for profiles that carry a sequence number
 * frame_start points at the first byte of the frame (start bytes included). */
static inline void _acc_record_frame_diagnostics(
    accumulating_reader_t* reader, const uint8_t* frame_start, bool valid)
{
    const profile_config_t* config = reader->config;
    /* A system message's length is checked when it is parsed (cnt_system_rejected). */
    if (config->payload.has_length && reader->get_message_info &&
        !_sf_is_system_candidate(config, frame_start)) {
        size_t len_offset = config->header.num_start_bytes;
        if (config->payload.has_seq) len_offset++;
        if (config->payload.has_sys_id) len_offset++;
        if (config->payload.has_comp_id) len_offset++;
        size_t payload_len;
        if (config->payload.length_bytes == 1) {
            payload_len = frame_start[len_offset];
        } else {
            payload_len = frame_start[len_offset] | ((size_t)frame_start[len_offset + 1] << 8);
        }
        uint8_t header_size = profile_header_size(config);
        uint16_t full_msg_id = 0;
        if (config->payload.has_pkg_id) {
            full_msg_id = (uint16_t)(frame_start[header_size - 2] << 8);
        }
        full_msg_id |= frame_start[header_size - 1];
        message_info_t info;
        if (reader->get_message_info(full_msg_id, &info) &&
            (payload_len > info.size || payload_len < info.min_size)) {
            reader->diagnostics.cnt_len_errors++;
        }
    }
    if (valid && config->payload.has_seq) {
        uint8_t seq = frame_start[config->header.num_start_bytes];
        if (reader->last_seq_valid) {
            uint8_t expected_seq = (uint8_t)(reader->last_seq + 1);
            if (seq != expected_seq) reader->diagnostics.cnt_seq_gaps++;
        }
        reader->last_seq = seq;
        reader->last_seq_valid = true;
    }
}

/* True when the header at the start of data claims a frame that cannot fit in the internal
 * buffer (typically a corrupted length field). Only profiles with a length field carry such
 * a claim. Buffer mode uses it to resync immediately, as stream mode does, instead of
 * swallowing a buffer's worth of good data behind the bogus header. */
static inline bool _acc_claims_oversize_frame(
    const accumulating_reader_t* reader, const uint8_t* data, size_t size)
{
    const profile_config_t* config = reader->config;
    if (!config->payload.has_length || size < profile_header_size(config)) return false;
    size_t off = config->header.num_start_bytes;
    if (config->payload.has_seq) off++;
    if (config->payload.has_sys_id) off++;
    if (config->payload.has_comp_id) off++;
    size_t payload_len = (config->payload.length_bytes == 1)
        ? data[off]
        : (size_t)(data[off] | ((size_t)data[off + 1] << 8));
    return profile_overhead(config) + payload_len > reader->buffer_size;
}

static inline frame_msg_info_t _acc_next_frame(accumulating_reader_t* reader)
{
    frame_msg_info_t result = frame_msg_info_empty();
    result.diagnostics = &reader->diagnostics;

    if (reader->state != ACC_STATE_BUFFER_MODE) {
        return result;
    }

    /* First, try to complete a partial message from the internal buffer.
     * partial_len = bytes that came from a PREVIOUS add_data call (before
     * bytes_appended_to_internal were added this call). */
    if (reader->internal_data_len > 0 && reader->current_offset == 0 &&
        reader->bytes_appended_to_internal == 0 &&
        reader->current_size > reader->current_offset) {
        /* Full-wedge escape: new data arrived but nothing could be appended
         * because the internal buffer is full. The buffered bytes can never
         * complete — discard them so parsing continues from the current
         * buffer instead of stalling forever. */
        reader->diagnostics.cnt_sync_recoveries++;
        reader->diagnostics.cnt_failed_bytes += (uint32_t)reader->internal_data_len;
        reader->internal_data_len = 0;
        reader->expected_frame_size = 0;
        /* fall through to current-buffer parsing below */
    }

    if (reader->internal_data_len > 0 && reader->current_offset == 0) {
        size_t partial_len = reader->internal_data_len - reader->bytes_appended_to_internal;
        result = _acc_parse_buffer(reader, reader->internal_buffer, reader->internal_data_len);

        if (result.valid) {
            _acc_record_frame_diagnostics(reader, reader->internal_buffer, true);
            size_t bytes_from_current = result.frame_size > partial_len ? result.frame_size - partial_len : 0;
            reader->current_offset = bytes_from_current;
            reader->internal_data_len = 0;
            reader->bytes_appended_to_internal = 0;
            reader->expected_frame_size = 0;
            return result;
        }

        if (result.frame_size > 0) {
            /* Complete but invalid frame (CRC failure, rejected system message) — count it
             * and skip it */
            _acc_count_dropped_frame(reader, &result);
            _acc_record_frame_diagnostics(reader, reader->internal_buffer, false);
            size_t bytes_from_current = result.frame_size > partial_len ? result.frame_size - partial_len : 0;
            reader->current_offset = bytes_from_current;
            reader->internal_data_len = 0;
            reader->bytes_appended_to_internal = 0;
            reader->expected_frame_size = 0;
            return result;
        }

        /* Garbage prefix saved as a partial (WAITING_FOR_START), or a frame
         * that can never complete because its claimed size exceeds the
         * internal buffer (still collecting with the buffer full): resync
         * inside the internal buffer instead of waiting forever. */
        if (result.status == FRAME_MSG_STATUS_WAITING_FOR_START ||
            reader->internal_data_len >= reader->buffer_size ||
            _acc_claims_oversize_frame(reader, reader->internal_buffer, reader->internal_data_len)) {
            size_t discard = reader->internal_data_len;
            if (result.is_system && result.status == FRAME_MSG_STATUS_WAITING_FOR_START) {
                reader->diagnostics.cnt_system_rejected++;
            }
            if (reader->config->header.num_start_bytes >= 1) {
                discard = _acc_find_start(reader, reader->internal_buffer, 1, reader->internal_data_len);
            } else {
                /* No start bytes (e.g. IPC): advance one byte and retry. */
                discard = 1;
            }
            reader->diagnostics.cnt_sync_recoveries++;
            reader->diagnostics.cnt_failed_bytes += (uint32_t)discard;
            if (discard >= partial_len) {
                /* Nothing from earlier buffers is left: the rest of the internal buffer is a
                 * copy of the current buffer from (discard - partial_len) on, so continue
                 * there. (Keeping the copy would lose track of where a frame completed from
                 * it ends in the current buffer.) */
                reader->current_offset = discard - partial_len;
                reader->internal_data_len = 0;
                reader->bytes_appended_to_internal = 0;
            } else {
                size_t keep = reader->internal_data_len - discard;
                memmove(reader->internal_buffer, reader->internal_buffer + discard, keep);
                reader->internal_data_len = keep;
            }
            result.valid = false;
            result.status = FRAME_MSG_STATUS_SYNC_RECOVERY;
            result.frame_size = discard;
            return result;
        }

        /* Still not enough data for a complete frame — wait for next add_data() */
        return result;
    }

    /* Parse from current buffer */
    if (reader->current_buffer == NULL || reader->current_offset >= reader->current_size) {
        return result;
    }

    const uint8_t* cur = reader->current_buffer + reader->current_offset;
    size_t cur_remaining = reader->current_size - reader->current_offset;
    result = _acc_parse_buffer(reader, cur, cur_remaining);

    if (result.valid && result.frame_size > 0) {
        _acc_record_frame_diagnostics(reader, cur, true);
        reader->current_offset += result.frame_size;
        return result;
    }

    if (!result.valid && result.frame_size > 0) {
        /* Complete frame with bad CRC (or a rejected system message) — count it, skip it */
        _acc_count_dropped_frame(reader, &result);
        _acc_record_frame_diagnostics(reader, cur, false);
        reader->current_offset += result.frame_size;
        return result;
    }

    if (result.status == FRAME_MSG_STATUS_WAITING_FOR_START) {
        /* Head byte is not a start byte — scan forward, reporting a SyncRecovery event
         * so accumulating_reader_try_next() keeps draining past garbage bytes. */
        size_t old_current_offset = reader->current_offset;
        if (result.is_system) {
            reader->diagnostics.cnt_system_rejected++;
        }
        if (reader->config->header.num_start_bytes >= 1) {
            reader->current_offset = _acc_find_start(reader, reader->current_buffer,
                                                     reader->current_offset + 1, reader->current_size);
        } else {
            /* No start bytes (e.g. IPC profile): advance one byte and retry so a
             * single unknown msg_id doesn't discard the rest of the buffer. */
            reader->current_offset += 1;
        }
        result.status = FRAME_MSG_STATUS_SYNC_RECOVERY;
        result.frame_size = reader->current_offset - old_current_offset;
        reader->diagnostics.cnt_sync_recoveries++;
        reader->diagnostics.cnt_failed_bytes += (uint32_t)result.frame_size;
        return result;
    }

    /* A header that claims a frame larger than the internal buffer can never complete:
     * resync past its start byte now rather than buffering good data behind it. */
    if (reader->config->header.num_start_bytes >= 1 &&
        _acc_claims_oversize_frame(reader, cur, cur_remaining)) {
        size_t old_current_offset = reader->current_offset;
        reader->current_offset = _acc_find_start(reader, reader->current_buffer,
                                                 reader->current_offset + 1, reader->current_size);
        result.status = FRAME_MSG_STATUS_SYNC_RECOVERY;
        result.frame_size = reader->current_offset - old_current_offset;
        reader->diagnostics.cnt_sync_recoveries++;
        reader->diagnostics.cnt_failed_bytes += (uint32_t)result.frame_size;
        return result;
    }

    /* COLLECTING — save remaining bytes to internal buffer for next add_data() */
    size_t remaining = reader->current_size - reader->current_offset;
    if (remaining > 0 && remaining < reader->buffer_size) {
        memcpy(reader->internal_buffer, cur, remaining);
        reader->internal_data_len = remaining;
        reader->bytes_appended_to_internal = 0;
        reader->current_offset = reader->current_size;
    } else if (remaining >= reader->buffer_size) {
        /* Partial too large to buffer — discard with diagnostics. */
        reader->diagnostics.cnt_sync_recoveries++;
        reader->diagnostics.cnt_failed_bytes += (uint32_t)remaining;
        reader->current_offset = reader->current_size;
    }

    return result;
}

/* Parse the next frame (buffer mode). System messages are returned (is_system) only with
 * accumulating_reader_set_deliver_system_frames(reader, true); otherwise they are counted
 * (cnt_system_frames) and skipped. */
static inline frame_msg_info_t accumulating_reader_next(accumulating_reader_t* reader)
{
    for (;;) {
        frame_msg_info_t result = _acc_next_frame(reader);
        if (result.valid) {
            reader->diagnostics.cnt_valid_frames++;
            if (result.is_system) {
                reader->diagnostics.cnt_system_frames++;
                if (!reader->deliver_system_frames) continue;
            }
        }
        return result;
    }
}

/* Stream mode: discard the frame being collected and look for the next start. */
static inline frame_msg_info_t _acc_stream_resync(accumulating_reader_t* reader) {
    frame_msg_info_t result = frame_msg_info_empty();
    result.diagnostics = &reader->diagnostics;
    reader->diagnostics.cnt_failed_bytes += (uint32_t)reader->internal_data_len;
    reader->diagnostics.cnt_sync_recoveries++;
    reader->state = ACC_STATE_LOOKING_FOR_START1;
    reader->internal_data_len = 0;
    result.status = FRAME_MSG_STATUS_SYNC_RECOVERY;
    return result;
}

/* Stream mode: validate the completed frame in the internal buffer with the one-shot parse.
 * Valid frames (system messages included) feed the shared sequence-gap check; invalid ones
 * are counted as CRC failures or rejected system messages. */
static inline frame_msg_info_t _acc_validate_and_return(accumulating_reader_t* reader) {
    frame_msg_info_t result = _acc_parse_buffer(reader, reader->internal_buffer, reader->internal_data_len);
    reader->state = ACC_STATE_LOOKING_FOR_START1;
    reader->internal_data_len = 0;
    reader->expected_frame_size = 0;
    if (result.valid) {
        if (reader->config->payload.has_seq) {
            if (reader->last_seq_valid) {
                uint8_t expected_seq = (uint8_t)(reader->last_seq + 1);
                if (result.sequence != expected_seq) reader->diagnostics.cnt_seq_gaps++;
            }
            reader->last_seq = result.sequence;
            reader->last_seq_valid = true;
        }
    } else {
        if (!(result.is_system && result.status == FRAME_MSG_STATUS_SYNC_RECOVERY) &&
            reader->config->payload.has_crc) {
            result.status = FRAME_MSG_STATUS_CRC_FAILURE;
        }
        _acc_count_dropped_frame(reader, &result);
    }
    return result;
}

/* Stream mode: size the frame of a minimal profile once its message id is in. Message id 0
 * is a system message: one more byte (SYS_MSG_ID) gives the size (its fixed fields; without
 * a length field there is no tail). */
static inline frame_msg_info_t _acc_size_minimal_frame(accumulating_reader_t* reader) {
    uint8_t header_size = reader->cached_header_size;
    uint8_t msg_id = reader->internal_buffer[header_size - 1];
    size_t msg_len;
    message_info_t info;
#ifndef SF_DISABLE_SYSTEM_FRAMES
    if (msg_id == SF_SYSTEM_MSG_ID) {
        if (reader->internal_data_len < (size_t)header_size + 1) {
            frame_msg_info_t result = frame_msg_info_empty();
            result.diagnostics = &reader->diagnostics;
            reader->state = ACC_STATE_COLLECTING_HEADER;
            result.status = FRAME_MSG_STATUS_COLLECTING;
            return result;
        }
        if (!sf_system_frame_message_info(reader->internal_buffer[header_size], &info)) {
            reader->diagnostics.cnt_system_rejected++;
            return _acc_stream_resync(reader);
        }
        msg_len = 1 + info.min_size;
    } else
#endif
    {
        if (!reader->get_message_info || !reader->get_message_info(msg_id, &info)) {
            return _acc_stream_resync(reader);
        }
        msg_len = info.size;
    }

    reader->expected_frame_size = header_size + msg_len;
    if (reader->expected_frame_size > reader->buffer_size) {
        return _acc_stream_resync(reader);
    }
    if (reader->internal_data_len >= reader->expected_frame_size) {
        return _acc_validate_and_return(reader); /* zero-length message */
    }
    reader->state = ACC_STATE_COLLECTING_PAYLOAD;
    frame_msg_info_t result = frame_msg_info_empty();
    result.diagnostics = &reader->diagnostics;
    result.status = FRAME_MSG_STATUS_COLLECTING;
    return result;
}

static inline frame_msg_info_t _acc_push_byte(accumulating_reader_t* reader, uint8_t byte)
{
    frame_msg_info_t result = frame_msg_info_empty();
    result.diagnostics = &reader->diagnostics;

    /* Use the constants precomputed at init instead of re-deriving them on
     * every pushed byte. */
    const profile_config_t* cfg = reader->config;
    uint8_t header_size = reader->cached_header_size;
    uint8_t start_byte1 = reader->cached_start_byte1;
    uint8_t start_byte2 = reader->cached_start_byte2;
    bool minimal = !cfg->payload.has_length && !cfg->payload.has_crc;

    if (reader->state == ACC_STATE_IDLE || reader->state == ACC_STATE_BUFFER_MODE) {
        reader->state = ACC_STATE_LOOKING_FOR_START1;
        reader->internal_data_len = 0;
        reader->expected_frame_size = 0;
    }
    
    switch (reader->state) {
        case ACC_STATE_LOOKING_FOR_START1:
            if (cfg->header.num_start_bytes == 0) {
                reader->internal_buffer[0] = byte;
                reader->internal_data_len = 1;
                if (minimal) {
                    return _acc_size_minimal_frame(reader);
                }
                reader->state = ACC_STATE_COLLECTING_HEADER;
            } else if (byte == start_byte1) {
                reader->internal_buffer[0] = byte;
                reader->internal_data_len = 1;
                if (cfg->header.num_start_bytes == 1) {
                    reader->state = ACC_STATE_COLLECTING_HEADER;
                } else {
                    reader->state = ACC_STATE_LOOKING_FOR_START2;
                }
            }
            break;
            
        case ACC_STATE_LOOKING_FOR_START2:
            if (byte == start_byte2) {
                reader->internal_buffer[reader->internal_data_len++] = byte;
                reader->state = ACC_STATE_COLLECTING_HEADER;
            } else if (byte == start_byte1) {
                reader->internal_buffer[0] = byte;
                reader->internal_data_len = 1;
            } else {
                reader->diagnostics.cnt_failed_bytes += (uint32_t)(reader->internal_data_len + 1);
                reader->diagnostics.cnt_sync_recoveries++;
                reader->state = ACC_STATE_LOOKING_FOR_START1;
                reader->internal_data_len = 0;
                result.status = FRAME_MSG_STATUS_SYNC_RECOVERY;
                return result;
            }
            break;
            
        case ACC_STATE_COLLECTING_HEADER:
            if (reader->internal_data_len >= reader->buffer_size) {
                reader->diagnostics.cnt_failed_bytes += (uint32_t)(reader->internal_data_len + 1);
                reader->diagnostics.cnt_sync_recoveries++;
                reader->state = ACC_STATE_LOOKING_FOR_START1;
                reader->internal_data_len = 0;
                result.status = FRAME_MSG_STATUS_SYNC_RECOVERY;
                return result;
            }
            
            reader->internal_buffer[reader->internal_data_len++] = byte;

            if (reader->internal_data_len >= header_size) {
                if (minimal) {
                    return _acc_size_minimal_frame(reader);
                }

                size_t len_offset = cfg->header.num_start_bytes;
                if (cfg->payload.has_seq) len_offset++;
                if (cfg->payload.has_sys_id) len_offset++;
                if (cfg->payload.has_comp_id) len_offset++;

                size_t payload_len = 0;
                if (cfg->payload.has_length) {
                    if (cfg->payload.length_bytes == 1) {
                        payload_len = reader->internal_buffer[len_offset];
                    } else {
                        payload_len = reader->internal_buffer[len_offset] | 
                                     ((size_t)reader->internal_buffer[len_offset + 1] << 8);
                    }
                }

                /* Check for length out-of-range against expected message struct size.
                 * Variable messages may legitimately encode shorter than max size, so
                 * flag only when payload_len > size (truncated) or < min_size (too short).
                 * A system message's length is checked once it is complete
                 * (cnt_system_rejected). */
                if (cfg->payload.has_length && reader->get_message_info &&
                    !_sf_is_system_candidate(cfg, reader->internal_buffer)) {
                    uint16_t full_msg_id = 0;
                    if (cfg->payload.has_pkg_id) {
                        full_msg_id = (uint16_t)(reader->internal_buffer[header_size - 2] << 8);
                    }
                    full_msg_id |= reader->internal_buffer[header_size - 1];
                    message_info_t len_info;
                    if (reader->get_message_info(full_msg_id, &len_info) &&
                        (payload_len > len_info.size || payload_len < len_info.min_size)) {
                        reader->diagnostics.cnt_len_errors++;
                    }
                }
                
                uint8_t footer_size = profile_footer_size(cfg);
                reader->expected_frame_size = header_size + footer_size + payload_len;
                
                if (reader->expected_frame_size > reader->buffer_size) {
                    return _acc_stream_resync(reader);
                }
                
                if (reader->internal_data_len >= reader->expected_frame_size) {
                    return _acc_validate_and_return(reader);
                }

                reader->state = ACC_STATE_COLLECTING_PAYLOAD;
            }
            break;
            
        case ACC_STATE_COLLECTING_PAYLOAD:
            if (reader->internal_data_len >= reader->buffer_size) {
                reader->diagnostics.cnt_failed_bytes += (uint32_t)(reader->internal_data_len + 1);
                reader->diagnostics.cnt_sync_recoveries++;
                reader->state = ACC_STATE_LOOKING_FOR_START1;
                reader->internal_data_len = 0;
                result.status = FRAME_MSG_STATUS_SYNC_RECOVERY;
                return result;
            }
            
            reader->internal_buffer[reader->internal_data_len++] = byte;
            
            if (reader->internal_data_len >= reader->expected_frame_size) {
                return _acc_validate_and_return(reader);
            }
            break;

        case ACC_STATE_IDLE:         /* reset to LOOKING_FOR_START1 above */
        case ACC_STATE_BUFFER_MODE:
        default:
            reader->state = ACC_STATE_LOOKING_FOR_START1;
            break;
    }
    
    /* Set status based on current parser state */
    if (reader->state == ACC_STATE_LOOKING_FOR_START1) {
        result.status = FRAME_MSG_STATUS_WAITING_FOR_START;
    } else {
        result.status = FRAME_MSG_STATUS_COLLECTING;
    }
    return result;
}

/* Push one byte (stream mode). System messages are returned (is_system) only with
 * accumulating_reader_set_deliver_system_frames(reader, true). */
static inline frame_msg_info_t accumulating_reader_push_byte(accumulating_reader_t* reader, uint8_t byte)
{
    frame_msg_info_t result = _acc_push_byte(reader, byte);
    if (result.valid) reader->diagnostics.cnt_valid_frames++;
    if (result.valid && result.is_system) {
        reader->diagnostics.cnt_system_frames++;
        if (!reader->deliver_system_frames) {
            frame_msg_info_t hidden = frame_msg_info_empty();
            hidden.status = FRAME_MSG_STATUS_WAITING_FOR_START;
            hidden.diagnostics = &reader->diagnostics;
            return hidden;
        }
    }
    return result;
}

static inline frame_msg_info_t _acc_parse_buffer(
    const accumulating_reader_t* reader,
    const uint8_t* buffer,
    size_t size)
{
    frame_msg_info_t result = profile_parse(reader->config, buffer, size, reader->get_message_info);
    result.diagnostics = &reader->diagnostics;
    return result;
}

static inline bool accumulating_reader_has_more(const accumulating_reader_t* reader) {
    if (reader->state != ACC_STATE_BUFFER_MODE) return false;
    return (reader->internal_data_len > 0) || 
           (reader->current_buffer != NULL && reader->current_offset < reader->current_size);
}

static inline bool accumulating_reader_has_partial(const accumulating_reader_t* reader) {
    return reader->internal_data_len > 0;
}

static inline size_t accumulating_reader_partial_size(const accumulating_reader_t* reader) {
    return reader->internal_data_len;
}

/* Try to parse the next frame, returning true while forward progress is made
 * (valid frame, CRC-failed frame, or resync bytes skipped).  Returns false only
 * when the current buffer is exhausted or only a trailing partial is pending.
 * Canonical drain loop:
 *   frame_msg_info_t f;
 *   while (accumulating_reader_try_next(&reader, &f)) {
 *       if (f.valid) handle(f); // else CrcFailure or SyncRecovery
 *   }
 *   if (accumulating_reader_has_partial(&reader)) { // feed more data } */
static inline bool accumulating_reader_try_next(accumulating_reader_t* reader, frame_msg_info_t* out) {
    *out = accumulating_reader_next(reader);
    return out->valid || out->frame_size > 0;
}

static inline accumulating_reader_state_t accumulating_reader_state(const accumulating_reader_t* reader) {
    return reader->state;
}

static inline frame_parser_diagnostics_t accumulating_reader_diagnostics(const accumulating_reader_t* reader) {
    return reader->diagnostics;
}

static inline void accumulating_reader_reset_diagnostics(accumulating_reader_t* reader) {
    memset(&reader->diagnostics, 0, sizeof(reader->diagnostics));
}

static inline void accumulating_reader_reset(accumulating_reader_t* reader) {
    reader->internal_data_len = 0;
    reader->expected_frame_size = 0;
    reader->bytes_appended_to_internal = 0;
    reader->state = ACC_STATE_IDLE;
    reader->current_buffer = NULL;
    reader->current_size = 0;
    reader->current_offset = 0;
    reader->last_seq = 0;
    reader->last_seq_valid = false;
}



