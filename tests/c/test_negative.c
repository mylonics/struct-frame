/**
 * Negative tests for struct-frame C parser
 * 
 * Tests error handling for:
 * - Corrupted CRC/checksum
 * - Truncated frames
 * - Invalid start bytes
 * - Malformed data
 * 
 * Note: C API uses buffer_writer_t/buffer_reader_t which differs from C++/Python.
 * These tests use a simplified approach focusing on the buffer reader API.
 */

#include <stdio.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>

#include "frame_profiles.h"
#include "serialization_test.structframe.h"

/* Package test message constants (from pkg_test_messages, pkgid=1) */
#define PKG_TEST_MESSAGES_PACKAGE_ID        1
#define PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MSG_ID  257
#define PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MAGIC1  211
#define PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MAGIC2  76
#define PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_BASE_SIZE 45

/* Package A constants (from pkg_test_a, pkgid=2) */
#define PKG_TEST_A_PACKAGE_ID               2
#define PKG_TEST_A_ACTION_MESSAGE_MSG_ID    513
#define PKG_TEST_A_ACTION_MESSAGE_MAGIC1    70
#define PKG_TEST_A_ACTION_MESSAGE_MAGIC2    36
#define PKG_TEST_A_ACTION_MESSAGE_BASE_SIZE 70

// Test result tracking
static int tests_run = 0;
static int tests_passed = 0;
static int tests_failed = 0;

/**
 * Helper to create a test message
 */
static void create_test_message(SerializationTestBasicTypesMessage* msg) {
  memset(msg, 0, sizeof(*msg));
  msg->small_int = 42;
  msg->medium_int = 1000;
  msg->regular_int = 100000;
  msg->large_int = 1000000000LL;
  msg->small_uint = 200;
  msg->medium_uint = 50000;
  msg->regular_uint = 3000000000U;
  msg->large_uint = 9000000000000000000ULL;
  msg->single_precision = 3.14159f;
  msg->double_precision = 2.71828;
  msg->flag = true;
  strncpy(msg->device_id, "DEVICE123", sizeof(msg->device_id) - 1);
  msg->description.length = 11;
  strncpy(msg->description.data, "Test device", 63);
}

/**
 * Test: Parser rejects frame with corrupted CRC
 */
static bool test_corrupted_crc(void) {
  uint8_t buffer[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);
  
  // Create writer and encode
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  
  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  
  if (frame_size < 4) return false;
  
  // Corrupt the CRC (last 2 bytes)
  buffer[frame_size - 1] ^= 0xFF;
  buffer[frame_size - 2] ^= 0xFF;
  
  // Try to parse - should fail
  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_STANDARD_CONFIG, buffer, frame_size, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  
  return !result.valid;  // Expect failure
}

/**
 * Test: Parser rejects truncated frame
 */
static bool test_truncated_frame(void) {
  uint8_t buffer[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);
  
  // Create writer and encode
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  
  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  
  if (frame_size < 10) return false;
  
  // Truncate the frame
  size_t truncated = frame_size - 5;
  
  // Try to parse - should fail
  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_STANDARD_CONFIG, buffer, truncated, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  
  return !result.valid;  // Expect failure
}

/**
 * Test: Parser rejects frame with invalid start bytes
 */
static bool test_invalid_start_bytes(void) {
  uint8_t buffer[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);
  
  // Create writer and encode
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  
  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  
  if (frame_size < 2) return false;
  
  // Corrupt start bytes
  buffer[0] = 0xDE;
  buffer[1] = 0xAD;
  
  // Try to parse - should fail
  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_STANDARD_CONFIG, buffer, frame_size, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  
  return !result.valid;  // Expect failure
}

/**
 * Test: Parser handles zero-length buffer
 */
static bool test_zero_length_buffer(void) {
  uint8_t buffer[1024];
  
  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_STANDARD_CONFIG, buffer, 0, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  
  return !result.valid;  // Expect failure
}

/**
 * Test: Parser handles corrupted length field
 */
static bool test_corrupted_length(void) {
  uint8_t buffer[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);
  
  // Create writer and encode
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  
  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  
  if (frame_size < 4) return false;
  
  // Corrupt length field (byte 2 for ProfileStandard)
  buffer[2] = 0xFF;
  
  // Try to parse - should fail
  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_STANDARD_CONFIG, buffer, frame_size, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  
  return !result.valid;  // Expect failure
}

/**
 * Test: Streaming parser rejects corrupted CRC
 */
static bool test_streaming_corrupted_crc(void) {
  uint8_t buffer[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);
  
  // Create writer and encode
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  
  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  
  if (frame_size < 4) return false;
  
  // Corrupt CRC
  buffer[frame_size - 1] ^= 0xFF;
  
  // Allocate internal buffer for accumulating reader
  uint8_t internal_buffer[1024];
  
  // Try streaming parse
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  
  // Feed byte by byte
  for (size_t i = 0; i < frame_size; i++) {
    accumulating_reader_push_byte(&reader, buffer[i]);
  }
  
  frame_msg_info_t result = accumulating_reader_next(&reader);
  return !result.valid;  // Expect failure
}

/**
 * Test: Streaming parser handles garbage data
 */
static bool test_streaming_garbage(void) {
  // Allocate internal buffer for accumulating reader
  uint8_t internal_buffer[1024];
  
  // Create accumulating reader
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  
  // Feed garbage bytes
  uint8_t garbage[] = {0xAB, 0xCD, 0xEF, 0x12, 0x34, 0x56, 0x78, 0x9A};
  
  for (size_t i = 0; i < sizeof(garbage); i++) {
    accumulating_reader_push_byte(&reader, garbage[i]);
  }
  
  frame_msg_info_t result = accumulating_reader_next(&reader);
  return !result.valid;  // Expect no valid frame
}

/**
 * Test: Multiple frames with corrupted middle frame
 */
