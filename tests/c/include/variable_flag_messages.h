/**
 * Variable flag truncation test data definitions (header-only).
 * Tests that messages with variable=true properly truncate unused array space.
 */

#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "../../generated/c/serialization_test.structframe.h"
#include "test_harness.h"

/* ============================================================================
 * Message count and order
 * ============================================================================ */

#define VAR_FLAG_MESSAGE_COUNT 7

/* Index tracking for encoding/validation */
static size_t var_non_var_idx = 0;
static size_t var_var_idx = 0;
static size_t var_nested_idx = 0;
static size_t var_multiple_idx = 0;
static size_t var_mixed_idx = 0;
static size_t var_env_field_order_idx = 0;
static size_t var_env_msgid_idx = 0;

/* Message ID order array */
static const uint16_t var_flag_msg_id_order[VAR_FLAG_MESSAGE_COUNT] = {
    SERIALIZATION_TEST_TRUNCATION_TEST_NON_VARIABLE_MSG_ID,     /* 0: Non-variable message */
    SERIALIZATION_TEST_TRUNCATION_TEST_VARIABLE_MSG_ID,         /* 1: Variable message */
    SERIALIZATION_TEST_NESTED_VARIABLE_MESSAGE_MSG_ID,          /* 2: Nested variable message */
    SERIALIZATION_TEST_VARIABLE_MULTIPLE_ARRAYS_MSG_ID,         /* 3: Multiple bounded arrays */
    SERIALIZATION_TEST_VARIABLE_MIXED_FIELDS_MSG_ID,            /* 4: Mixed fixed + variable fields */
    SERIALIZATION_TEST_VARIABLE_ENVELOPE_MESSAGE_MSG_ID,        /* 5: Variable + field_order oneof */
    SERIALIZATION_TEST_VARIABLE_ENVELOPE_MSG_ID_MESSAGE_MSG_ID, /* 6: Variable + msgid oneof */
};

static inline const uint16_t* var_flag_get_msg_id_order(void) { return var_flag_msg_id_order; }

/* ============================================================================
 * Helper functions to create messages
 * ============================================================================ */

static inline SerializationTestTruncationTestNonVariable create_non_variable_1_3_filled(void) {
  SerializationTestTruncationTestNonVariable msg;
  memset(&msg, 0, sizeof(msg));
  msg.sequence_id = 0xDEADBEEF;

  /* Fill 1/3 of the array (67 out of 200 elements) */
  for (uint8_t i = 0; i < 67; i++) {
    msg.data_array.data[i] = i;
  }
  msg.data_array.count = 67;

  msg.footer = 0xCAFE;
  return msg;
}

static inline SerializationTestTruncationTestVariable create_variable_1_3_filled(void) {
  SerializationTestTruncationTestVariable msg;
  memset(&msg, 0, sizeof(msg));
  msg.sequence_id = 0xDEADBEEF;

  /* Fill 1/3 of the array (67 out of 200 elements) */
  for (uint8_t i = 0; i < 67; i++) {
    msg.data_array.data[i] = i;
  }
  msg.data_array.count = 67;

  msg.footer = 0xCAFE;
  return msg;
}

static inline SerializationTestNestedVariableMessage create_nested_variable(void) {
  SerializationTestNestedVariableMessage msg;
  memset(&msg, 0, sizeof(msg));
  msg.sequence = 0x12345678;

  /* Nested payload: id=7, label="Hello" (5 chars), samples=[10,20,30] (3 elements) */
  msg.payload.id = 7;
  msg.payload.label.length = 5;
  memcpy(msg.payload.label.data, "Hello", 5);
  msg.payload.samples.count = 3;
  msg.payload.samples.data[0] = 10;
  msg.payload.samples.data[1] = 20;
  msg.payload.samples.data[2] = 30;

  /* Top-level variable string */
  const char* desc = "nested variable test";
  msg.description.length = (uint8_t)strlen(desc);
  memcpy(msg.description.data, desc, msg.description.length);

  return msg;
}

