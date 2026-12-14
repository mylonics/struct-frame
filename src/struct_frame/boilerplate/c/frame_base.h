/* Struct-frame boilerplate: frame parser base utilities */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

/*
 * The C payload codecs copy multi-byte values in host byte order, while the wire
 * format is little-endian. On a big-endian host that would silently corrupt every
 * multi-byte field, so refuse to compile instead. Define
 * STRUCT_FRAME_ASSUME_LITTLE_ENDIAN to override (e.g. for a toolchain that does not
 * define the byte-order macros) if you know the target is little-endian.
 */
#if !defined(STRUCT_FRAME_ASSUME_LITTLE_ENDIAN) && defined(__BYTE_ORDER__) && \
    defined(__ORDER_BIG_ENDIAN__) && (__BYTE_ORDER__ == __ORDER_BIG_ENDIAN__)
#error "struct-frame C/C++ payload codecs require a little-endian host (see docs: Conformance)"
#endif


/*===========================================================================
 * Checksum Calculation
 *===========================================================================*/

typedef struct frame_checksum {
  uint8_t byte1;
  uint8_t byte2;
} frame_checksum_t;

/**
 * Calculate Fletcher-16 checksum with magic numbers added at the end
 */
static inline frame_checksum_t frame_fletcher_checksum_with_magic(const uint8_t* data, size_t length, uint8_t magic1,
                                                                  uint8_t magic2) {
  frame_checksum_t ck = {0, 0};
  for (size_t i = 0; i < length; i++) {
    ck.byte1 = (uint8_t)(ck.byte1 + data[i]);
    ck.byte2 = (uint8_t)(ck.byte2 + ck.byte1);
  }
  ck.byte1 = (uint8_t)(ck.byte1 + magic1);
  ck.byte2 = (uint8_t)(ck.byte2 + ck.byte1);
  ck.byte1 = (uint8_t)(ck.byte1 + magic2);
  ck.byte2 = (uint8_t)(ck.byte2 + ck.byte1);
  return ck;
}

/**
 * Calculate Fletcher-16 checksum with extension-aware magic mixing.
 *
 * Wire-evolution policy: base bytes are mixed first, then the message's two
 * magic bytes, then the extension bytes. This means:
 *   - Magic bytes act as a "schema seed" that depends only on the immutable
 *     base portion (computed at code-gen time from non-extension fields).
 *   - Extension bytes are still covered by the CRC, so silent corruption of
 *     extension data is still detected.
 *   - Truncating trailing zero-extension bytes does not invalidate the
 *     checksum on length-bearing profiles (parser zero-fills the missing
 *     bytes before re-computing).
 *
 * When base_len == total_len (no extensions, or extensions disabled because
 * the profile lacks a length field), the result is byte-identical to
 * frame_fletcher_checksum_with_magic(data, total_len, magic1, magic2).
 */
static inline frame_checksum_t frame_fletcher_checksum_with_magic_ext(const uint8_t* data, size_t base_len,
                                                                      size_t total_len, uint8_t magic1,
                                                                      uint8_t magic2) {
  frame_checksum_t ck = {0, 0};
  for (size_t i = 0; i < base_len; i++) {
    ck.byte1 = (uint8_t)(ck.byte1 + data[i]);
    ck.byte2 = (uint8_t)(ck.byte2 + ck.byte1);
  }
  ck.byte1 = (uint8_t)(ck.byte1 + magic1);
  ck.byte2 = (uint8_t)(ck.byte2 + ck.byte1);
  ck.byte1 = (uint8_t)(ck.byte1 + magic2);
  ck.byte2 = (uint8_t)(ck.byte2 + ck.byte1);
  for (size_t i = base_len; i < total_len; i++) {
    ck.byte1 = (uint8_t)(ck.byte1 + data[i]);
    ck.byte2 = (uint8_t)(ck.byte2 + ck.byte1);
  }
  return ck;
}

/**
 * Calculate Fletcher-16 checksum over the given data
 */
static inline frame_checksum_t frame_fletcher_checksum(const uint8_t* data, size_t length) {
  return frame_fletcher_checksum_with_magic(data, length, 0, 0);
}