static bool test_multiple_corrupted_frames(void) {
  uint8_t buffer[4096];
  SerializationTestBasicTypesMessage msg;
  
  // Create writer
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  
  // Write three frames
  create_test_message(&msg);
  msg.small_int = 1;
  
  uint8_t payload1[256];
  size_t payload_size1 = SerializationTestBasicTypesMessage_serialize(&msg, payload1);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                     payload1, payload_size1, 0, 0, 0, 0,
                     SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                     SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  
  size_t first_frame_end = buffer_writer_size(&writer);
  
  msg.small_int = 2;
  uint8_t payload2[256];
  size_t payload_size2 = SerializationTestBasicTypesMessage_serialize(&msg, payload2);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                     payload2, payload_size2, 0, 0, 0, 0,
                     SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                     SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  
  size_t second_frame_end = buffer_writer_size(&writer);
  
  msg.small_int = 3;
  uint8_t payload3[256];
  size_t payload_size3 = SerializationTestBasicTypesMessage_serialize(&msg, payload3);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                     payload3, payload_size3, 0, 0, 0, 0,
                     SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                     SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  
  size_t total_size = buffer_writer_size(&writer);
  
  // Corrupt the second frame's CRC (last 2 bytes before third frame)
  buffer[second_frame_end - 1] ^= 0xFF;
  buffer[second_frame_end - 2] ^= 0xFF;
  
  // Parse all frames
  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_STANDARD_CONFIG, buffer, total_size, serialization_test_get_message_info);
  
  // First should be valid, and end where the second frame starts
  frame_msg_info_t result1 = buffer_reader_next(&reader);
  if (!result1.valid || result1.frame_size != first_frame_end) return false;
  
  // Second should be invalid
  frame_msg_info_t result2 = buffer_reader_next(&reader);
  return !result2.valid;  // Expect failure on second frame
}

/**
 * Test: Bulk profile with corrupted CRC
 */
static bool test_bulk_profile_corrupted_crc(void) {
  uint8_t buffer[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);
  
  // Create writer with bulk profile
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_BULK_CONFIG, buffer, sizeof(buffer));
  
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  
  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  
  if (frame_size < 4) return false;
  
  // Corrupt the CRC (last 2 bytes)
  buffer[frame_size - 1] ^= 0xFF;
  buffer[frame_size - 2] ^= 0xFF;
  
  // Try to parse - should fail
  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_BULK_CONFIG, buffer, frame_size, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  
  return !result.valid;  // Expect failure
}

/**
 * Test: Parser rejects frame with unknown message ID (CRC fails with wrong magic values)
 * ProfileStandard layout: [0x90][0x71][LEN][MSG_ID][PAYLOAD...][CRC1][CRC2]
 */
static bool test_invalid_msg_id(void) {
  uint8_t buffer[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);

  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));

  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);

  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  if (frame_size < 5) return false;

  /* Corrupt the msg_id byte (byte 3 for ProfileStandard: [start1][start2][len][msg_id]...) */
  /* 0xFF is not a known message ID → serialization_test_get_message_info returns {0,0,0} magic → CRC fails */
  buffer[3] = 0xFF;

  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_STANDARD_CONFIG, buffer, frame_size, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  return !result.valid;  /* Expect failure: CRC mismatch due to wrong magic values */
}

/**
 * Test: Minimal profile (no CRC) rejects a truncated frame
 * ProfileSensor layout: [0x70][MSG_ID][PAYLOAD...]  (no CRC, no length field)
 * Parser uses serialization_test_get_message_info to determine expected payload size.
 */
static bool test_minimal_profile_truncated_frame(void) {
  uint8_t buffer[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);

  /* Encode a ProfileSensor frame manually: [0x70][msg_id][payload...] */
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);

  buffer[0] = 0x70;  /* Tiny start byte for MINIMAL payload type */
  buffer[1] = SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID & 0xFF;
  memcpy(buffer + 2, payload, payload_size);
  size_t frame_size = 2 + payload_size;

  if (frame_size <= 5) return false;

  /* Provide fewer bytes than the full frame to trigger truncation error */
  size_t truncated = frame_size - 5;

  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_SENSOR_CONFIG, buffer, truncated, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  return !result.valid;  /* Expect failure: buffer too small for expected payload */
}

/**
 * Test: Network profile validates sys_id/comp_id as part of CRC-protected header
 * ProfileNetwork layout: [0x90][0x78][SEQ][SYS_ID][COMP_ID][LEN_LO][LEN_HI][PKG_ID][MSG_ID][PAYLOAD...][CRC1][CRC2]
 * Since sys_id (byte 3) is within the CRC region, corrupting it causes CRC failure.
 */
static bool test_network_sysid_compid(void) {
  uint8_t buffer[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);

  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_NETWORK_CONFIG, buffer, sizeof(buffer));

  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);

  /* Encode with seq=1, sys_id=5, comp_id=10, pkg_id=0 */
  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 1, 5, 10, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  if (frame_size < 10) return false;

  /* Corrupt sys_id (byte 3: [start1][start2][seq][sys_id]...)
   * sys_id is inside the CRC-protected region so this will cause CRC failure */
  buffer[3] ^= 0xFF;

  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_NETWORK_CONFIG, buffer, frame_size, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  return !result.valid;  /* Expect failure: corrupted sys_id invalidates CRC */
}

/**
 * Test: AccumulatingReader handles a frame fed in two separate chunks
 */
static bool test_partial_frame_boundary(void) {
  uint8_t buffer[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);
  
  // Encode a valid frame
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  
  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  
  if (frame_size < 10) return false;
  
  size_t mid = frame_size / 2;
  uint8_t internal_buffer[1024];
  
  // Create accumulating reader (buffer mode)
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  
  // Feed first half via add_data, then call next() to save partial data
  accumulating_reader_add_data(&reader, buffer, mid);
  frame_msg_info_t partial = accumulating_reader_next(&reader);
  if (partial.valid) return false;
  
  // Feed second half - adds to internal_buffer completing the frame
  accumulating_reader_add_data(&reader, buffer + mid, frame_size - mid);
  
  // Call next() once all data is present - should successfully decode the frame
  frame_msg_info_t result = accumulating_reader_next(&reader);
  if (!result.valid) return false;
  if (result.msg_id != SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID) return false;

  SerializationTestBasicTypesMessage decoded;
  SerializationTestBasicTypesMessage_deserialize(result.msg_data, result.msg_len, &decoded);
  if (decoded.small_int != msg.small_int) return false;
  if (decoded.flag != msg.flag) return false;

  // No extra complete frame should remain.
  frame_msg_info_t trailing = accumulating_reader_next(&reader);
  if (trailing.valid) return false;

  return true;
}

/**
 * Test: Bulk profile rejects corrupted pkg_id byte
 * ProfileBulk layout: [0x90][0x71][LEN][PKG_ID][MSG_ID][PAYLOAD...][CRC1][CRC2]
 * Corrupting pkg_id (byte 3) causes CRC failure.
 */