static inline SerializationTestVariableMultipleArrays create_multiple_arrays(void) {
  SerializationTestVariableMultipleArrays msg;
  memset(&msg, 0, sizeof(msg));
  msg.type = 5;

  /* readings: 3 out of 50 elements */
  msg.readings.count = 3;
  msg.readings.data[0] = 100;
  msg.readings.data[1] = 200;
  msg.readings.data[2] = 300;

  /* values: 2 out of 25 elements */
  msg.values.count = 2;
  msg.values.data[0] = 1.5f;
  msg.values.data[1] = 2.5f;

  /* label: 17 out of 64 chars */
  const char* lbl = "multi arrays test";
  msg.label.length = (uint8_t)strlen(lbl);
  memcpy(msg.label.data, lbl, msg.label.length);

  return msg;
}

static inline SerializationTestVariableMixedFields create_mixed_fields(void) {
  SerializationTestVariableMixedFields msg;
  memset(&msg, 0, sizeof(msg));
  msg.fixed_id = 0xABCD1234;
  msg.fixed_value = 3.14f;
  memcpy(msg.fixed_name, "DeviceName", 10); /* 10 chars in 16-byte fixed field */

  /* variable_data: 5 out of 100 elements */
  msg.variable_data.count = 5;
  msg.variable_data.data[0] = 1000;
  msg.variable_data.data[1] = 2000;
  msg.variable_data.data[2] = 3000;
  msg.variable_data.data[3] = 4000;
  msg.variable_data.data[4] = 5000;

  /* variable_desc: 17 out of 128 chars */
  const char* vd = "mixed fields test";
  msg.variable_desc.length = (uint8_t)strlen(vd);
  memcpy(msg.variable_desc.data, vd, msg.variable_desc.length);

  return msg;
}

static inline SerializationTestVariableEnvelopeMessage create_variable_envelope_field_order(void) {
  SerializationTestVariableEnvelopeMessage msg;
  memset(&msg, 0, sizeof(msg));
  msg.priority = 7;
  msg.payload_discriminator = SERIALIZATION_TEST_VARIABLE_ENVELOPE_MESSAGE_PAYLOAD_FIELD_PAYLOAD_A;
  msg.payload.payload_a.code = 0x42;
  msg.payload.payload_a.value = 0x1234;
  return msg;
}

static inline SerializationTestVariableEnvelopeMsgIdMessage create_variable_envelope_msgid(void) {
  SerializationTestVariableEnvelopeMsgIdMessage msg;
  memset(&msg, 0, sizeof(msg));
  msg.priority = 3;
  msg.payload_discriminator = SERIALIZATION_TEST_BASIC_TYPES_MESSAGE_MSG_ID;
  msg.payload.basic.flag = true;
  msg.payload.basic.small_uint = 0xAB;
  msg.payload.basic.medium_uint = 0xCDEF;
  msg.payload.basic.regular_uint = 0x12345678U;
  return msg;
}

/* ============================================================================
 * Typed message arrays
 * ============================================================================ */

static inline const SerializationTestTruncationTestNonVariable* get_non_variable_messages(void) {
  static SerializationTestTruncationTestNonVariable messages[1];
  static bool initialized = false;
  if (!initialized) {
    messages[0] = create_non_variable_1_3_filled();
    initialized = true;
  }
  return messages;
}

static inline const SerializationTestTruncationTestVariable* get_variable_messages(void) {
  static SerializationTestTruncationTestVariable messages[1];
  static bool initialized = false;
  if (!initialized) {
    messages[0] = create_variable_1_3_filled();
    initialized = true;
  }
  return messages;
}

static inline const SerializationTestNestedVariableMessage* get_nested_variable_messages(void) {
  static SerializationTestNestedVariableMessage messages[1];
  static bool initialized = false;
  if (!initialized) {
    messages[0] = create_nested_variable();
    initialized = true;
  }
  return messages;
}

static inline const SerializationTestVariableMultipleArrays* get_multiple_arrays_messages(void) {
  static SerializationTestVariableMultipleArrays messages[1];
  static bool initialized = false;
  if (!initialized) {
    messages[0] = create_multiple_arrays();
    initialized = true;
  }
  return messages;
}