/* Message info - unified type for size and magic numbers lookup */
typedef struct message_info {
  size_t size;       /* total payload size (base + extensions) */
  size_t base_size;  /* size of the non-extension portion; equal to size when
                        the message has no extensions or is used over a
                        profile without a length field */
  size_t min_size;   /* minimum valid payload size; equal to base_size for
                        fixed messages, MIN_SIZE for variable messages */
  uint8_t magic1;
  uint8_t magic2;
} message_info_t;

/* Parse result */
typedef enum frame_msg_status {
  FRAME_MSG_STATUS_NONE = 0,             /**< Default / unset. */
  FRAME_MSG_STATUS_WAITING_FOR_START = 1,/**< Searching for a start byte. */
  FRAME_MSG_STATUS_COLLECTING = 2,       /**< Accumulating bytes; frame in progress. */
  FRAME_MSG_STATUS_CRC_FAILURE = 3,      /**< Complete frame but CRC did not match. */
  FRAME_MSG_STATUS_SYNC_RECOVERY = 4,    /**< Bytes discarded to re-find frame start. */
} frame_msg_status_t;

struct frame_parser_diagnostics;

typedef struct frame_msg_info {
  bool valid;
  uint16_t msg_id; /* 16-bit to support pkg_id (high byte) + msg_id (low byte) */
  size_t msg_len;
  uint8_t* msg_data;
  frame_msg_status_t status;
  size_t frame_size; /* total bytes consumed by this frame (header + payload + footer);
                        set even on CRC failure so callers can skip past it */
  const struct frame_parser_diagnostics* diagnostics;
  /* Header fields, for profiles that carry them. Appended last so
   * positional initializers of the fields above stay valid. */
  uint8_t sequence;
  uint8_t system_id;
  uint8_t component_id;
  uint8_t package_id;
  /* True for a system message (an id-0 frame): msg_id is then the system message id
   * (SYS_MSG_ID, see sf_system_info.h) and msg_data starts after that byte. */
  bool is_system;
} frame_msg_info_t;

/* msg_data is `uint8_t*` for compatibility, but a parser points it into the caller's
 * input buffer, which it takes as const: treat it as read-only. This drops the const
 * (through uintptr_t, so -Wcast-qual stays quiet about the one intended place). */
static inline uint8_t* _sf_mutable_view(const uint8_t* p) {
  return (uint8_t*)(uintptr_t)p;
}

/* An invalid result with every field zeroed (status FRAME_MSG_STATUS_NONE). */
static inline frame_msg_info_t frame_msg_info_empty(void) {
  frame_msg_info_t result;
  memset(&result, 0, sizeof(result));
  return result;
}

/**
 * Diagnostic counters for the accumulating_reader_t (stream mode).
 *
 * All counters accumulate over the reader's lifetime.  Call
 * accumulating_reader_reset_diagnostics() to clear them.
 *
 * cnt_crc_failures:   Complete frames received with a bad CRC.
 *                     Indicates noise or corruption on the line.
 * cnt_sync_recoveries: Times the parser discarded bytes and re-searched for
 *                     a frame start.  Indicates lost bytes or buffer overflows.
 * cnt_failed_bytes:   Total bytes discarded when failures forced a reset to
 *                     searching for frame start.
 * cnt_len_errors:     Frames where the header length field does not match the
 *                     expected message-struct size from get_message_info.
 *                     Vital for detecting mismatched definitions on profiles
 *                     with an explicit length field.
 * cnt_seq_gaps:       Sequence-number gaps.  Only incremented on profiles that
 *                     carry a sequence field (e.g. network_accumulating_reader).
 *                     System messages share the sequence space of application
 *                     frames.  Indicates dropped packets.
 * cnt_system_frames:  Valid system messages (id-0 frames), delivered or hidden.
 * cnt_system_rejected: Id-0 frames dropped because their SYS_MSG_ID is unknown
 *                     or their length is outside the message's limits.
 * cnt_valid_frames:   Valid frames produced by the reader: application frames and
 *                     system messages (delivered or hidden).
 */
typedef struct frame_parser_diagnostics {
  uint32_t cnt_crc_failures;
  uint32_t cnt_sync_recoveries;
  uint32_t cnt_failed_bytes;
  uint32_t cnt_len_errors;
  uint32_t cnt_seq_gaps;
  uint32_t cnt_system_frames;
  uint32_t cnt_system_rejected;
  uint32_t cnt_valid_frames;
} frame_parser_diagnostics_t;