static bool test_bulk_corrupted_pkg_id(void) {
  uint8_t buffer[1024];
  /* Raw payload for PackageTestMessage (45 bytes):
   * created_at: seconds (uint32), nanoseconds (uint32) = 8 bytes
   * current_status: uint8 = 1 byte
   * name: char[32] = 32 bytes
   * Total: 41 bytes... wait let me check the actual struct
   * Actually from the generated header:
   *   CommonTypesTimestamp created_at;  // 8 bytes
   *   CommonTypesStatus_t current_status; // 1 byte
   *   char name[32]; // 32 bytes
   *   Total = 8 + 1 + 32 = 41, but BASE_SIZE is 45 (padding for alignment)
   * Let's just use a 45-byte zero payload with some data.
   */
  uint8_t payload[45];
  memset(payload, 0, sizeof(payload));
  payload[0] = 0x39;  /* seconds low byte = 12345 & 0xFF */
  payload[1] = 0x30;
  payload[4] = 0x12;  /* nanoseconds low byte = 67890 & 0xFF */
  payload[5] = 0x09;
  payload[8] = 1;     /* status = Active */
  memcpy(payload + 9, "TestDevice", 10);

  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_BULK_CONFIG, buffer, sizeof(buffer));

  uint8_t msg_id_byte = (uint8_t)(PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MSG_ID & 0xFF);
  uint8_t pkg_id_byte = (uint8_t)((PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MSG_ID >> 8) & 0xFF);

  size_t frame_size = buffer_writer_write_ext(&writer, msg_id_byte,
                                          payload, sizeof(payload),
                                          0, 0, 0, pkg_id_byte,
                                          PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_BASE_SIZE,
                                          PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MAGIC1,
                                          PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MAGIC2);
  if (frame_size < 6) return false;

  /* Corrupt pkg_id byte (byte 3 for Bulk: [start1][start2][len][pkg_id][msg_id]...) */
  buffer[3] ^= 0xFF;

  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_BULK_CONFIG, buffer, frame_size, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  return !result.valid;  /* Expect failure: corrupted pkg_id invalidates CRC */
}

/**
 * Test: Network profile rejects corrupted pkg_id byte
 * ProfileNetwork layout: [0x90][0x78][SEQ][SYS_ID][COMP_ID][LEN_LO][LEN_HI][PKG_ID][MSG_ID][PAYLOAD...][CRC1][CRC2]
 * Corrupting pkg_id (byte 7) causes CRC failure.
 */
static bool test_network_corrupted_pkg_id(void) {
  uint8_t buffer[1024];
  uint8_t payload[45];
  memset(payload, 0, sizeof(payload));
  payload[0] = 0x39;
  payload[1] = 0x30;
  payload[4] = 0x12;
  payload[5] = 0x09;
  payload[8] = 1;
  memcpy(payload + 9, "TestDevice", 10);

  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_NETWORK_CONFIG, buffer, sizeof(buffer));

  uint8_t msg_id_byte = (uint8_t)(PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MSG_ID & 0xFF);
  uint8_t pkg_id_byte = (uint8_t)((PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MSG_ID >> 8) & 0xFF);

  size_t frame_size = buffer_writer_write_ext(&writer, msg_id_byte,
                                          payload, sizeof(payload),
                                          1, 5, 10, pkg_id_byte,
                                          PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_BASE_SIZE,
                                          PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MAGIC1,
                                          PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MAGIC2);
  if (frame_size < 10) return false;

  /* Corrupt pkg_id byte (byte 7 for Network) */
  buffer[7] ^= 0xFF;

  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_NETWORK_CONFIG, buffer, frame_size, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  return !result.valid;  /* Expect failure: corrupted pkg_id invalidates CRC */
}

/**
 * Test: Cross-package message rejection
 * Encode a pkg_test_a message (pkgid=2) and parse it with serialization_test's lookup, which
 * does not know package 2. The parser should reject it rather than alias it onto a known id.
 */
static bool test_cross_package_rejection(void) {
  uint8_t buffer[1024];
  /* Raw payload for pkg_test_a::ActionMessage (70 bytes):
   * action: uint8 = 1 byte
   * target_id: uint32 = 4 bytes
   * description: {length: uint8, data: char[64]} = 65 bytes
   * Total = 1 + 4 + 65 = 70
   */
  uint8_t payload[70];
  memset(payload, 0, sizeof(payload));
  payload[0] = 0;     /* action = Start */
  payload[1] = 42;    /* target_id low byte */
  payload[5] = 4;     /* description.length = 4 */
  memcpy(payload + 6, "test", 4);

  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_BULK_CONFIG, buffer, sizeof(buffer));

  uint8_t msg_id_byte = (uint8_t)(PKG_TEST_A_ACTION_MESSAGE_MSG_ID & 0xFF);
  uint8_t pkg_id_byte = (uint8_t)((PKG_TEST_A_ACTION_MESSAGE_MSG_ID >> 8) & 0xFF);

  size_t frame_size = buffer_writer_write_ext(&writer, msg_id_byte,
                                          payload, sizeof(payload),
                                          0, 0, 0, pkg_id_byte,
                                          PKG_TEST_A_ACTION_MESSAGE_BASE_SIZE,
                                          PKG_TEST_A_ACTION_MESSAGE_MAGIC1,
                                          PKG_TEST_A_ACTION_MESSAGE_MAGIC2);
  if (frame_size < 6) return false;

  /* Parse with serialization_test_get_message_info, which does not know package 2 */
  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_BULK_CONFIG, buffer, frame_size, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);

  /* serialization_test_get_message_info knows only serialization_test, so the pkg_test_a message
   * (full id 513) is unknown to this reader and must be rejected rather than aliased onto
   * a serialization_test id. Reject is the only acceptable outcome: a frame that parsed as
   * valid would mean the reader accepted a message from a package it does not know. */
  return !result.valid;
}

/**
 * Test: Bulk profile rejects corrupted msg_id low byte
 * ProfileBulk layout: [0x90][0x71][LEN][PKG_ID][MSG_ID][PAYLOAD...][CRC1][CRC2]
 * Corrupting msg_id low byte (byte 4) changes the message type → wrong magic → CRC fails.
 */