static inline const SerializationTestVariableMixedFields* get_mixed_fields_messages(void) {
  static SerializationTestVariableMixedFields messages[1];
  static bool initialized = false;
  if (!initialized) {
    messages[0] = create_mixed_fields();
    initialized = true;
  }
  return messages;
}

static inline const SerializationTestVariableEnvelopeMessage* get_variable_envelope_field_order_messages(void) {
  static SerializationTestVariableEnvelopeMessage messages[1];
  static bool initialized = false;
  if (!initialized) {
    messages[0] = create_variable_envelope_field_order();
    initialized = true;
  }
  return messages;
}

static inline const SerializationTestVariableEnvelopeMsgIdMessage* get_variable_envelope_msgid_messages(void) {
  static SerializationTestVariableEnvelopeMsgIdMessage messages[1];
  static bool initialized = false;
  if (!initialized) {
    messages[0] = create_variable_envelope_msgid();
    initialized = true;
  }
  return messages;
}

/* ============================================================================
 * Encoder helper - writes messages in order using index tracking
 * ============================================================================ */

static inline size_t var_flag_encode_message(buffer_writer_t* writer, size_t index) {
  uint16_t msg_id = var_flag_msg_id_order[index];

  if (msg_id == SERIALIZATION_TEST_TRUNCATION_TEST_NON_VARIABLE_MSG_ID) {
    const SerializationTestTruncationTestNonVariable* msg = &get_non_variable_messages()[var_non_var_idx++];
    size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), (const uint8_t*)msg, sizeof(*msg), 0, 0, 0,
                                         0, SERIALIZATION_TEST_TRUNCATION_TEST_NON_VARIABLE_MAGIC1,
                                         SERIALIZATION_TEST_TRUNCATION_TEST_NON_VARIABLE_MAGIC2);
    printf("MSG1: %zu bytes (payload=%zu, no truncation)\n", written, sizeof(*msg));
    return written;
  } else if (msg_id == SERIALIZATION_TEST_TRUNCATION_TEST_VARIABLE_MSG_ID) {
    const SerializationTestTruncationTestVariable* msg = &get_variable_messages()[var_var_idx++];
/* Variable message: use pack_variable if profile has length field */
#ifdef SERIALIZATION_TEST_TRUNCATION_TEST_VARIABLE_IS_VARIABLE
    if (writer->config->payload.has_length) {
      static uint8_t pack_buffer[SERIALIZATION_TEST_TRUNCATION_TEST_VARIABLE_MAX_SIZE];
      size_t packed_size = SerializationTestTruncationTestVariable_serialize_variable(msg, pack_buffer);
      size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), pack_buffer, packed_size, 0, 0, 0, 0,
                                           SERIALIZATION_TEST_TRUNCATION_TEST_VARIABLE_MAGIC1,
                                           SERIALIZATION_TEST_TRUNCATION_TEST_VARIABLE_MAGIC2);
      printf("MSG2: %zu bytes (payload=%zu, TRUNCATED)\n", written, packed_size);
      return written;
    }
#endif
    size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), (const uint8_t*)msg, sizeof(*msg), 0, 0, 0,
                                         0, SERIALIZATION_TEST_TRUNCATION_TEST_VARIABLE_MAGIC1,
                                         SERIALIZATION_TEST_TRUNCATION_TEST_VARIABLE_MAGIC2);
    printf("MSG2: %zu bytes (payload=%zu, TRUNCATED)\n", written, sizeof(*msg));
    return written;
  } else if (msg_id == SERIALIZATION_TEST_NESTED_VARIABLE_MESSAGE_MSG_ID) {
    const SerializationTestNestedVariableMessage* msg = &get_nested_variable_messages()[var_nested_idx++];
/* Nested variable message: use serialize_variable if profile has length field */
#ifdef SERIALIZATION_TEST_NESTED_VARIABLE_MESSAGE_IS_VARIABLE
    if (writer->config->payload.has_length) {
      static uint8_t pack_buffer[SERIALIZATION_TEST_NESTED_VARIABLE_MESSAGE_MAX_SIZE];
      size_t packed_size = SerializationTestNestedVariableMessage_serialize_variable(msg, pack_buffer);
      size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), pack_buffer, packed_size, 0, 0, 0, 0,
                                           SERIALIZATION_TEST_NESTED_VARIABLE_MESSAGE_MAGIC1,
                                           SERIALIZATION_TEST_NESTED_VARIABLE_MESSAGE_MAGIC2);
      printf("MSG3: %zu bytes (payload=%zu, TRUNCATED nested)\n", written, packed_size);
      return written;
    }