static bool test_bulk_corrupted_msg_id_low_byte(void) {
  uint8_t buffer[1024];
  uint8_t payload[45];
  memset(payload, 0, sizeof(payload));
  payload[0] = 0x39;
  payload[1] = 0x30;
  payload[4] = 0x12;
  payload[5] = 0x09;
  payload[8] = 1;
  memcpy(payload + 9, "TestDevice", 10);

  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_BULK_CONFIG, buffer, sizeof(buffer));

  uint8_t msg_id_byte = (uint8_t)(PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MSG_ID & 0xFF);
  uint8_t pkg_id_byte = (uint8_t)((PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MSG_ID >> 8) & 0xFF);

  size_t frame_size = buffer_writer_write_ext(&writer, msg_id_byte,
                                          payload, sizeof(payload),
                                          0, 0, 0, pkg_id_byte,
                                          PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_BASE_SIZE,
                                          PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MAGIC1,
                                          PKG_TEST_MESSAGES_PACKAGE_TEST_MESSAGE_MAGIC2);
  if (frame_size < 6) return false;

  /* Corrupt msg_id low byte (byte 4 for Bulk) */
  buffer[4] ^= 0xFF;

  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_BULK_CONFIG, buffer, frame_size, serialization_test_get_message_info);
  frame_msg_info_t result = buffer_reader_next(&reader);
  return !result.valid;  /* Expect failure: wrong msg_id → wrong magic → CRC fails */
}

/**
 * Test: BufferReader advances past a CRC-failed frame and decodes the next valid frame.
 * Catches the A2 stall: buffer_reader was not advancing past CRC failures.
 */
static bool test_buffer_reader_skips_crc_failure(void) {
  uint8_t buffer[2048];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);

  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));

  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                      payload, payload_size, 0, 0, 0, 0,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  size_t first_frame_end = buffer_writer_size(&writer);

  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                      payload, payload_size, 0, 0, 0, 0,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  size_t total_size = buffer_writer_size(&writer);

  /* Corrupt CRC of first frame */
  buffer[first_frame_end - 1] ^= 0xFF;
  buffer[first_frame_end - 2] ^= 0xFF;

  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_STANDARD_CONFIG, buffer, total_size, serialization_test_get_message_info);

  frame_msg_info_t result1 = buffer_reader_next(&reader);
  if (result1.valid) return false;  /* First frame must fail */

  frame_msg_info_t result2 = buffer_reader_next(&reader);
  return result2.valid;  /* Second frame must succeed after skipping the bad one */
}

/**
 * Test: AccumulatingReader buffer mode recovers after a CRC failure in add_data path.
 * Catches the A3 stall: CRC-bad frames caused a permanent loop in buffer mode.
 */
static bool test_buffer_mode_recovers_after_crc_failure(void) {
  uint8_t bad_frame[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);

  buffer_writer_t writer1;
  buffer_writer_init(&writer1, &PROFILE_STANDARD_CONFIG, bad_frame, sizeof(bad_frame));

  uint8_t payload1[256];
  size_t payload_size1 = SerializationTestBasicTypesMessage_serialize(&msg, payload1);
  size_t frame_size = buffer_writer_write(&writer1, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload1, payload_size1, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  if (frame_size < 4) return false;

  bad_frame[frame_size - 1] ^= 0xFF;
  bad_frame[frame_size - 2] ^= 0xFF;

  uint8_t internal_buffer[2048];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  accumulating_reader_add_data(&reader, bad_frame, frame_size);
  frame_msg_info_t result1 = accumulating_reader_next(&reader);
  if (result1.valid) return false;  /* Must fail */

  /* Feed a valid frame - reader must not be stuck on the bad one */
  uint8_t good_frame[1024];
  buffer_writer_t writer2;
  buffer_writer_init(&writer2, &PROFILE_STANDARD_CONFIG, good_frame, sizeof(good_frame));
  uint8_t payload2[256];
  size_t payload_size2 = SerializationTestBasicTypesMessage_serialize(&msg, payload2);
  size_t good_size = buffer_writer_write(&writer2, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                         payload2, payload_size2, 0, 0, 0, 0,
                                         SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                         SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);

  accumulating_reader_add_data(&reader, good_frame, good_size);
  frame_msg_info_t result2 = accumulating_reader_next(&reader);
  return result2.valid;
}

/**
 * Test: Stream mode recovers after garbage prefix and decodes a valid frame.
 */
static bool test_stream_recovers_after_garbage(void) {
  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  uint8_t garbage[] = {0xAB, 0xCD, 0xEF, 0x12, 0x34, 0x56};
  for (size_t i = 0; i < sizeof(garbage); i++) {
    accumulating_reader_push_byte(&reader, garbage[i]);
  }

  uint8_t frame_buf[1024];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, frame_buf, sizeof(frame_buf));

  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);

  for (size_t i = 0; i < frame_size; i++) {
    frame_msg_info_t r = accumulating_reader_push_byte(&reader, frame_buf[i]);
    if (r.valid) return true;
  }
  return false;
}

/**
 * Test: After a CRC failure the reader continues and decodes the next valid frame,
 * and the buffer-exhausted signal is only raised after ALL frames are consumed.
 */
static bool test_crc_error_then_valid_frame(void) {
  uint8_t buffer[4096];
  SerializationTestBasicTypesMessage msg;

  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));

  create_test_message(&msg);

  /* Frame 1: valid */
  msg.small_int = 1;
  uint8_t payload1[256];
  size_t ps1 = SerializationTestBasicTypesMessage_serialize(&msg, payload1);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                      payload1, ps1, 0, 0, 0, 0,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);

  /* Frame 2: CRC-corrupted */
  msg.small_int = 2;
  uint8_t payload2[256];
  size_t ps2 = SerializationTestBasicTypesMessage_serialize(&msg, payload2);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                      payload2, ps2, 0, 0, 0, 0,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  size_t frame2_end = buffer_writer_size(&writer);

  /* Frame 3: valid */
  msg.small_int = 3;
  uint8_t payload3[256];
  size_t ps3 = SerializationTestBasicTypesMessage_serialize(&msg, payload3);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                      payload3, ps3, 0, 0, 0, 0,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  size_t total = buffer_writer_size(&writer);

  buffer[frame2_end - 1] ^= 0xFF;
  buffer[frame2_end - 2] ^= 0xFF;

  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_STANDARD_CONFIG, buffer, total, serialization_test_get_message_info);

  /* Frame 1 must decode successfully */
  frame_msg_info_t result1 = buffer_reader_next(&reader);
  if (!result1.valid) return false;

  /* Frame 2 must report a CRC failure — status MUST be CRC_FAILURE, not NONE */
  frame_msg_info_t result2 = buffer_reader_next(&reader);
  if (result2.valid) return false;
  if (result2.status != FRAME_MSG_STATUS_CRC_FAILURE) return false;

  /* Reader must continue past the CRC error and decode frame 3 */
  frame_msg_info_t result3 = buffer_reader_next(&reader);
  if (!result3.valid) return false;

  /* Buffer must now be fully consumed */
  if (buffer_reader_has_more(&reader)) return false;

  return true;
}

/**
 * Test: AccumulatingReader preserves CRC error status when the failed frame spans
 * two add_data() calls (the internal-buffer reassembly path).
 */