#endif
    size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), (const uint8_t*)msg, sizeof(*msg), 0, 0, 0,
                                         0, SERIALIZATION_TEST_NESTED_VARIABLE_MESSAGE_MAGIC1,
                                         SERIALIZATION_TEST_NESTED_VARIABLE_MESSAGE_MAGIC2);
    printf("MSG3: %zu bytes (payload=%zu, TRUNCATED nested)\n", written, sizeof(*msg));
    return written;
  } else if (msg_id == SERIALIZATION_TEST_VARIABLE_MULTIPLE_ARRAYS_MSG_ID) {
    const SerializationTestVariableMultipleArrays* msg = &get_multiple_arrays_messages()[var_multiple_idx++];
#ifdef SERIALIZATION_TEST_VARIABLE_MULTIPLE_ARRAYS_IS_VARIABLE
    if (writer->config->payload.has_length) {
      static uint8_t pack_buffer[SERIALIZATION_TEST_VARIABLE_MULTIPLE_ARRAYS_MAX_SIZE];
      size_t packed_size = SerializationTestVariableMultipleArrays_serialize_variable(msg, pack_buffer);
      size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), pack_buffer, packed_size, 0, 0, 0, 0,
                                           SERIALIZATION_TEST_VARIABLE_MULTIPLE_ARRAYS_MAGIC1,
                                           SERIALIZATION_TEST_VARIABLE_MULTIPLE_ARRAYS_MAGIC2);
      printf("MSG4: %zu bytes (payload=%zu, TRUNCATED multiple arrays)\n", written, packed_size);
      return written;
    }
#endif
    size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), (const uint8_t*)msg, sizeof(*msg), 0, 0, 0,
                                         0, SERIALIZATION_TEST_VARIABLE_MULTIPLE_ARRAYS_MAGIC1,
                                         SERIALIZATION_TEST_VARIABLE_MULTIPLE_ARRAYS_MAGIC2);
    printf("MSG4: %zu bytes (payload=%zu, TRUNCATED multiple arrays)\n", written, sizeof(*msg));
    return written;
  } else if (msg_id == SERIALIZATION_TEST_VARIABLE_MIXED_FIELDS_MSG_ID) {
    const SerializationTestVariableMixedFields* msg = &get_mixed_fields_messages()[var_mixed_idx++];
#ifdef SERIALIZATION_TEST_VARIABLE_MIXED_FIELDS_IS_VARIABLE
    if (writer->config->payload.has_length) {
      static uint8_t pack_buffer[SERIALIZATION_TEST_VARIABLE_MIXED_FIELDS_MAX_SIZE];
      size_t packed_size = SerializationTestVariableMixedFields_serialize_variable(msg, pack_buffer);
      size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), pack_buffer, packed_size, 0, 0, 0, 0,
                                           SERIALIZATION_TEST_VARIABLE_MIXED_FIELDS_MAGIC1,
                                           SERIALIZATION_TEST_VARIABLE_MIXED_FIELDS_MAGIC2);
      printf("MSG5: %zu bytes (payload=%zu, TRUNCATED mixed fields)\n", written, packed_size);
      return written;
    }