static bool test_split_buffer_crc_error_status(void) {
  uint8_t buf[4096];
  SerializationTestBasicTypesMessage msg;
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buf, sizeof(buf));

  create_test_message(&msg);

  /* Frame 1: valid */
  msg.small_int = 1;
  uint8_t p1[256]; size_t ps1 = SerializationTestBasicTypesMessage_serialize(&msg, p1);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                      p1, ps1, 0, 0, 0, 0,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);

  /* Frame 2: CRC-corrupted */
  msg.small_int = 2;
  uint8_t p2[256]; size_t ps2 = SerializationTestBasicTypesMessage_serialize(&msg, p2);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                      p2, ps2, 0, 0, 0, 0,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  size_t frame2_end = buffer_writer_size(&writer);

  /* Frame 3: valid */
  msg.small_int = 3;
  uint8_t p3[256]; size_t ps3 = SerializationTestBasicTypesMessage_serialize(&msg, p3);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                      p3, ps3, 0, 0, 0, 0,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  size_t total = buffer_writer_size(&writer);

  buf[frame2_end - 1] ^= 0xFF;
  buf[frame2_end - 2] ^= 0xFF;

  /* Split: frame 2's two CRC bytes go in the second add_data() call */
  size_t split_point = frame2_end - 2;
  const uint8_t* chunk1 = buf;
  const uint8_t* chunk2 = buf + split_point;
  size_t chunk2_len = total - split_point;

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  accumulating_reader_add_data(&reader, chunk1, split_point);

  /* Frame 1 must decode from the first chunk */
  frame_msg_info_t result1 = accumulating_reader_next(&reader);
  if (!result1.valid) return false;

  /* Frame 2 is incomplete — partial data saved to internal buffer */
  frame_msg_info_t partial = accumulating_reader_next(&reader);
  if (partial.valid) return false;

  accumulating_reader_add_data(&reader, chunk2, chunk2_len);

  /* CRC bytes of frame 2 arrive — frame 2 is complete but CRC-corrupted.
   * Status MUST be CRC_FAILURE, not NONE. */
  frame_msg_info_t result2 = accumulating_reader_next(&reader);
  if (result2.valid) return false;
  if (result2.status != FRAME_MSG_STATUS_CRC_FAILURE) return false;

  /* Frame 3 must still decode from the remainder of chunk2 */
  frame_msg_info_t result3 = accumulating_reader_next(&reader);
  if (!result3.valid) return false;

  return true;
}

/* Local shim: emulate try_next() contract using next() + frame_size progress. */
static bool test_try_next_progress(accumulating_reader_t* reader, frame_msg_info_t* out) {
  *out = accumulating_reader_next(reader);
  return out->valid || out->frame_size > 0;
}

/**
 * Test: TryNext drain loop surfaces CRC/resync progress and still delivers
 * the following valid frame.
 */
static bool test_try_next_drain_contract(void) {
  uint8_t buf[2048];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);

  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buf, sizeof(buf));

  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                      payload, payload_size, 0, 0, 0, 0,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  size_t first_end = buffer_writer_size(&writer);

  msg.small_int = 77;
  payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                      payload, payload_size, 0, 0, 0, 0,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                      SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  size_t total = buffer_writer_size(&writer);

  /* Corrupt first frame CRC */
  buf[first_end - 1] ^= 0xFF;
  buf[first_end - 2] ^= 0xFF;

  uint8_t internal_buffer[2048];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  accumulating_reader_add_data(&reader, buf, total);

  int valid_count = 0;
  bool saw_crc_failure = false;
  frame_msg_info_t f;
  while (test_try_next_progress(&reader, &f)) {
    if (f.valid) {
      valid_count++;
    } else if (f.status == FRAME_MSG_STATUS_CRC_FAILURE) {
      saw_crc_failure = true;
    }
  }

  if (!saw_crc_failure) return false;
  if (valid_count != 1) return false;
  if (accumulating_reader_has_more(&reader)) return false;
  if (accumulating_reader_has_partial(&reader)) return false;
  if (accumulating_reader_partial_size(&reader) != 0) return false;
  return true;
}

/**
 * Test: TryNext partial-pending contract.
 * After a short chunk, no progress is reported and partial bytes are exposed;
 * after the tail arrives, one valid frame drains and partial clears.
 */
static bool test_try_next_partial_pending_contract(void) {
  uint8_t frame_buf[1024];
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);

  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, frame_buf, sizeof(frame_buf));

  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  size_t frame_size = buffer_writer_write(&writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                                          payload, payload_size, 0, 0, 0, 0,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                                          SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
  if (frame_size < 10) return false;

  size_t mid = frame_size / 2;

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  accumulating_reader_add_data(&reader, frame_buf, mid);
  frame_msg_info_t first;
  if (test_try_next_progress(&reader, &first)) return false;
  if (!accumulating_reader_has_partial(&reader)) return false;
  if (accumulating_reader_partial_size(&reader) == 0) return false;

  accumulating_reader_add_data(&reader, frame_buf + mid, frame_size - mid);
  int valid_count = 0;
  frame_msg_info_t f;
  while (test_try_next_progress(&reader, &f)) {
    if (f.valid) valid_count++;
  }

  if (valid_count != 1) return false;
  if (accumulating_reader_has_partial(&reader)) return false;
  if (accumulating_reader_partial_size(&reader) != 0) return false;
  return !accumulating_reader_has_more(&reader);
}

/* Helper: encode one Standard-profile frame; returns frame size. */
static size_t encode_standard_frame(buffer_writer_t* writer) {
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  return buffer_writer_write(writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                             payload, payload_size, 0, 0, 0, 0,
                             SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                             SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
}

/* Helper: encode one Network-profile frame with the given sequence number. */
static size_t encode_network_frame(buffer_writer_t* writer, uint8_t seq) {
  SerializationTestBasicTypesMessage msg;
  create_test_message(&msg);
  uint8_t payload[256];
  size_t payload_size = SerializationTestBasicTypesMessage_serialize(&msg, payload);
  return buffer_writer_write(writer, SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID,
                             payload, payload_size, seq, 1, 1, 0,
                             SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC1,
                             SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MAGIC2);
}

/**
 * Diagnostics: cnt_crc_failures increments on a stream-mode CRC failure.
 */
static bool test_diagnostic_crc_failure(void) {
  uint8_t buffer[1024];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  size_t frame_size = encode_standard_frame(&writer);
  if (frame_size < 4) return false;

  buffer[frame_size - 1] ^= 0xFF;
  buffer[frame_size - 2] ^= 0xFF;

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  for (size_t i = 0; i < frame_size; i++) {
    accumulating_reader_push_byte(&reader, buffer[i]);
  }

  frame_parser_diagnostics_t diag = accumulating_reader_diagnostics(&reader);
  return diag.cnt_crc_failures == 1 && diag.cnt_sync_recoveries >= 1;
}

/**
 * Diagnostics: cnt_sync_recoveries increments when garbage bytes are fed.
 */
static bool test_diagnostic_sync_recovery(void) {
  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  accumulating_reader_push_byte(&reader, 0x90);  /* valid start1 */
  accumulating_reader_push_byte(&reader, 0xAB);  /* invalid start2 -> sync recovery */

  frame_parser_diagnostics_t diag = accumulating_reader_diagnostics(&reader);
  return diag.cnt_sync_recoveries >= 1;
}

/**
 * Diagnostics: cnt_len_errors increments when the header length field does not
 * match the expected message size range.
 */
static bool test_diagnostic_len_error(void) {
  uint8_t buffer[1024];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  size_t frame_size = encode_standard_frame(&writer);
  if (frame_size < 5) return false;

  /* ProfileStandard header: [0x90][0x71][LEN][MSG_ID]... Set LEN one too large. */
  buffer[2] = (uint8_t)(buffer[2] + 1);

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  for (size_t i = 0; i < frame_size; i++) {
    accumulating_reader_push_byte(&reader, buffer[i]);
  }

  frame_parser_diagnostics_t diag = accumulating_reader_diagnostics(&reader);
  return diag.cnt_len_errors == 1;
}

/**
 * Diagnostics: cnt_seq_gaps increments when a sequence number is skipped.
 */
static bool test_diagnostic_seq_gap(void) {
  uint8_t buffer[2048];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_NETWORK_CONFIG, buffer, sizeof(buffer));
  size_t frame0_size = encode_network_frame(&writer, 0);
  size_t total = frame0_size + encode_network_frame(&writer, 5);  /* skips seq 1-4 */
  if (total <= frame0_size) return false;

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_NETWORK_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  for (size_t i = 0; i < total; i++) {
    accumulating_reader_push_byte(&reader, buffer[i]);
  }

  frame_parser_diagnostics_t diag = accumulating_reader_diagnostics(&reader);
  return diag.cnt_seq_gaps == 1 && diag.cnt_crc_failures == 0;
}

/**
 * Diagnostics: accumulating_reader_reset_diagnostics clears all counters.
 */
static bool test_diagnostic_reset(void) {
  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  accumulating_reader_push_byte(&reader, 0x90);
  accumulating_reader_push_byte(&reader, 0xAB);
  if (accumulating_reader_diagnostics(&reader).cnt_sync_recoveries < 1) return false;

  accumulating_reader_reset_diagnostics(&reader);
  frame_parser_diagnostics_t diag = accumulating_reader_diagnostics(&reader);
  return diag.cnt_crc_failures == 0 && diag.cnt_sync_recoveries == 0 &&
         diag.cnt_failed_bytes == 0 && diag.cnt_len_errors == 0 && diag.cnt_seq_gaps == 0;
}

/**
 * Buffer mode: a CRC-failed frame increments cnt_crc_failures, cnt_failed_bytes
 * and cnt_sync_recoveries — same counter semantics as stream mode.
 */
static bool test_buffer_mode_crc_counters(void) {
  uint8_t buffer[2048];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  size_t frame_size = encode_standard_frame(&writer);
  size_t total = frame_size + encode_standard_frame(&writer);
  if (total <= frame_size) return false;

  buffer[frame_size - 1] ^= 0xFF;  /* corrupt frame 1's CRC */

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  accumulating_reader_add_data(&reader, buffer, total);

  int valid_count = 0;
  frame_msg_info_t f;
  while (accumulating_reader_try_next(&reader, &f)) {
    if (f.valid) valid_count++;
  }

  frame_parser_diagnostics_t diag = accumulating_reader_diagnostics(&reader);
  return valid_count == 1 && diag.cnt_crc_failures == 1 &&
         diag.cnt_sync_recoveries == 1 && diag.cnt_failed_bytes == (uint32_t)frame_size;
}

/**
 * Buffer mode: sequence gaps are detected on frames consumed via add_data.
 */
static bool test_buffer_mode_seq_gap(void) {
  uint8_t buffer[2048];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_NETWORK_CONFIG, buffer, sizeof(buffer));
  size_t frame0_size = encode_network_frame(&writer, 0);
  size_t total = frame0_size + encode_network_frame(&writer, 5);  /* skips seq 1-4 */
  if (total <= frame0_size) return false;

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_NETWORK_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  accumulating_reader_add_data(&reader, buffer, total);

  int valid_count = 0;
  frame_msg_info_t f;
  while (accumulating_reader_try_next(&reader, &f)) {
    if (f.valid) valid_count++;
  }

  frame_parser_diagnostics_t diag = accumulating_reader_diagnostics(&reader);
  return valid_count == 2 && diag.cnt_seq_gaps == 1 && diag.cnt_crc_failures == 0;
}

/**
 * Sensor (minimal) profile buffer: an unknown msg_id after a valid start byte
 * triggers a resync scan to the next start byte instead of discarding the buffer.
 */
static bool test_sensor_buffer_unknown_msg_id_resync(void) {
  message_info_t info;
  if (!serialization_test_get_message_info(SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID, &info)) return false;

  uint8_t data[600];
  memset(data, 0, sizeof(data));
  /* [0x70][0xFF (unknown)] then a valid sensor frame [0x70][msg_id][payload@size] */
  data[0] = 0x70;
  data[1] = 0xFF;
  data[2] = 0x70;
  data[3] = SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID & 0xFF;
  size_t total = 4 + info.size;  /* zeroed payload is fine for framing validity */
  if (total > sizeof(data)) return false;

  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_SENSOR_CONFIG, data, total, serialization_test_get_message_info);

  bool saw_sync = false;
  int valid_count = 0;
  frame_msg_info_t f;
  while (buffer_reader_try_next(&reader, &f)) {
    if (f.valid) valid_count++;
    else if (f.status == FRAME_MSG_STATUS_SYNC_RECOVERY) saw_sync = true;
  }
  return saw_sync && valid_count == 1;
}

/**
 * IPC (no start bytes) buffer: an unknown msg_id advances one byte and the
 * following valid frame is still delivered.
 */