#endif
    size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), (const uint8_t*)msg, sizeof(*msg), 0, 0, 0,
                                         0, SERIALIZATION_TEST_VARIABLE_MIXED_FIELDS_MAGIC1,
                                         SERIALIZATION_TEST_VARIABLE_MIXED_FIELDS_MAGIC2);
    printf("MSG5: %zu bytes (payload=%zu, TRUNCATED mixed fields)\n", written, sizeof(*msg));
    return written;
  } else if (msg_id == SERIALIZATION_TEST_VARIABLE_ENVELOPE_MESSAGE_MSG_ID) {
    const SerializationTestVariableEnvelopeMessage* msg =
        &get_variable_envelope_field_order_messages()[var_env_field_order_idx++];
#ifdef SERIALIZATION_TEST_VARIABLE_ENVELOPE_MESSAGE_IS_VARIABLE
    if (writer->config->payload.has_length) {
      static uint8_t pack_buffer[SERIALIZATION_TEST_VARIABLE_ENVELOPE_MESSAGE_MAX_SIZE];
      size_t packed_size = SerializationTestVariableEnvelopeMessage_serialize_variable(msg, pack_buffer);
      size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), pack_buffer, packed_size, 0, 0, 0, 0,
                                           SERIALIZATION_TEST_VARIABLE_ENVELOPE_MESSAGE_MAGIC1,
                                           SERIALIZATION_TEST_VARIABLE_ENVELOPE_MESSAGE_MAGIC2);
      printf("MSG6: %zu bytes (payload=%zu, envelope field_order oneof)\n", written, packed_size);
      return written;
    }
#endif
    size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), (const uint8_t*)msg, sizeof(*msg), 0, 0, 0,
                                         0, SERIALIZATION_TEST_VARIABLE_ENVELOPE_MESSAGE_MAGIC1,
                                         SERIALIZATION_TEST_VARIABLE_ENVELOPE_MESSAGE_MAGIC2);
    printf("MSG6: %zu bytes (payload=%zu, envelope field_order oneof)\n", written, sizeof(*msg));
    return written;
  } else if (msg_id == SERIALIZATION_TEST_VARIABLE_ENVELOPE_MSG_ID_MESSAGE_MSG_ID) {
    const SerializationTestVariableEnvelopeMsgIdMessage* msg =
        &get_variable_envelope_msgid_messages()[var_env_msgid_idx++];
#ifdef SERIALIZATION_TEST_VARIABLE_ENVELOPE_MSG_ID_MESSAGE_IS_VARIABLE
    if (writer->config->payload.has_length) {
      static uint8_t pack_buffer[SERIALIZATION_TEST_VARIABLE_ENVELOPE_MSG_ID_MESSAGE_MAX_SIZE];
      size_t packed_size = SerializationTestVariableEnvelopeMsgIdMessage_serialize_variable(msg, pack_buffer);
      size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), pack_buffer, packed_size, 0, 0, 0, 0,
                                           SERIALIZATION_TEST_VARIABLE_ENVELOPE_MSG_ID_MESSAGE_MAGIC1,
                                           SERIALIZATION_TEST_VARIABLE_ENVELOPE_MSG_ID_MESSAGE_MAGIC2);
      printf("MSG7: %zu bytes (payload=%zu, envelope msgid oneof)\n", written, packed_size);
      return written;
    }
#endif
    size_t written = buffer_writer_write(writer, (uint8_t)(msg_id & 0xFF), (const uint8_t*)msg, sizeof(*msg), 0, 0, 0,
                                         0, SERIALIZATION_TEST_VARIABLE_ENVELOPE_MSG_ID_MESSAGE_MAGIC1,
                                         SERIALIZATION_TEST_VARIABLE_ENVELOPE_MSG_ID_MESSAGE_MAGIC2);
    printf("MSG7: %zu bytes (payload=%zu, envelope msgid oneof)\n", written, sizeof(*msg));
    return written;
  }

  return 0;
}

/* ============================================================================
 * Validator helper - validates decoded messages against expected data
 * ============================================================================ */