static bool test_ipc_buffer_unknown_msg_id(void) {
  message_info_t info;
  if (!serialization_test_get_message_info(SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID, &info)) return false;

  uint8_t data[600];
  memset(data, 0, sizeof(data));
  data[0] = 0xFF;  /* unknown msg_id */
  data[1] = SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID & 0xFF;
  size_t total = 2 + info.size;
  if (total > sizeof(data)) return false;

  buffer_reader_t reader;
  buffer_reader_init(&reader, &PROFILE_IPC_CONFIG, data, total, serialization_test_get_message_info);

  bool saw_sync = false;
  int valid_count = 0;
  frame_msg_info_t f;
  while (buffer_reader_try_next(&reader, &f)) {
    if (f.valid) valid_count++;
    else if (f.status == FRAME_MSG_STATUS_SYNC_RECOVERY) saw_sync = true;
  }
  return saw_sync && valid_count == 1;
}

/**
 * Split sweep: two back-to-back frames delivered intact when the byte stream is
 * split into two add_data chunks at every possible offset.
 */
static bool test_split_sweep_all_boundaries(void) {
  uint8_t buffer[2048];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  size_t frame_size = encode_standard_frame(&writer);
  size_t total = frame_size + encode_standard_frame(&writer);
  if (total <= frame_size) return false;

  for (size_t split = 1; split < total; split++) {
    uint8_t internal_buffer[1024];
    accumulating_reader_t reader;
    accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

    int valid_count = 0;
    frame_msg_info_t f;

    accumulating_reader_add_data(&reader, buffer, split);
    while (accumulating_reader_try_next(&reader, &f)) {
      if (f.valid) valid_count++;
    }
    accumulating_reader_add_data(&reader, buffer + split, total - split);
    while (accumulating_reader_try_next(&reader, &f)) {
      if (f.valid) valid_count++;
    }

    if (valid_count != 2) return false;
    if (accumulating_reader_has_partial(&reader)) return false;
  }
  return true;
}

/**
 * Streaming: two back-to-back frames are both decoded byte-by-byte.
 */
static bool test_streaming_two_frames(void) {
  uint8_t buffer[2048];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  size_t frame_size = encode_standard_frame(&writer);
  size_t total = frame_size + encode_standard_frame(&writer);
  if (total <= frame_size) return false;

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  int valid_count = 0;
  for (size_t i = 0; i < total; i++) {
    frame_msg_info_t r = accumulating_reader_push_byte(&reader, buffer[i]);
    if (r.valid) valid_count++;
  }
  return valid_count == 2;
}

/**
 * Buffer mode: a garbage tail that looks like a truncated frame start is saved
 * as a partial; the reader must resync inside the internal buffer and keep
 * delivering the frames that follow (livelock regression test).
 */
static bool test_buffer_mode_garbage_prefix_recovers(void) {
  uint8_t buffer[2048];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  size_t frame_size = encode_standard_frame(&writer);
  if (frame_size < 6) return false;

  uint8_t chunk1[2064];
  memcpy(chunk1, buffer, frame_size);
  chunk1[frame_size] = 0x90;      /* looks like a truncated frame start */
  chunk1[frame_size + 1] = 0xFF;
  size_t chunk1_len = frame_size + 2;

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  int valid_count = 0;
  bool saw_sync = false;
  frame_msg_info_t f;

  accumulating_reader_add_data(&reader, chunk1, chunk1_len);
  while (accumulating_reader_try_next(&reader, &f)) {
    if (f.valid) valid_count++;
    else if (f.status == FRAME_MSG_STATUS_SYNC_RECOVERY) saw_sync = true;
  }

  for (int i = 0; i < 3; i++) {
    accumulating_reader_add_data(&reader, buffer, frame_size);
    while (accumulating_reader_try_next(&reader, &f)) {
      if (f.valid) valid_count++;
      else if (f.status == FRAME_MSG_STATUS_SYNC_RECOVERY) saw_sync = true;
    }
  }

  return valid_count == 4 && saw_sync;
}

/**
 * Buffer mode: a corrupted length field claiming more bytes than the reader's
 * internal buffer can hold must not wedge the reader permanently
 * (livelock regression test).
 */
static bool test_buffer_mode_oversized_length_recovers(void) {
  uint8_t buffer[2048];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  size_t frame_size = encode_standard_frame(&writer);
  if (frame_size < 6) return false;

  /* Bogus header claiming a 255-byte payload — the total (261) exceeds the
   * 256-byte reader buffer, so this frame can never complete. */
  uint8_t bogus[4] = {0x90, 0x71, 0xFF,
                      (uint8_t)(SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID & 0xFF)};

  uint8_t internal_buffer[256];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  frame_msg_info_t f;
  accumulating_reader_add_data(&reader, bogus, sizeof(bogus));
  while (accumulating_reader_try_next(&reader, &f)) {}

  int valid_count = 0;
  size_t rounds = 256 / frame_size + 3;
  for (size_t i = 0; i < rounds; i++) {
    accumulating_reader_add_data(&reader, buffer, frame_size);
    while (accumulating_reader_try_next(&reader, &f)) {
      if (f.valid) valid_count++;
    }
  }
  if (valid_count < 1) return false;

  /* The reader must keep delivering fresh frames after recovery. */
  int probe_valid = 0;
  for (int i = 0; i < 3; i++) {
    accumulating_reader_add_data(&reader, buffer, frame_size);
    while (accumulating_reader_try_next(&reader, &f)) {
      if (f.valid) probe_valid++;
    }
  }
  return probe_valid >= 1;
}

/**
 * Diagnostics: an invalid (partial) result from AccumulatingReader::next()
 * still carries a diagnostics pointer, and it aliases the reader's own
 * counters (not a stale/zeroed snapshot).
 */
static bool test_buffer_mode_invalid_result_has_diagnostics(void) {
  uint8_t buffer[1024];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  size_t frame_size = encode_standard_frame(&writer);
  if (frame_size < 10) return false;

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  accumulating_reader_add_data(&reader, buffer, frame_size / 2);
  frame_msg_info_t result = accumulating_reader_next(&reader);

  return !result.valid && result.diagnostics != NULL &&
         result.diagnostics == &reader.diagnostics;
}

/**
 * FrameMsgStatus: push_byte() returns WAITING_FOR_START before any start
 * byte has been seen.
 */
static bool test_status_waiting_for_start(void) {
  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  /* 0x42 is not the start byte (0x90); parser stays in waiting state. */
  frame_msg_info_t result = accumulating_reader_push_byte(&reader, 0x42);
  return result.status == FRAME_MSG_STATUS_WAITING_FOR_START;
}

/**
 * FrameMsgStatus: push_byte() returns COLLECTING once a valid start byte is
 * in progress.
 */
static bool test_status_collecting(void) {
  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  /* 0x90 is startByte1 -> move to LookingForStart2. */
  frame_msg_info_t result = accumulating_reader_push_byte(&reader, 0x90);
  return result.status == FRAME_MSG_STATUS_COLLECTING;
}

/**
 * FrameMsgStatus: push_byte() returns CRC_FAILURE when a complete frame has
 * a bad CRC.
 */
static bool test_status_crc_failure(void) {
  uint8_t buffer[1024];
  buffer_writer_t writer;
  buffer_writer_init(&writer, &PROFILE_STANDARD_CONFIG, buffer, sizeof(buffer));
  size_t frame_size = encode_standard_frame(&writer);
  if (frame_size < 4) return false;

  buffer[frame_size - 1] ^= 0xFF;

  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);
  frame_msg_info_t result = {0};
  for (size_t i = 0; i < frame_size; i++) {
    result = accumulating_reader_push_byte(&reader, buffer[i]);
  }
  return result.status == FRAME_MSG_STATUS_CRC_FAILURE;
}

/**
 * FrameMsgStatus: push_byte() returns SYNC_RECOVERY when the parser is
 * forced to resync.
 */
static bool test_status_sync_recovery(void) {
  uint8_t internal_buffer[1024];
  accumulating_reader_t reader;
  accumulating_reader_init(&reader, &PROFILE_STANDARD_CONFIG, internal_buffer, sizeof(internal_buffer), serialization_test_get_message_info);

  accumulating_reader_push_byte(&reader, 0x90);  /* valid startByte1 */
  /* 0x42 is neither startByte2 (0xAB) nor startByte1 (0x90) -- triggers resync. */
  frame_msg_info_t result = accumulating_reader_push_byte(&reader, 0x42);
  return result.status == FRAME_MSG_STATUS_SYNC_RECOVERY;
}

// Test function pointer type
typedef bool (*TestFunc)(void);

// Test case structure
typedef struct {
  const char* name;
  TestFunc func;
} TestCase;

int main(void) {
  printf("\n========================================\n");
  printf("NEGATIVE TESTS - C Parser\n");
  printf("========================================\n\n");
  
  // Define test matrix
  TestCase tests[] = {
    {"Buffer mode: CRC failure counters", test_buffer_mode_crc_counters},
    {"Buffer mode: Sequence gap counted", test_buffer_mode_seq_gap},
    {"Buffer mode: garbage prefix partial recovers", test_buffer_mode_garbage_prefix_recovers},
    {"Buffer mode: oversized length recovers", test_buffer_mode_oversized_length_recovers},
    {"Buffer mode: invalid result carries diagnostics", test_buffer_mode_invalid_result_has_diagnostics},
    {"Buffer mode: recovers after CRC failure", test_buffer_mode_recovers_after_crc_failure},
    {"Buffer reader: skips CRC-failed frame", test_buffer_reader_skips_crc_failure},
    {"Bulk profile: Corrupted CRC", test_bulk_profile_corrupted_crc},
    {"Bulk profile: Corrupted pkg_id", test_bulk_corrupted_pkg_id},
    {"Bulk profile: Corrupted msg_id low byte", test_bulk_corrupted_msg_id_low_byte},
    {"Corrupted CRC detection", test_corrupted_crc},
    {"Corrupted length field detection", test_corrupted_length},
    {"Cross-package message rejection", test_cross_package_rejection},
    {"Diagnostics: CRC failure counter", test_diagnostic_crc_failure},
    {"Diagnostics: Length error counter", test_diagnostic_len_error},
    {"Diagnostics: Reset diagnostics", test_diagnostic_reset},
    {"Diagnostics: Sequence gap counter", test_diagnostic_seq_gap},
    {"Diagnostics: Sync recovery counter", test_diagnostic_sync_recovery},
    {"Invalid message ID rejection", test_invalid_msg_id},
    {"Invalid start bytes detection", test_invalid_start_bytes},
    {"IPC buffer: unknown msg_id advances one byte", test_ipc_buffer_unknown_msg_id},
    {"Minimal profile: Truncated frame", test_minimal_profile_truncated_frame},
    {"Multiple frames: CRC error then valid frame", test_crc_error_then_valid_frame},
    {"Multiple frames: Corrupted middle frame", test_multiple_corrupted_frames},
    {"Network profile: Corrupted pkg_id", test_network_corrupted_pkg_id},
    {"Network profile: SysId/CompId corruption", test_network_sysid_compid},
    {"Partial frame across buffer boundary", test_partial_frame_boundary},
    {"Sensor buffer: unknown msg_id resync", test_sensor_buffer_unknown_msg_id_resync},
    {"Split sweep: two frames at every boundary", test_split_sweep_all_boundaries},
    {"Split-buffer: CRC error status preserved", test_split_buffer_crc_error_status},
    {"TryNext drain: CRC/resync + valid", test_try_next_drain_contract},
    {"TryNext partial pending contract", test_try_next_partial_pending_contract},
    {"Status: COLLECTING during frame reception", test_status_collecting},
    {"Status: CRC_FAILURE on bad checksum", test_status_crc_failure},
    {"Status: SYNC_RECOVERY on forced resync", test_status_sync_recovery},
    {"Status: WAITING_FOR_START before first byte", test_status_waiting_for_start},
    {"Stream mode: recovers after garbage prefix", test_stream_recovers_after_garbage},
    {"Streaming: Corrupted CRC detection", test_streaming_corrupted_crc},
    {"Streaming: Garbage data handling", test_streaming_garbage},
    {"Streaming: two frames byte-by-byte", test_streaming_two_frames},
    {"Truncated frame detection", test_truncated_frame},
    {"Zero-length buffer handling", test_zero_length_buffer}
  };
  
  int num_tests = sizeof(tests) / sizeof(tests[0]);
  
  printf("Test Results Matrix:\n\n");
  printf("%-50s %6s\n", "Test Name", "Result");
  printf("%-50s %6s\n", "==================================================", "======");
  
  // Run all tests from the matrix
  for (int i = 0; i < num_tests; i++) {
    tests_run++;
    bool passed = tests[i].func();
    
    printf("%-50s %6s\n", tests[i].name, passed ? "PASS" : "FAIL");
    
    if (passed) {
      tests_passed++;
    } else {
      tests_failed++;
    }
  }
  
  printf("\n========================================\n");
  printf("Summary: %d/%d tests passed\n", tests_passed, tests_run);
  printf("========================================\n\n");
  
  return tests_failed > 0 ? 1 : 0;
}