static inline bool var_flag_validate_message(uint16_t msg_id, const uint8_t* data, size_t size, size_t* index) {
  (void)index; /* Not used for variable flag tests - index tracking via static vars */

  if (msg_id == SERIALIZATION_TEST_TRUNCATION_TEST_NON_VARIABLE_MSG_ID) {
    const SerializationTestTruncationTestNonVariable* expected = &get_non_variable_messages()[var_non_var_idx++];
    SerializationTestTruncationTestNonVariable decoded;
    if (SerializationTestTruncationTestNonVariable_deserialize(data, size, &decoded) == 0) return false;
    return SerializationTestTruncationTestNonVariable_equals(&decoded, expected);
  } else if (msg_id == SERIALIZATION_TEST_TRUNCATION_TEST_VARIABLE_MSG_ID) {
    const SerializationTestTruncationTestVariable* expected = &get_variable_messages()[var_var_idx++];
    SerializationTestTruncationTestVariable decoded;
    if (SerializationTestTruncationTestVariable_deserialize(data, size, &decoded) == 0) return false;
    return SerializationTestTruncationTestVariable_equals(&decoded, expected);
  } else if (msg_id == SERIALIZATION_TEST_NESTED_VARIABLE_MESSAGE_MSG_ID) {
    const SerializationTestNestedVariableMessage* expected = &get_nested_variable_messages()[var_nested_idx++];
    SerializationTestNestedVariableMessage decoded;
    if (SerializationTestNestedVariableMessage_deserialize(data, size, &decoded) == 0) return false;
    return SerializationTestNestedVariableMessage_equals(&decoded, expected);
  } else if (msg_id == SERIALIZATION_TEST_VARIABLE_MULTIPLE_ARRAYS_MSG_ID) {
    const SerializationTestVariableMultipleArrays* expected = &get_multiple_arrays_messages()[var_multiple_idx++];
    SerializationTestVariableMultipleArrays decoded;
    if (SerializationTestVariableMultipleArrays_deserialize(data, size, &decoded) == 0) return false;
    return SerializationTestVariableMultipleArrays_equals(&decoded, expected);
  } else if (msg_id == SERIALIZATION_TEST_VARIABLE_MIXED_FIELDS_MSG_ID) {
    const SerializationTestVariableMixedFields* expected = &get_mixed_fields_messages()[var_mixed_idx++];
    SerializationTestVariableMixedFields decoded;
    if (SerializationTestVariableMixedFields_deserialize(data, size, &decoded) == 0) return false;
    return SerializationTestVariableMixedFields_equals(&decoded, expected);
  } else if (msg_id == SERIALIZATION_TEST_VARIABLE_ENVELOPE_MESSAGE_MSG_ID) {
    const SerializationTestVariableEnvelopeMessage* expected =
        &get_variable_envelope_field_order_messages()[var_env_field_order_idx++];
    SerializationTestVariableEnvelopeMessage decoded;
    if (SerializationTestVariableEnvelopeMessage_deserialize(data, size, &decoded) == 0) return false;
    return SerializationTestVariableEnvelopeMessage_equals(&decoded, expected);
  } else if (msg_id == SERIALIZATION_TEST_VARIABLE_ENVELOPE_MSG_ID_MESSAGE_MSG_ID) {
    const SerializationTestVariableEnvelopeMsgIdMessage* expected =
        &get_variable_envelope_msgid_messages()[var_env_msgid_idx++];
    SerializationTestVariableEnvelopeMsgIdMessage decoded;
    if (SerializationTestVariableEnvelopeMsgIdMessage_deserialize(data, size, &decoded) == 0) return false;
    return SerializationTestVariableEnvelopeMsgIdMessage_equals(&decoded, expected);
  }

  return false;
}

/* ============================================================================
 * Reset state
 * ============================================================================ */

static inline void var_flag_reset_state(void) {
  var_non_var_idx = 0;
  var_var_idx = 0;
  var_nested_idx = 0;
  var_multiple_idx = 0;
  var_mixed_idx = 0;
  var_env_field_order_idx = 0;
  var_env_msgid_idx = 0;
}

/* ============================================================================
 * Supports format check
 * ============================================================================ */

static inline bool var_flag_supports_format(const char* format) { return strcmp(format, "bulk") == 0; }

/* ============================================================================
 * Test configuration
 * ============================================================================ */

static const test_config_t var_flag_test_config = {
    .message_count = VAR_FLAG_MESSAGE_COUNT,
    .buffer_size = 4096,
    .formats_help = "bulk",
    .test_name = "Variable C",
    .get_msg_id_order = var_flag_get_msg_id_order,
    .encode_message = var_flag_encode_message,
    .validate_message = var_flag_validate_message,
    .reset_state = var_flag_reset_state,
    .get_message_info = serialization_test_get_message_info,
    .supports_format = var_flag_supports_format,
};
