#!/usr/bin/env python3
# kate: replace-tabs on; indent-width 4;
"""
JavaScript code generator for struct-frame.

This module generates human-readable JavaScript code for struct serialization.
It reuses the shared TypeScript/JavaScript base module for common logic
but outputs JavaScript syntax (CommonJS) instead of TypeScript.
"""

from struct_frame import version, NamingStyleC, pascal_case, build_enum_leading_comments, build_enum_values, get_discriminator_enum_name, build_discriminator_enum_values
from struct_frame.base import format_file_docs
from struct_frame import literals as _lit
from struct_frame.ts_js_base import (
    common_types,
    common_typed_array_methods,
    BaseFieldGen,
    to_camel_case,
    needs_default_bytes,
    field_props_literal,
    ts_default_bytes_literal,
    # New class-based generation utilities
    TYPE_SIZES,
    WRITE_METHODS,
    READ_ARRAY_METHODS,
    WRITE_ARRAY_METHODS,
    BUFFER_READ_METHODS,
    BUFFER_WRITE_METHODS,
    calculate_field_layout,
)

_style_c = NamingStyleC()

# Use shared type mappings
js_types = common_types
js_typed_array_methods = common_typed_array_methods


class EnumJsGen():
    @staticmethod
    def generate(field, package_name):
        result = build_enum_leading_comments(field.comments)

        # Use short name without package prefix
        enum_name = field.name
        result += 'const %s = Object.freeze({\n' % enum_name

        def js_comment_formatter(comments):
            return ['  ' + c for c in comments]

        enum_values = build_enum_values(
            field, _style_c,
            value_generator=lambda d, _, val, comma: f'  {pascal_case(d)}: {val}{comma}',
            comment_formatter=js_comment_formatter,
            skip_trailing_comma=True
        )

        result += '\n'.join(enum_values)
        result += '\n});\n'
        result += 'module.exports.%s = %s;' % (enum_name, enum_name)

        return result
    
    @staticmethod
    def generate_for_message(field, msg_name):
        """Generate a prefixed frozen object for a message-nested enum in JavaScript.

        JavaScript can't nest enums inside objects, so the enum is emitted
        at module scope with a prefixed name: MsgNameEnumName.
        """
        result = build_enum_leading_comments(field.comments)
        enum_name = f'{msg_name}{field.name}'
        result += f'const {enum_name} = Object.freeze({{\n'

        entries = list(field.data.items())
        for i, (entry_name, (value, comments)) in enumerate(entries):
            for c in comments:
                result += f'  // {c}\n'
            comma = ',' if i < len(entries) - 1 else ''
            result += f'  {pascal_case(entry_name)}: {value}{comma}\n'

        result += '});\n'
        result += f'module.exports.{enum_name} = {enum_name};'
        return result

    @staticmethod
    def generate_discriminator_enum(oneof, msg_name):
        """Generate a discriminator enum for field_order oneofs in JavaScript."""
        if not oneof.auto_discriminator or oneof.discriminator_type != "field_order":
            return ''

        enum_name = get_discriminator_enum_name(oneof, msg_name)

        def none_entry():
            return '  None: 0,'

        def field_entry(field_name, field_order, is_last):
            comma = '' if is_last else ','
            return f'  {pascal_case(field_name)}: {field_order}{comma}'

        lines = build_discriminator_enum_values(oneof, none_entry, field_entry)
        result = f'/** Discriminator enum for {msg_name}.{oneof.name} oneof */\n'
        result += f'const {enum_name} = Object.freeze({{\n'
        result += '\n'.join(lines) + '\n'
        result += f'}});\n'
        result += f'module.exports.{enum_name} = {enum_name};\n'
        return result

    @staticmethod
    def get_discriminator_enum_name(oneof, msg_name):
        """Get the enum type name for a field_order discriminator."""
        return get_discriminator_enum_name(oneof, msg_name)


class FieldJsGen():
    """JavaScript field generator using shared base logic."""

    @staticmethod
    def generate(field, package_name):
        """Generate JavaScript field definition using shared base."""
        return BaseFieldGen.generate(
            field, package_name, js_types, js_typed_array_methods
        )


# ---------------------------------------------------------------------------
#                   Generation of messages (structures)
# ---------------------------------------------------------------------------


class MessageJsGen():
    @staticmethod
    def generate(msg, package_name, package=None):
        leading_comment = msg.comments

        result = ''
        if leading_comment:
            for c in msg.comments:
                result += '%s\n' % c

        package_msg_name = '%s%s' % (package_name, msg.name)

        result += "const %s = new Struct('%s')" % (
            package_msg_name, package_msg_name)
        
        # Add message ID if present
        if msg.id is not None:
            result += '.msgId(%d)' % msg.id

        result += '\n'

        if not msg.fields and not msg.oneofs:
            # Empty structs are not allowed in C standard.
            # Therefore add a dummy field if an empty message occurs.
            result += "    .UInt8('dummy_field');"

        # Generate regular fields
        result += '\n'.join([FieldJsGen.generate(f, package_name)
                            for key, f in msg.fields.items()])
        
        # Generate oneofs - add discriminator and allocate union size
        for key, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    # Use UInt16LE since message IDs can be up to 65535
                    result += f"\n    .UInt16LE('{to_camel_case(oneof.name)}Discriminator')"
                else:  # field_order
                    # Use UInt8 since field order is 1-based index
                    result += f"\n    .UInt8('{to_camel_case(oneof.name)}Discriminator')"
            # Allocate space for the union (largest member size)
            # Use a byte array to represent the union storage
            result += f"\n    .ByteArray('{to_camel_case(oneof.name)}Data', {oneof.size})"
        
        result += '\n    .compile();\n'
        result += 'module.exports.%s = %s;\n' % (package_msg_name, package_msg_name)

        return result + '\n'

    @staticmethod
    def get_initializer(msg, null_init):
        if not msg.fields:
            return '{0}'

        parts = []
        for field in msg.fields:
            parts.append(field.get_initializer(null_init))
        return '{' + ', '.join(parts) + '}'


class MessageJsClassGen():
    """Generate JavaScript message classes that extend MessageBase."""
    
    @staticmethod
    def generate(msg, package_name, package, packages, equality=False):
        """Generate a class-based message definition."""
        leading_comment = msg.comments
        result = ''
        if leading_comment:
            for c in msg.comments:
                result += '%s\n' % c

        package_msg_name = msg.name
        
        # Calculate field layout with offsets
        fields = calculate_field_layout(msg, package, packages)
        total_size = msg.size
        
        # Generate class declaration
        result += f'class {package_msg_name} extends MessageBase {{\n'
        
        # Package-qualified ID ((PACKAGE_ID << 8) | msgid) when the package has an ID,
        # as in C, C++, Python and C#: the writer takes the package byte from it and
        # frame.msgId reports it, so dispatching on _msgid / MSG_ID works for every profile.
        effective_msg_id = msg.id
        if msg.id is not None and package is not None and package.package_id is not None:
            effective_msg_id = (package.package_id << 8) | msg.id
        # Static properties. MSG_ID / MAX_SIZE are the public names; the underscore
        # forms are kept for existing code.
        result += f'  static _size = {total_size};\n'
        result += f'  static MAX_SIZE = {total_size};\n'
        if msg.id is not None:
            result += f'  static _msgid = {effective_msg_id};\n'
            result += f'  static MSG_ID = {effective_msg_id};\n'
        
        # Add magic numbers for checksum
        if msg.id is not None and msg.magic_bytes:
            result += f'  static _magic1 = {msg.magic_bytes[0]}; // Checksum magic (based on field types and positions)\n'
            result += f'  static _magic2 = {msg.magic_bytes[1]}; // Checksum magic (based on field types and positions)\n'
            result += f'  static _baseSize = {msg.base_size}; // Non-extension portion size (== _size when no extensions)\n'
        
        # Add variable message constants
        if msg.variable:
            result += f'  static _minSize = {msg.min_size}; // Minimum size when all variable fields are empty\n'
            result += f'  static _isVariable = true; // This message uses variable-length encoding\n'

        # Wire-format bytes with schema [default = ...] values applied to
        # unset fields (zero elsewhere). MessageBase's constructor uses this
        # to pre-fill _buffer instead of zero-allocating, so a fresh instance
        # (or a decoded buffer shorter than _size -- wire evolution) reads
        # back the schema default for any field it didn't explicitly set.
        if needs_default_bytes(msg):
            result += f'  static _defaultBytes = {ts_default_bytes_literal(msg.default_bytes)};\n'
        # Accessor properties of each schema field (used by isDefault(field)).
        result += f'  static _fieldProps = {field_props_literal(msg)};\n'

        result += '\n'
        
        # Generate constructor that supports init object
        result += f'  /**\n'
        result += f'   * Create a new {package_msg_name} instance.\n'
        result += f'   * @param {{Buffer|Object}} [bufferOrInit] - Buffer to wrap or init object with field values\n'
        result += f'   */\n'
        result += f'  constructor(bufferOrInit) {{\n'
        result += f'    super(bufferOrInit instanceof Uint8Array || Buffer.isBuffer(bufferOrInit) ? bufferOrInit : undefined);\n'
        result += f'    if (bufferOrInit && !Buffer.isBuffer(bufferOrInit) && !(bufferOrInit instanceof Uint8Array)) {{\n'
        result += f'      this._applyInit(bufferOrInit);\n'
        result += f'    }}\n'
        result += f'  }}\n\n'
        
        # Generate getters and setters for each field
        for field_info in fields:
            result += MessageJsClassGen._generate_field_accessors(field_info, package_msg_name, packages)
        
        # Generate equals method if requested
        if equality:
            result += MessageJsClassGen.generate_equals_method(msg, package_msg_name, fields)
        
        # Generate variable message methods if this is a variable message
        if msg.variable:
            result += MessageJsClassGen._generate_variable_methods(msg, package_msg_name)
        else:
            # For non-variable messages, add a serialize() method that returns the buffer
            result += f'\n  /**\n'
            result += f'   * Serialize message to binary data.\n'
            result += f'   * Returns a copy of the internal buffer.\n'
            result += f'   * @returns {{Buffer}} Buffer with serialized message data\n'
            result += f'   */\n'
            result += f'  serialize() {{\n'
            result += f'    return Buffer.from(this._buffer);\n'
            result += f'  }}\n'
        
        # Generate unified deserialize method for messages with MSG_ID
        if msg.id is not None:
            result += MessageJsClassGen._generate_unified_unpack(msg, package_msg_name)
        
        # Generate envelope methods if this is an envelope message
        if msg.is_envelope:
            result += MessageJsClassGen._generate_envelope_methods(msg, package_msg_name, package_name, packages)
        
        # toObject() for efficient repeated field reads
        if fields:
            result += MessageJsClassGen._generate_to_object_method(fields)

        # Static getSize method
        result += f'  static getSize() {{\n'
        result += f'    return {total_size};\n'
        result += f'  }}\n'
        
        result += '}\n'
        result += f'module.exports.{package_msg_name} = {package_msg_name};\n'
        return result + '\n'
    
    @staticmethod
    def _generate_unified_unpack(msg, package_msg_name):
        """Generate unified deserialize() method that works for both variable and non-variable messages."""
        result = ''

        # A variable-length oneof writes a uint16 length prefix ahead of the union
        # payload that the fixed layout does not have, so a max-capacity wire frame
        # and a fixed frame are different byte layouts of the same length. The
        # layout cannot be derived from the schema or the payload length alone --
        # the profile that framed the payload decides it: length-bearing profiles
        # always carry the wire form, while minimal profiles (hasLength == false)
        # carry the fixed form that encodeMessage takes from msg._buffer.
        #
        # mode="auto" therefore keeps the length heuristic: a _size payload is
        # read with the fixed decoder, anything else with the wire decoder. That
        # is correct in the only ambiguous case (_size bytes) whenever the sender
        # was a minimal profile, and it keeps minimal-profile round-trips
        # working. A caller holding a length-bearing profile's wire frame of
        # exactly _size bytes must pass mode="wire" (or call deserializeWire()).
        #
        # Exception: a discriminator-less oneof (discriminator = none) has
        # nothing on the fixed layout telling the reader which union member is
        # active, so its fixed read cannot populate the variant. Such a message
        # is always read with the wire decoder, matching C, C++ and Rust.
        wire_only_oneof = any(
            o.variable and o.discriminator_type is None for o in msg.oneofs.values())
        has_variable_oneof = any(o.variable for o in msg.oneofs.values())

        result += f'\n  /**\n'
        result += f'   * Deserialize message from binary data.\n'
        result += f'   * Works for both variable and non-variable messages.\n'
        result += f'   * For variable messages, raw buffers default to wire decoding to avoid ambiguous\n'
        result += f'   * length-based guessing. Use mode="fixed" (or deserializeFixed()) for minimal frames.\n'
        if has_variable_oneof and not wire_only_oneof:
            result += f'   * This message carries a variable-length oneof: its wire form is exactly _size\n'
            result += f'   * bytes when the largest variant is active, the same length as the fixed\n'
            result += f'   * layout a minimal profile sends. Only the framing profile can tell the two\n'
            result += f'   * apart, so mode="auto" resolves that length as the fixed layout; pass\n'
            result += f'   * mode="wire" (or call deserializeWire()) for a max-length wire frame.\n'
        result += f'   * @param {{Buffer|Object}} buffer Input buffer or FrameMsgInfo from frame parser\n'
        result += f'   * @param {{"wire"|"fixed"|"auto"}} [mode="wire"] Decode mode for raw buffers\n'
        result += f'   * @returns {{{package_msg_name}}} New instance with deserialized data\n'
        result += f'   */\n'
        result += f'  static deserialize(buffer, mode = "auto") {{\n'
        if not msg.variable:
            result += '    void mode;  // a fixed-size message has a single layout\n'
        if msg.variable:
            result += f'    if (buffer && typeof buffer === "object" && "msgData" in buffer) {{\n'
            result += f'      const msgBuf = Buffer.from(buffer.msgData);\n'
            if wire_only_oneof:
                result += f'      // Discriminator-less variable oneof: only the wire encoding records\n'
                result += f'      // the active variant, so the fixed layout cannot be read.\n'
                result += f'      // mode="fixed": force fixed-layout decode.\n'
                result += f'      if (mode === "fixed") {{\n'
            elif has_variable_oneof:
                result += f'      // mode="auto" (default): use msgLen heuristic — minimal profiles always send _size bytes.\n'
                result += f'      // A length-bearing wire frame can also be exactly _size bytes (largest union\n'
                result += f'      // variant active); the layouts differ at that length, so decode it with\n'
                result += f'      // mode="wire" / deserializeWire(). mode="fixed": force fixed-layout decode.\n'
                result += f'      // A frame produced by a reader carries variableEncoding, which settles the\n'
                result += f'      // question without guessing from the length.\n'
                result += f'      const hint = buffer.variableEncoding;\n'
                result += f'      if (mode === "fixed" || (mode !== "wire" && (hint === false || (hint === undefined && buffer.msgLen === {package_msg_name}._size)))) {{\n'
            else:
                result += f'      // mode="auto" (default): use msgLen heuristic — minimal profiles always send _size bytes.\n'
                result += f'      // mode="wire": force wire decode for length-bearing profiles at max capacity.\n'
                result += f'      // mode="fixed": force fixed-layout decode.\n'
                result += f'      if (mode === "fixed" || (mode !== "wire" && buffer.msgLen === {package_msg_name}._size)) {{\n'
            result += f'        return {package_msg_name}.deserializeFixed(msgBuf);\n'
            result += f'      }}\n'
            result += f'      return {package_msg_name}._deserializeVariable(msgBuf);\n'
            result += f'    }} else if (buffer instanceof Uint8Array && !(buffer instanceof Buffer)) {{\n'
            result += f'      buffer = Buffer.from(buffer);\n'
            result += f'    }}\n'
            result += f'    if (mode === "fixed") {{\n'
            result += f'      return {package_msg_name}.deserializeFixed(buffer);\n'
            result += f'    }}\n'
            if wire_only_oneof:
                result += f'    // Discriminator-less variable oneof: always wire-encoded.\n'
            else:
                result += f'    if (mode === "auto" && buffer.length === {package_msg_name}._size) {{\n'
                result += f'      return {package_msg_name}.deserializeFixed(buffer);\n'
                result += f'    }}\n'
            result += f'    return {package_msg_name}._deserializeVariable(buffer);\n'
            result += f'  }}\n'
            result += f'\n'
            result += f'  /** Decode a variable message from wire encoding (length-prefixed fields). */\n'
            result += f'  static deserializeWire(buffer) {{\n'
            result += f'    if (buffer instanceof Uint8Array && !(buffer instanceof Buffer)) {{\n'
            result += f'      buffer = Buffer.from(buffer);\n'
            result += f'    }}\n'
            result += f'    return {package_msg_name}._deserializeVariable(buffer);\n'
            result += f'  }}\n'
            result += f'\n'
            result += f'  /** Decode a variable message from fixed-width (minimal profile) encoding. */\n'
            result += f'  static deserializeFixed(buffer) {{\n'
            result += f'    if (buffer instanceof Uint8Array && !(buffer instanceof Buffer)) {{\n'
            result += f'      buffer = Buffer.from(buffer);\n'
            result += f'    }}\n'
            result += f'    const msg = new {package_msg_name}();\n'
            result += f'    buffer.copy(msg._buffer);\n'
            result += f'    return msg;\n'
        else:
            result += f'    // Check if buffer is FrameMsgInfo (has msgData property)\n'
            result += f'    if (buffer && typeof buffer === "object" && "msgData" in buffer) {{\n'
            result += f'      buffer = Buffer.from(buffer.msgData);\n'
            result += f'    }} else if (buffer instanceof Uint8Array && !(buffer instanceof Buffer)) {{\n'
            result += f'      buffer = Buffer.from(buffer);\n'
            result += f'    }}\n'
            result += f'    // Fixed-size message - use direct copy\n'
            result += f'    const msg = new {package_msg_name}();\n'
            result += f'    buffer.copy(msg._buffer);\n'
            result += f'    return msg;\n'
        
        result += f'  }}\n'
        
        return result
    
    @staticmethod
    def _generate_envelope_methods(msg, package_msg_name, package_name, packages):
        """Generate envelope-specific helper methods for wrapping inner messages."""
        result = ''
        
        # Get the single oneof (validation ensures exactly one exists)
        oneof_name = list(msg.oneofs.keys())[0]
        oneof = msg.oneofs[oneof_name]
        
        result += f'\n  // ========================================\n'
        result += f'  // Envelope message helper methods\n'
        result += f'  // ========================================\n'
        
        # Build list of valid payload types for JSDoc with field names
        payload_types = []
        payload_fields = []  # (field_name, payload_type)
        for field_name, field in oneof.fields.items():
            payload_type = field.field_type
            payload_types.append(payload_type)
            payload_fields.append((field_name, payload_type))
        
        # Generate parameter list for envelope fields (non-oneof fields)
        field_params = []
        for f_name, f in msg.fields.items():
            field_params.append(to_camel_case(f.name))
        
        # Build parameter list: payload first, then optional envelope fields
        all_params_list = ['payload'] + field_params
        
        result += f'\n  /**\n'
        result += f'   * Create a {package_msg_name} envelope wrapping a payload message.\n'
        result += f'   * @param {{{" | ".join(payload_types)}}} payload The message to wrap\n'
        for f_name, f in msg.fields.items():
            result += f'   * @param {{*}} [{to_camel_case(f.name)}] Envelope field value\n'
        result += f'   * @returns {{{package_msg_name}}} A fully initialized {package_msg_name} envelope\n'
        result += f'   */\n'
        result += f'  static wrap({", ".join(all_params_list)}) {{\n'
        result += f'    const envelope = new {package_msg_name}();\n'
        
        # Initialize envelope fields
        for f_name, f in msg.fields.items():
            camel_fname = to_camel_case(f.name)
            result += f'    if ({camel_fname} !== undefined) envelope.{camel_fname} = {camel_fname};\n'
        
        # Set the discriminator to the payload's message ID or field order
        if oneof.auto_discriminator:
            if oneof.discriminator_type == "msgid":
                result += f'    envelope.{to_camel_case(oneof_name)}Discriminator = payload.constructor._msgid;\n'
            else:  # field_order - use enum values
                enum_name = EnumJsGen.get_discriminator_enum_name(oneof, package_msg_name)
                result += f'    // Set discriminator based on payload type\n'
                for idx, (field_name, payload_type) in enumerate(payload_fields):
                    enum_value = pascal_case(field_name)
                    if idx == 0:
                        result += f'    if (payload instanceof {payload_type}) envelope.{to_camel_case(oneof_name)}Discriminator = {enum_name}.{enum_value};\n'
                    else:
                        result += f'    else if (payload instanceof {payload_type}) envelope.{to_camel_case(oneof_name)}Discriminator = {enum_name}.{enum_value};\n'
        
        # Copy the payload into the union data area
        result += f'    // Copy payload into union data area\n'
        result += f'    payload._buffer.copy(envelope._buffer, envelope._getUnionOffset("{to_camel_case(oneof_name)}"), 0, payload._buffer.length);\n'
        result += f'    return envelope;\n'
        result += f'  }}\n'
        
        # Generate helper to get the active payload type
        if oneof.auto_discriminator:
            if oneof.discriminator_type == "msgid":
                result += f'\n  /**\n'
                result += f'   * Get the message ID of the wrapped payload.\n'
                result += f'   * @returns {{number}} The message ID of the payload in the {oneof_name} union\n'
                result += f'   */\n'
                result += f'  getPayloadMessageId() {{\n'
                result += f'    return this.{to_camel_case(oneof_name)}Discriminator;\n'
                result += f'  }}\n'
            else:  # field_order - return enum value
                enum_name = EnumJsGen.get_discriminator_enum_name(oneof, package_msg_name)
                result += f'\n  /**\n'
                result += f'   * Get the discriminator enum value for the wrapped payload.\n'
                result += f'   * @returns {{{enum_name}}} The {enum_name} enum value for the active payload\n'
                result += f'   */\n'
                result += f'  getPayloadField() {{\n'
                result += f'    return this.{to_camel_case(oneof_name)}Discriminator;\n'
                result += f'  }}\n'
        
        # Generate helper to get the union offset (needed for envelope operations)
        result += f'\n  _getUnionOffset(name) {{\n'
        # Calculate offset to oneof data area
        offset = sum(f.size for f in msg.fields.values())
        if oneof.auto_discriminator:
            if oneof.discriminator_type == "msgid":
                offset += 2  # uint16 discriminator size
            else:  # field_order
                offset += 1  # uint8 discriminator size
        result += f'    if (name === "{to_camel_case(oneof_name)}") return {offset}; // After discriminator\n'
        result += f'    return 0;\n'
        result += f'  }}\n'
        
        return result

    @staticmethod
    def _generate_variable_methods(msg, package_msg_name):
        """Generate variable-length encoding methods for JavaScript messages."""
        result = ''
        
        # Add isVariable() instance method
        result += f'\n  /**\n'
        result += f'   * Check if this message uses variable-length encoding.\n'
        result += f'   * @returns {{boolean}} true (this message is variable-length)\n'
        result += f'   */\n'
        result += f'  isVariable() {{\n'
        result += f'    return true;\n'
        result += f'  }}\n'
        
        # Generate serializedSize method (was packSize)
        result += f'\n  /**\n'
        result += f'   * Calculate the serialized size using variable-length encoding.\n'
        result += f'   * @returns {{number}} The size in bytes when serialized\n'
        result += f'   */\n'
        result += f'  serializedSize() {{\n'
        result += f'    let size = 0;\n'
        
        for key, field in msg.fields.items():
            name = to_camel_case(field.name)
            if field.is_array and field.max_size is not None:
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                count_bytes = 2 if field.max_size > 255 else 1
                if field.field_type in ("string", "bytes"):
                    element_size = field.element_size if field.element_size else 1
                else:
                    element_size = type_sizes.get(field.field_type, (field.size - count_bytes) // field.max_size)
                result += f'    size += {count_bytes} + (this.{name}Count * {element_size}); // {name}\n'
            elif field.field_type in ("string", "bytes") and field.max_size is not None:
                length_bytes = 2 if field.max_size > 255 else 1
                result += f'    size += {length_bytes} + this.{name}Length; // {name}\n'
            else:
                result += f'    size += {field.size}; // {name}\n'
        
        # Track _buffer offset for oneof discriminator reads
        js_sz_msg_offset = sum(f.size for f in msg.fields.values())
        # Oneofs: discriminator + union payload (or length-prefix + variant size for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                result += f'    size += {disc_bytes}; // {oneof_name} discriminator\n'
            if oneof.variable:
                result += f'    size += 2; // {oneof_name} variable-length prefix\n'
                if oneof.auto_discriminator:
                    disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                    read_method = 'readUInt16LE' if oneof.discriminator_type == "msgid" else 'readUInt8'
                    result += f'    const _{oneof_name}Disc = this._buffer.{read_method}({js_sz_msg_offset});\n'
                    js_sz_msg_offset += disc_bytes
                else:
                    result += f'    const _{oneof_name}Disc = 0;\n'
                result += f'    let _{oneof_name}VSize = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'    if (_{oneof_name}Disc === {disc_val}) _{oneof_name}VSize = {field_size};  // {field_name}\n'
                if oneof.min_size_override:
                    result += f'    if (_{oneof_name}VSize < {oneof.min_size_override}) _{oneof_name}VSize = {oneof.min_size_override};\n'
                result += f'    size += _{oneof_name}VSize; // {oneof_name} variant\n'
                js_sz_msg_offset += oneof.size
            elif oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                disc_read_method = 'readUInt16LE' if oneof.discriminator_type == "msgid" else 'readUInt8'
                result += f'    const _{oneof_name}TrimDisc = this._buffer.{disc_read_method}({js_sz_msg_offset});\n'
                js_sz_msg_offset += disc_bytes
                result += f'    let _{oneof_name}TLen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'    if (_{oneof_name}TrimDisc === {disc_val}) _{oneof_name}TLen = {field_size};\n'
                if oneof.min_size_override:
                    result += f'    if (_{oneof_name}TLen < {oneof.min_size_override}) _{oneof_name}TLen = {oneof.min_size_override};\n'
                result += f'    size += _{oneof_name}TLen; // {oneof_name} trimmed union payload\n'
                js_sz_msg_offset += oneof.size
            else:
                if oneof.auto_discriminator:
                    disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                    js_sz_msg_offset += disc_bytes
                result += f'    size += {oneof.size}; // {oneof_name} union payload\n'
                js_sz_msg_offset += oneof.size
        
        result += f'    return size;\n'
        result += f'  }}\n'
        
        # Generate serialize method (was packVariable)
        result += f'\n  /**\n'
        result += f'   * Serialize message using variable-length encoding.\n'
        result += f'   * @returns {{Buffer}} Buffer with serialized data (only used bytes)\n'
        result += f'   */\n'
        result += f'  serialize() {{\n'
        result += f'    const size = this.serializedSize();\n'
        result += f'    const buffer = Buffer.alloc(size);\n'
        result += f'    let offset = 0;\n'
        
        msg_offset = 0
        for key, field in msg.fields.items():
            name = to_camel_case(field.name)
            field_type = field.field_type
            if field.is_array and field.max_size is not None:
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                count_bytes = 2 if field.max_size > 255 else 1
                if field_type in ("string", "bytes"):
                    element_size = field.element_size if field.element_size else 1
                else:
                    element_size = type_sizes.get(field_type, (field.size - count_bytes) // field.max_size)
                result += f'    // {name}: variable array\n'
                result += f'    const {name}Count = this.{name}Count;\n'
                if count_bytes == 2:
                    result += f'    buffer.writeUInt16LE({name}Count, offset); offset += 2;\n'
                else:
                    result += f'    buffer.writeUInt8({name}Count, offset++);\n'
                
                if field_type not in type_sizes and field_type not in ("string", "bytes") and not field.is_enum:
                    # Nested struct array: copy each element's bytes
                    result += f'    for (let i = 0; i < {name}Count; i++) {{\n'
                    result += f'      const nested = this.{name}Data[i];\n'
                    result += f'      nested._buffer.copy(buffer, offset);\n'
                    result += f'      offset += {element_size};\n'
                    result += f'    }}\n'
                elif field_type in ("string", "bytes"):
                    # String array: each element is stored at its full size
                    result += f'    this._buffer.copy(buffer, offset, {msg_offset + count_bytes}, {msg_offset + count_bytes} + {name}Count * {element_size});\n'
                    result += f'    offset += {name}Count * {element_size};\n'
                else:
                    write_method = WRITE_METHODS.get(field_type if not field.is_enum else "uint8", "_writeUInt8")
                    write_method_name = write_method.replace("_write", "write")
                    # Node.js Buffer uses writeFloatLE / writeDoubleLE (not writeFloat32LE / writeFloat64LE)
                    write_method_name = write_method_name.replace("writeFloat32LE", "writeFloatLE").replace("writeFloat64LE", "writeDoubleLE")
                    result += f'    for (let i = 0; i < {name}Count; i++) {{\n'
                    result += f'      buffer.{write_method_name}(this.{name}Data[i], offset);\n'
                    result += f'      offset += {element_size};\n'
                    result += f'    }}\n'
            elif field_type in ("string", "bytes") and field.max_size is not None:
                length_bytes = 2 if field.max_size > 255 else 1
                result += f'    // {name}: variable string\n'
                result += f'    const {name}Len = this.{name}Length;\n'
                if length_bytes == 2:
                    result += f'    buffer.writeUInt16LE({name}Len, offset); offset += 2;\n'
                else:
                    result += f'    buffer.writeUInt8({name}Len, offset++);\n'
                result += f'    this._buffer.copy(buffer, offset, {msg_offset + length_bytes}, {msg_offset + length_bytes} + {name}Len);\n'
                result += f'    offset += {name}Len;\n'
            else:
                result += f'    // {name}: fixed size ({field.size} bytes)\n'
                result += f'    this._buffer.copy(buffer, offset, {msg_offset}, {msg_offset + field.size});\n'
                result += f'    offset += {field.size};\n'
            msg_offset += field.size
        
        # Oneofs: copy discriminator bytes + union payload (or length-prefix + variant bytes for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                result += f'    // {oneof_name}: discriminator ({disc_bytes} bytes)\n'
                result += f'    this._buffer.copy(buffer, offset, {msg_offset}, {msg_offset + disc_bytes});\n'
                result += f'    offset += {disc_bytes};\n'
                msg_offset += disc_bytes
            if oneof.variable:
                disc_read = f'this._buffer.readUInt16LE({msg_offset - 2})' if oneof.discriminator_type == "msgid" else f'this._buffer.readUInt8({msg_offset - 1})'
                result += f'    // {oneof_name}: variable-length union payload\n'
                result += f'    const _{oneof_name}SerDisc = {disc_read};\n'
                result += f'    let _{oneof_name}SerLen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'    if (_{oneof_name}SerDisc === {disc_val}) _{oneof_name}SerLen = {field_size};  // {field_name}\n'
                if oneof.min_size_override:
                    result += f'    if (_{oneof_name}SerLen < {oneof.min_size_override}) _{oneof_name}SerLen = {oneof.min_size_override};\n'
                result += f'    buffer.writeUInt16LE(_{oneof_name}SerLen, offset); offset += 2;\n'
                result += f'    if (_{oneof_name}SerLen > 0) {{\n'
                result += f'      this._buffer.copy(buffer, offset, {msg_offset}, {msg_offset} + _{oneof_name}SerLen);\n'
                result += f'      offset += _{oneof_name}SerLen;\n'
                result += f'    }}\n'
                msg_offset += oneof.size
            elif oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                disc_offset = msg_offset - disc_bytes
                disc_read_method = 'readUInt16LE' if oneof.discriminator_type == "msgid" else 'readUInt8'
                _trim_label = f'trimmed union (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union'
                result += f'    // {oneof_name}: {_trim_label}\n'
                result += f'    const _{oneof_name}TrimDisc = this._buffer.{disc_read_method}({disc_offset});\n'
                result += f'    let _{oneof_name}TrimLen = 0;\n'
                result += f'    let _{oneof_name}VarLen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'    if (_{oneof_name}TrimDisc === {disc_val}) {{ _{oneof_name}TrimLen = {field_size}; _{oneof_name}VarLen = {field_size}; }}\n'
                if oneof.min_size_override:
                    result += f'    if (_{oneof_name}TrimLen < {oneof.min_size_override}) _{oneof_name}TrimLen = {oneof.min_size_override};\n'
                result += f'    this._buffer.copy(buffer, offset, {msg_offset}, {msg_offset} + _{oneof_name}VarLen);\n'
                result += f'    buffer.fill(0, offset + _{oneof_name}VarLen, offset + _{oneof_name}TrimLen); // zero min_size padding\n'
                result += f'    offset += _{oneof_name}TrimLen;\n'
                msg_offset += oneof.size
            else:
                result += f'    // {oneof_name}: union payload ({oneof.size} bytes)\n'
                result += f'    this._buffer.copy(buffer, offset, {msg_offset}, {msg_offset + oneof.size});\n'
                result += f'    offset += {oneof.size};\n'
                msg_offset += oneof.size
        
        result += f'    return buffer;\n'
        result += f'  }}\n'
        
        # Generate static _deserializeVariable method (was unpackVariable)
        result += f'\n  /**\n'
        result += f'   * Deserialize message from variable-length encoded buffer.\n'
        result += f'   * Internal method used by deserialize().\n'
        result += f'   * @param {{Buffer}} buffer Input buffer with variable-length encoded data\n'
        result += f'   * @returns {{{package_msg_name}}} New instance with deserialized data\n'
        result += f'   */\n'
        result += f'  static _deserializeVariable(buffer) {{\n'
        result += f'    const msg = new {package_msg_name}();\n'
        result += f'    let offset = 0;\n'
        
        msg_offset = 0
        for key, field in msg.fields.items():
            name = to_camel_case(field.name)
            field_type = field.field_type
            field_lines = []
            min_prefix = 0
            if field.is_array and field.max_size is not None:
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                count_bytes = 2 if field.max_size > 255 else 1
                if field_type in ("string", "bytes"):
                    element_size = field.element_size if field.element_size else 1
                else:
                    element_size = type_sizes.get(field_type, (field.size - count_bytes) // field.max_size)
                min_prefix = count_bytes
                field_lines.append(f'// {name}: variable array')
                if count_bytes == 2:
                    field_lines.append(f'const {name}Count = Math.min(buffer.readUInt16LE(offset), {field.max_size}); offset += 2;')
                    field_lines.append(f'msg._buffer.writeUInt16LE({name}Count, {msg_offset});')
                else:
                    field_lines.append(f'const {name}Count = Math.min(buffer.readUInt8(offset++), {field.max_size});')
                    field_lines.append(f'msg._buffer.writeUInt8({name}Count, {msg_offset});')
                field_lines.append(f'for (let i = 0; i < {name}Count; i++) {{')
                field_lines.append(f'  buffer.copy(msg._buffer, {msg_offset + count_bytes} + i * {element_size}, offset, offset + {element_size});')
                field_lines.append(f'  offset += {element_size};')
                field_lines.append(f'}}')
            elif field_type in ("string", "bytes") and field.max_size is not None:
                length_bytes = 2 if field.max_size > 255 else 1
                min_prefix = length_bytes
                field_lines.append(f'// {name}: variable string')
                if length_bytes == 2:
                    field_lines.append(f'const {name}Len = Math.min(buffer.readUInt16LE(offset), {field.max_size}); offset += 2;')
                    field_lines.append(f'msg._buffer.writeUInt16LE({name}Len, {msg_offset});')
                else:
                    field_lines.append(f'const {name}Len = Math.min(buffer.readUInt8(offset++), {field.max_size});')
                    field_lines.append(f'msg._buffer.writeUInt8({name}Len, {msg_offset});')
                field_lines.append(f'buffer.copy(msg._buffer, {msg_offset + length_bytes}, offset, offset + {name}Len);')
                field_lines.append(f'offset += {name}Len;')
            else:
                min_prefix = field.size
                field_lines.append(f'// {name}: fixed size ({field.size} bytes)')
                field_lines.append(f'buffer.copy(msg._buffer, {msg_offset}, offset, offset + {field.size});')
                field_lines.append(f'offset += {field.size};')

            if getattr(field, 'is_extension', False):
                # Extension field: older senders may omit it entirely. Only attempt
                # the read if enough bytes remain; otherwise leave the field at its
                # zero default in msg._buffer (wire evolution, no caller padding needed).
                result += f'    // {name}: extension field, tolerate a short buffer\n'
                result += f'    if (offset + {min_prefix} <= buffer.length) {{\n'
                for line in field_lines:
                    result += f'    {line}\n'
                result += f'    }}\n'
            else:
                for line in field_lines:
                    result += f'    {line}\n'
            msg_offset += field.size
        
        # Oneofs: read discriminator bytes + union payload (or length-prefix + variant bytes for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                result += f'    // {oneof_name}: discriminator ({disc_bytes} bytes)\n'
                result += f'    if (offset + {disc_bytes} > buffer.length) {{\n'
                result += f'      throw new RangeError("Truncated data reading {oneof_name} discriminator");\n'
                result += f'    }}\n'
                result += f'    buffer.copy(msg._buffer, {msg_offset}, offset, offset + {disc_bytes});\n'
                result += f'    offset += {disc_bytes};\n'
                msg_offset += disc_bytes
            if oneof.variable:
                result += f'    // {oneof_name}: variable-length union payload\n'
                result += f'    const _{oneof_name}DeserLen = buffer.readUInt16LE(offset); offset += 2;\n'
                result += f'    if (_{oneof_name}DeserLen > 0 && offset + _{oneof_name}DeserLen <= buffer.length) {{\n'
                result += f'      buffer.copy(msg._buffer, {msg_offset}, offset, offset + Math.min(_{oneof_name}DeserLen, {oneof.size}));\n'
                result += f'    }}\n'
                result += f'    offset += _{oneof_name}DeserLen;\n'
                msg_offset += oneof.size
            elif oneof.auto_discriminator:
                _min_sz = oneof.min_size_override or 0
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                disc_offset = msg_offset - disc_bytes
                disc_read_method = 'readUInt16LE' if oneof.discriminator_type == "msgid" else 'readUInt8'
                _trim_label = f'trimmed union read (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union read'
                result += f'    // {oneof_name}: {_trim_label}\n'
                result += f'    const _{oneof_name}TRDisc = msg._buffer.{disc_read_method}({disc_offset});\n'
                _trailing = oneof_name == list(msg.oneofs.keys())[-1]
                result += f'    const _{oneof_name}TRAvail = buffer.length - offset;\n'
                # Only a non-trailing oneof reassigns the advance per variant.
                _adv_decl = 'const' if _trailing else 'let'
                result += f'    {_adv_decl} _{oneof_name}TRAdv = {"_" + oneof_name + "TRAvail" if _trailing else _min_sz};\n'
                for _i, (disc_val, field_name, field_size) in enumerate(oneof.variant_info):
                    _kw = 'if' if _i == 0 else 'else if'
                    result += f'    {_kw} (_{oneof_name}TRDisc === {disc_val}) {{\n'
                    result += f'      if (_{oneof_name}TRAvail < {oneof.variant_min_wire(_i)}) {{\n'
                    result += f'        throw new RangeError("Truncated data reading {oneof_name} payload");\n'
                    result += f'      }}\n'
                    _def = oneof.variant_extra[_i][1]
                    if _def:
                        _arr = ', '.join(f'0x{b:02x}' for b in _def)
                        result += f'      Buffer.from([{_arr}]).copy(msg._buffer, {msg_offset});\n'
                    result += f'      buffer.copy(msg._buffer, {msg_offset}, offset, offset + Math.min(_{oneof_name}TRAvail, {field_size}));\n'
                    if not _trailing:
                        result += f'      _{oneof_name}TRAdv = Math.min(_{oneof_name}TRAvail, {oneof.variant_max_wire(_i)});\n'
                    result += f'    }}\n'
                result += f'    {"else " if oneof.variant_info else ""}if (_{oneof_name}TRAvail < {_min_sz}) {{\n'
                result += f'      throw new RangeError("Truncated data reading {oneof_name} payload");\n'
                result += f'    }}\n'
                result += f'    offset += _{oneof_name}TRAdv;\n'
                msg_offset += oneof.size
            else:
                result += f'    // {oneof_name}: union payload ({oneof.size} bytes)\n'
                result += f'    buffer.copy(msg._buffer, {msg_offset}, offset, offset + {oneof.size});\n'
                result += f'    offset += {oneof.size};\n'
                msg_offset += oneof.size
        result += f'    return msg;\n'
        result += f'  }}\n'
        
        return result
    
    @staticmethod
    def generate_equals_method(msg, package_msg_name, fields):
        """Generate equals() method for equality comparison."""
        result = f'\n  /**\n'
        result += f'   * Compare this message with another for equality.\n'
        result += f'   * @param {{{package_msg_name}}} other - The other message to compare with\n'
        result += f'   * @returns {{boolean}} - True if the messages are equal\n'
        result += f'   */\n'
        result += f'  equals(other) {{\n'
        result += f'    if (!(other instanceof {package_msg_name})) {{\n'
        result += f'      return false;\n'
        result += f'    }}\n'
        
        if not fields:
            result += f'    return true;\n'
        else:
            comparisons = []
            for field_info in fields:
                name = field_info.name
                if field_info.is_array:
                    # Arrays need element-by-element comparison or JSON comparison
                    comparisons.append(f'JSON.stringify(this.{name}) === JSON.stringify(other.{name})')
                elif field_info.field_type == 'string':
                    comparisons.append(f'this.{name} === other.{name}')
                elif field_info.is_nested:
                    # Nested messages need recursive comparison
                    comparisons.append(f'JSON.stringify(this.{name}) === JSON.stringify(other.{name})')
                else:
                    # Primitive types
                    comparisons.append(f'this.{name} === other.{name}')
            
            result += f'    return ' + ' &&\n           '.join(comparisons) + ';\n'
        
        result += f'  }}\n'
        return result
    @staticmethod
    def _generate_field_accessors(field_info, class_name, packages):
        """Generate getter and setter for a single field."""
        field_type = field_info.field_type
        result = ''
        
        # Add comments if present
        for comment in field_info.comments:
            result += f'{comment}\n'
        
        if field_info.is_array:
            result += MessageJsClassGen._generate_array_accessors(field_info)
        elif field_info.is_nested:
            result += MessageJsClassGen._generate_nested_accessors(field_info)
        elif field_type in ("string", "bytes"):
            result += MessageJsClassGen._generate_string_accessors(field_info)
        elif field_info.is_enum or field_type in TYPE_SIZES:
            result += MessageJsClassGen._generate_primitive_accessors(field_info)
        
        return result
    
    @staticmethod
    def _generate_primitive_accessors(field_info):
        """Generate accessors for primitive types."""
        name = field_info.name
        offset = field_info.offset
        field_type = field_info.field_type
        
        # Handle enum as uint8
        if field_info.is_enum:
            field_type = "uint8"
        
        # Boolean needs special transforms (readUInt8 + !== 0, writeUInt8 + ternary)
        if field_type == "bool":
            result = f'  get {name}() {{\n'
            result += f'    return this._buffer.readUInt8({offset}) !== 0;\n'
            result += f'  }}\n'
            result += f'  set {name}(value) {{\n'
            result += f'    this._buffer.writeUInt8(value ? 1 : 0, {offset});\n'
            result += f'  }}\n\n'
        else:
            # Inline the Buffer method call directly — eliminates the MessageBase
            # wrapper hop on the hot read path (getter → Buffer, not getter → wrapper → Buffer).
            # Note: Buffer.readXxx(offset) but Buffer.writeXxx(value, offset) — different arg order.
            buf_read = BUFFER_READ_METHODS.get(field_type, "readUInt8")
            buf_write = BUFFER_WRITE_METHODS.get(field_type, "writeUInt8")
            result = f'  get {name}() {{\n'
            result += f'    return this._buffer.{buf_read}({offset});\n'
            result += f'  }}\n'
            result += f'  set {name}(value) {{\n'
            result += f'    this._buffer.{buf_write}(value, {offset});\n'
            result += f'  }}\n\n'
        
        return result

    @staticmethod
    def _generate_to_object_method(fields):
        """Generate a toObject() method that decodes all fields into a plain POJO.

        Scalar primitive reads are inlined directly to this._buffer.readXxx(offset)
        to eliminate the getter-to-wrapper call chain on the hot read path.
        String and array fields delegate to their getters.
        """
        result = '\n  /**\n'
        result += '   * Decode all fields into a plain object for efficient repeated reads.\n'
        result += '   * Call this once at parse/store time, then read from the returned POJO\n'
        result += '   * in render loops — plain property reads hit V8 inline caches directly.\n'
        result += '   * Scalar reads are inlined (no getter or wrapper call overhead).\n'
        result += '   * @returns {Object} Plain object with all field values decoded\n'
        result += '   */\n'
        result += '  toObject() {\n'
        result += '    return {\n'
        for field_info in fields:
            name = field_info.name
            field_type = field_info.field_type
            offset = field_info.offset
            if field_info.is_array or field_info.is_nested:
                result += f'      {name}: this.{name},\n'
            elif field_type in ("string", "bytes"):
                size = field_info.element_size or field_info.size
                result += f'      {name}: this._readString({offset}, {size}),\n'
            elif field_type == "bool":
                result += f'      {name}: this._buffer.readUInt8({offset}) !== 0,\n'
            else:
                actual_type = "uint8" if field_info.is_enum else field_type
                buf_read = BUFFER_READ_METHODS.get(actual_type, "readUInt8")
                result += f'      {name}: this._buffer.{buf_read}({offset}),\n'
        result += '    };\n'
        result += '  }\n'
        return result

    @staticmethod
    def _generate_string_accessors(field_info):
        """Generate accessors for string types."""
        name = field_info.name
        offset = field_info.offset
        size = field_info.element_size or field_info.size
        
        result = f'  get {name}() {{\n'
        result += f'    return this._readString({offset}, {size});\n'
        result += f'  }}\n'
        if field_info.is_variable:
            # Variable (length-prefixed) string: the paired `*Length` field
            # is always laid out immediately before this Data field (see
            # calculate_field_layout in ts_js_base.py). Recompute it from the
            # actual UTF-8 bytes _writeString() wrote rather than trusting
            # the caller to pass a matching length separately -- the natural
            # `str.length` idiom is UTF-16 code units and silently
            # undercounts any multibyte character, corrupting the wire
            # length prefix for non-ASCII content.
            length_size = 2 if size > 255 else 1
            length_offset = offset - length_size
            length_write = 'writeUInt16LE' if length_size == 2 else 'writeUInt8'
            result += f'  set {name}(value) {{\n'
            result += f'    const written = this._writeString({offset}, {size}, value);\n'
            result += f'    this._buffer.{length_write}(written, {length_offset});\n'
            result += f'  }}\n\n'
        else:
            result += f'  set {name}(value) {{\n'
            result += f'    this._writeString({offset}, {size}, value);\n'
            result += f'  }}\n\n'

        return result
    
    @staticmethod
    def _generate_nested_accessors(field_info):
        """Accessors for a singular nested message field (a view into this message's buffer)."""
        name = field_info.name
        offset = field_info.offset
        size = field_info.element_size
        nested_type = field_info.nested_type
        result = f'  get {name}() {{\n'
        result += f'    return new {nested_type}(this._buffer.subarray({offset}, {offset + size}));\n'
        result += f'  }}\n'
        result += f'  set {name}(value) {{\n'
        result += f'    if (Array.isArray(value)) throw new TypeError("{name} is a single {nested_type}, not an array");\n'
        result += f'    this._writeStructArray({offset}, 1, {size}, [value], {nested_type});\n'
        result += f'  }}\n\n'
        return result

    @staticmethod
    def _generate_array_accessors(field_info):
        """Generate accessors for array types."""
        name = field_info.name
        offset = field_info.offset
        field_type = field_info.field_type
        length = field_info.array_length
        elem_size = field_info.element_size
        
        if field_info.is_nested:
            # Struct array
            nested_type = field_info.nested_type
            result = f'  get {name}() {{\n'
            result += f'    return this._readStructArray({offset}, {length}, {nested_type});\n'
            result += f'  }}\n'
            result += f'  set {name}(value) {{\n'
            result += f'    this._writeStructArray({offset}, {length}, {elem_size}, value, {nested_type});\n'
            result += f'  }}\n\n'
        elif field_type in ("string", "bytes"):
            # String array
            result = f'  get {name}() {{\n'
            result += f'    const result = [];\n'
            result += f'    for (let i = 0; i < {length}; i++) {{\n'
            result += f'      result.push(this._readString({offset} + i * {elem_size}, {elem_size}));\n'
            result += f'    }}\n'
            result += f'    return result;\n'
            result += f'  }}\n'
            result += f'  set {name}(value) {{\n'
            result += f'    const arr = value || [];\n'
            result += f'    for (let i = 0; i < {length}; i++) {{\n'
            result += f'      this._writeString({offset} + i * {elem_size}, {elem_size}, i < arr.length ? arr[i] : \'\');\n'
            result += f'    }}\n'
            result += f'  }}\n\n'
        else:
            # Primitive array
            if field_info.is_enum:
                field_type = "uint8"
            
            read_method = READ_ARRAY_METHODS.get(field_type, "_readUInt8Array")
            write_method = WRITE_ARRAY_METHODS.get(field_type, "_writeUInt8Array")
            
            result = f'  get {name}() {{\n'
            result += f'    return this.{read_method}({offset}, {length});\n'
            result += f'  }}\n'
            result += f'  set {name}(value) {{\n'
            result += f'    this.{write_method}({offset}, {length}, value);\n'
            result += f'  }}\n\n'
        
        return result


class FileJsGen():
    @staticmethod
    def generate(package, use_class_based=False, packages=None, equality=False):
        yield '/* Automatically generated struct frame header */\n'
        yield '/* Generated by struct-frame %s. */\n\n' % version
        yield format_file_docs(package, '// ')
        yield '"use strict";\n\n'

        # Only import MessageBase/Struct if there are messages
        if package.messages:
            if use_class_based:
                yield "const { MessageBase } = require('./struct-base');\n"
            else:
                yield "const { Struct } = require('./struct-base');\n"
        
        # Collect cross-package type dependencies (messages and enums)
        external_types = {}  # {package_name: set of type names}
        if package.messages:
            for key, msg in package.messages.items():
                for field_name, field in msg.fields.items():
                    type_package = getattr(field, 'type_package', None)
                    # Track all types (including enums) from other packages
                    if type_package and type_package != package.name:
                        if type_package not in external_types:
                            external_types[type_package] = set()
                        external_types[type_package].add(field.field_type)
        
        # Generate require statements for cross-package types
        for ext_package, type_names in sorted(external_types.items()):
            for t in sorted(type_names):
                yield "const { %s } = require('./%s.structframe');\n" % (t, ext_package.replace('_', '-'))
        
        if external_types:
            yield "\n"

        # Add package ID constant if present
        if package.package_id is not None:
            yield f'/* Package ID for extended message IDs */\n'
            yield f'const PACKAGE_ID = {package.package_id};\n'
            yield f'module.exports.PACKAGE_ID = PACKAGE_ID;\n\n'

        consts = _lit.package_consts(package)
        if consts:
            yield '/* Constants */\n'
            for const in consts:
                lines = _lit.doc_lines(const.comments)
                if lines:
                    yield '/**\n' + ''.join(f' * {line}'.rstrip() + '\n' for line in lines) + ' */\n'
                cname = _lit.const_name(const)
                yield f'const {cname} = {_lit.js_scalar(const.const_type, const.value)};\n'
                yield f'module.exports.{cname} = {cname};\n'
            yield '\n'

        # include additional header files here if available in the future

        # Convert package name to PascalCase for JavaScript naming conventions
        package_name_pascal = pascal_case(package.name)
        
        if package.enums:
            yield '/* Enum definitions */\n'
            for key, enum in package.enums.items():
                yield EnumJsGen.generate(enum, package_name_pascal) + '\n\n'

        # Generate nested message enums (prefixed at module scope)
        has_nested_enums = False
        for key, msg in package.messages.items():
            structName = msg.name
            if msg.enums:
                if not has_nested_enums:
                    yield '/* Nested message enums (prefixed at module scope) */\n'
                    has_nested_enums = True
                for enum_name, enum in msg.enums.items():
                    yield EnumJsGen.generate_for_message(enum, structName) + '\n\n'

        # Generate discriminator enums for field_order oneofs (must come before message definitions)
        has_discriminator_enums = False
        for key, msg in package.messages.items():
            structName = msg.name
            for oneof_name, oneof in msg.oneofs.items():
                enum_code = EnumJsGen.generate_discriminator_enum(oneof, structName)
                if enum_code:
                    if not has_discriminator_enums:
                        yield '/* Oneof discriminator enums */\n'
                        has_discriminator_enums = True
                    yield enum_code + '\n'

        if package.messages:
            if use_class_based:
                yield '/* Message class definitions */\n'
                for key, msg in package.sortedMessages().items():
                    yield MessageJsClassGen.generate(msg, package_name_pascal, package, packages or {}, equality) + '\n'
            else:
                yield '/* Struct definitions */\n'
                for key, msg in package.sortedMessages().items():
                    yield MessageJsGen.generate(msg, package_name_pascal, package) + '\n'
            yield '\n'

        if package.messages:
            # Only generate getMessageInfo if there are messages with IDs
            messages_with_id = [
                msg for key, msg in package.sortedMessages().items() if msg.id is not None]
            if messages_with_id:
                # Generate unified getMessageInfo function
                # Returns { size, magic1, magic2 } for a given message ID
                if package.package_id is not None:
                    # When using package ID, message ID is 16-bit (package_id << 8 | msg_id)
                    yield '/**\n'
                    yield ' * Get message info (size and magic numbers) for a message ID.\n'
                    yield ' * @param {number} msgId - 16-bit message ID (pkg_id << 8 | local_msg_id)\n'
                    yield ' * @returns {{size: number, minSize: number, isVariable: boolean, magic1: number, magic2: number}|undefined}\n'
                    yield ' */\n'
                    yield 'function getMessageInfo(msgId) {\n'
                    yield '  // Extract package ID and message ID from 16-bit message ID\n'
                    yield '  const pkg_id = (msgId >> 8) & 0xFF;\n'
                    yield '  const local_msg_id = msgId & 0xFF;\n'
                    yield '  \n'
                    yield '  // Check if this is our package\n'
                    yield '  if (pkg_id !== PACKAGE_ID) {\n'
                    yield '    return undefined;\n'
                    yield '  }\n'
                    yield '  \n'
                    yield '  switch (local_msg_id) {\n'
                else:
                    # Flat namespace mode: 8-bit message ID
                    yield '/**\n'
                    yield ' * Get message info (size and magic numbers) for a message ID.\n'
                    yield ' * @param {number} msgId - Message ID\n'
                    yield ' * @returns {{size: number, minSize: number, isVariable: boolean, magic1: number, magic2: number}|undefined}\n'
                    yield ' */\n'
                    yield 'function getMessageInfo(msgId) {\n'
                    yield '  switch (msgId) {\n'
                
                for msg in messages_with_id:
                    package_msg_name = msg.name
                    # minSize for the cntLenErrors range check: MIN_SIZE for variable
                    # messages, BASE_SIZE otherwise (extensions may be truncated) — matches c_gen
                    min_size = msg.min_size if msg.variable else msg.base_size
                    is_variable = 'true' if msg.variable else 'false'
                    # With a package ID the switch is on the local ID; _msgid is package-qualified.
                    case = str(msg.id) if package.package_id is not None else f'{package_msg_name}._msgid'
                    yield '    case %s: return { size: %s._size, minSize: %d, isVariable: %s, magic1: %s._magic1, magic2: %s._magic2, baseSize: %s._baseSize };\n' % (
                        case, package_msg_name, min_size, is_variable, package_msg_name, package_msg_name, package_msg_name)

                yield '    default: break;\n'
                yield '  }\n'
                yield '  return undefined;\n'
                yield '}\n'
                yield 'module.exports.getMessageInfo = getMessageInfo;\n'
                if use_class_based:
                    from .ts_gen import FileTsGen
                    yield from FileTsGen._decode_message(messages_with_id, typed=False)
            yield '\n'


# =============================================================================
# Round-trip test code generator (JavaScript / CommonJS)
# =============================================================================

class TestJsGen():
    """Generator for JavaScript test code with dummy values for round-trip verification."""

    _PRIM_TYPES = {"uint8", "int8", "uint16", "int16", "uint32", "int32",
                   "uint64", "int64", "float", "double", "bool"}

    @staticmethod
    def _get_dummy_value(field, index=0):
        """Generate a dummy literal for a primitive/enum/string field."""
        type_name = field.field_type
        type_values = {
            "uint8": str((42 + index) % 256),
            "int8": str((42 + index) % 128),
            "uint16": str(1000 + index),
            "int16": str(500 + index),
            "uint32": str(123456 + index),
            "int32": str(123456 + index),
            "uint64": f"{9876543210 + index}n",
            "int64": f"{9876543210 + index}n",
            "float": str(round(3.14159 + index, 5)),
            "double": str(round(2.718281828 + index, 9)),
            "bool": "true" if index % 2 == 0 else "false",
        }
        if type_name in type_values:
            return type_values[type_name]
        if type_name in ("string", "bytes"):
            return f'"test_{index}"'
        if field.is_enum:
            return "0"
        return "{}"

    @staticmethod
    def _generate_field_init(field, prefix="msg", index=0):
        """Generate setter assignment code for a single field."""
        var_name = to_camel_case(field.name)
        type_name = field.field_type
        result = ""

        if field.is_array:
            if field.size_option is not None:
                count = min(field.size_option, 3)
                if type_name in ("string", "bytes"):
                    items = [f'"test_{i}"' for i in range(count)]
                    pad = ['""' for _ in range(field.size_option - count)]
                elif type_name == "bool":
                    items = [str((42 + i) % 2) for i in range(count)]
                    pad = ["0" for _ in range(field.size_option - count)]
                elif type_name not in TestJsGen._PRIM_TYPES and not field.is_enum:
                    items = ["{}" for _ in range(count)]
                    pad = ["{}" for _ in range(field.size_option - count)]
                else:
                    items = [TestJsGen._get_dummy_value(field, i) for i in range(count)]
                    pad = ["0" for _ in range(field.size_option - count)]
                arr_literal = "[" + ", ".join(items + pad) + "]"
                result += f"    {prefix}.{var_name} = {arr_literal};\n"
            elif field.max_size is not None:
                num_elements = min(field.max_size, 3)
                if type_name in ("string", "bytes"):
                    items = [f'"test_{i}"' for i in range(num_elements)]
                elif type_name == "bool":
                    items = [str((42 + i) % 2) for i in range(num_elements)]
                elif type_name not in TestJsGen._PRIM_TYPES and not field.is_enum:
                    items = ["{}" for _ in range(num_elements)]
                else:
                    items = [TestJsGen._get_dummy_value(field, i) for i in range(num_elements)]
                arr_literal = "[" + ", ".join(items) + "]"
                result += f"    {prefix}.{var_name}Count = {num_elements};\n"
                result += f"    {prefix}.{var_name}Data = {arr_literal};\n"
        elif type_name in ("string", "bytes"):
            if field.size_option is not None:
                result += f'    {prefix}.{var_name} = "test_string";\n'
            elif field.max_size is not None:
                # Clamp the test string to the field's max_size so length stays
                # within capacity (length > max_size is rejected by decoders).
                test_str = "test_string"[:field.max_size]
                result += f'    {prefix}.{var_name}Length = {len(test_str)};\n'
                result += f'    {prefix}.{var_name}Data = "{test_str}";\n'
            else:
                result += f'    {prefix}.{var_name} = "test_string";\n'
        elif type_name not in TestJsGen._PRIM_TYPES and not field.is_enum:
            # Single nested message: the setter accepts a plain object.
            result += f"    {prefix}.{var_name} = {{}};\n"
        else:
            result += f"    {prefix}.{var_name} = {TestJsGen._get_dummy_value(field, index)};\n"

        return result

    @staticmethod
    def generate(package, imported_packages=None):
        """Generate JavaScript round-trip test code for a package."""
        package_kebab = package.name.replace('_', '-')

        yield '/**\n'
        yield ' * Automatically generated round-trip test code for struct-frame messages.\n'
        yield ' * For every message in the package this file populates fields with\n'
        yield ' * deterministic dummy values, encodes via BufferWriter, decodes back via\n'
        yield ' * AccumulatingReader and verifies that the decoded message matches the\n'
        yield ' * original. Every message is exercised against all five frame profiles.\n'
        yield f' * Generated by struct-frame {version}.\n'
        yield ' */\n\n'

        yield '"use strict";\n\n'

        yield "const {\n"
        yield "    BufferWriter, AccumulatingReader,\n"
        yield "    ProfileStandardConfig, ProfileSensorConfig, ProfileIPCConfig,\n"
        yield "    ProfileBulkConfig, ProfileNetworkConfig,\n"
        yield "} = require('./frame-profiles');\n"
        yield f"const Pkg = require('./{package_kebab}.structframe');\n"
        yield "const { getMessageInfo } = Pkg;\n"
        if imported_packages:
            for imp in imported_packages:
                imp_kebab = imp.replace('_', '-')
                yield f"const {pascal_case(imp)}Pkg = require('./{imp_kebab}.structframe');\n"
        yield "\n"

        # Profile name -> writer/reader/has_pkg_id/max_payload table.
        # Profiles without ``hasPkgId`` cannot encode messages with msg_id > 255.
        # Profiles with a finite ``maxPayload`` reject messages whose ``_size`` exceeds it.
        yield "const PROFILES = [\n"
        yield "    { name: 'ProfileStandard', config: ProfileStandardConfig, hasPkgId: false, maxPayload: 255 },\n"
        yield "    { name: 'ProfileSensor',   config: ProfileSensorConfig,   hasPkgId: false, maxPayload: null },\n"
        yield "    { name: 'ProfileIPC',      config: ProfileIPCConfig,      hasPkgId: false, maxPayload: null },\n"
        yield "    { name: 'ProfileBulk',     config: ProfileBulkConfig,     hasPkgId: true,  maxPayload: 65535 },\n"
        yield "    { name: 'ProfileNetwork',  config: ProfileNetworkConfig,  hasPkgId: true,  maxPayload: 65535 },\n"
        yield "];\n\n"

        # Every message with an id is round-tripped, including messages with a ``oneof``:
        # the discriminator selects the first variant (its payload bytes stay at the
        # zeroed default, which is a valid value for every variant type).
        testable_messages = [(key, msg) for key, msg in package.sortedMessages().items()
                             if msg.id is not None]

        for key, msg in testable_messages:
            struct_name = msg.name
            func_name = f'createTest{struct_name}'
            yield f'function {func_name}() {{\n'
            yield f'    const msg = new Pkg.{struct_name}();\n'
            field_index = 0
            for field_key, field in msg.fields.items():
                yield TestJsGen._generate_field_init(field, "msg", field_index)
                field_index += 1
            for oneof_name, oneof in getattr(msg, 'oneofs', {}).items():
                if oneof.auto_discriminator and oneof.variant_info:
                    yield f'    msg.{to_camel_case(oneof_name)}Discriminator = {oneof.variant_info[0][0]};\n'
            yield '    return msg;\n'
            yield '}\n'
            yield f'module.exports.{func_name} = {func_name};\n\n'

        yield 'function verifyRoundtrip(msg, MsgCls, config, getInfoFn) {\n'
        yield '    try {\n'
        yield '        const bufSize = Math.max(2048, (MsgCls._size || 0) + 128);\n'
        yield '        const writer = new BufferWriter(config, bufSize);\n'
        yield '        const written = writer.write(msg);\n'
        yield '        if (!written) return [false, "encode failed"];\n'
        yield '        const encoded = writer.data();\n'
        yield '        if (!encoded || encoded.length === 0) return [false, "empty encoded buffer"];\n'
        yield '\n'
        yield '        const reader = new AccumulatingReader(config, getInfoFn, Math.max(4096, bufSize * 2));\n'
        yield '        reader.addData(Buffer.from(encoded));\n'
        yield '        const result = reader.next();\n'
        yield '        if (!result || !result.valid) return [false, "parse failed"];\n'
        yield '        if (result.msgId !== MsgCls._msgid) {\n'
        yield '            return [false, `msg_id mismatch: expected ${MsgCls._msgid}, got ${result.msgId}`];\n'
        yield '        }\n'
        yield '\n'
        yield '        const decoded = MsgCls.deserialize(result);\n'
        yield '        if (!decoded) return [false, "deserialize returned null"];\n'
        yield '\n'
        yield '        const a = msg.serialize();\n'
        yield '        const b = decoded.serialize();\n'
        yield '        if (a.length !== b.length || !Buffer.from(a).equals(Buffer.from(b))) {\n'
        yield '            return [false, "decoded data differs from original"];\n'
        yield '        }\n'
        yield '        return [true, ""];\n'
        yield '    } catch (e) {\n'
        yield '        return [false, `exception: ${e && e.message ? e.message : e}`];\n'
        yield '    }\n'
        yield '}\n\n'

        yield 'function isCompatible(MsgCls, hasPkgId, maxPayload, getInfoFn) {\n'
        yield '    if (!hasPkgId && (MsgCls._msgid > 255)) {\n'
        yield '        return "msg_id > 255 requires has_pkg_id profile";\n'
        yield '    }\n'
        yield '    if (maxPayload !== null && (MsgCls._size || 0) > maxPayload) {\n'
        yield '        return "message exceeds profile max_payload";\n'
        yield '    }\n'
        yield '    if (getInfoFn(MsgCls._msgid) === undefined) {\n'
        yield '        return "msg_id not registered for this profile (likely cross-package mismatch)";\n'
        yield '    }\n'
        yield '    return null;\n'
        yield '}\n\n'

        for key, msg in testable_messages:
            struct_name = msg.name
            create_func = f'createTest{struct_name}'
            test_func = f'test{struct_name}'
            yield f'function {test_func}(config, getInfoFn) {{\n'
            yield f'    const msg = {create_func}();\n'
            yield f'    const [passed, reason] = verifyRoundtrip(msg, Pkg.{struct_name}, config, getInfoFn);\n'
            yield f'    return {{ passed, name: "{struct_name}", error: passed ? "" : reason }};\n'
            yield '}\n\n'

        yield f'const TEST_MESSAGE_COUNT = {len(testable_messages)};\n'
        yield 'module.exports.TEST_MESSAGE_COUNT = TEST_MESSAGE_COUNT;\n\n'

        yield '// Runs all message tests for one profile. Skipped (profile-incompatible)\n'
        yield '// messages are tracked separately from passes (NOT counted as passes);\n'
        yield '// tested[i] is set true when message i round-trips under this profile.\n'
        yield '// Returns [passed, skipped].\n'
        yield 'function runAllTests(config, getInfoFn, hasPkgId, maxPayload, tested, verbose) {\n'
        yield '    let passed = 0;\n'
        yield '    let skipped = 0;\n'
        for idx, (key, msg) in enumerate(testable_messages):
            struct_name = msg.name
            test_func = f'test{struct_name}'
            yield f'    {{\n'
            yield f'        const skip = isCompatible(Pkg.{struct_name}, hasPkgId, maxPayload, getInfoFn);\n'
            yield f'        if (skip !== null) {{\n'
            yield f'            skipped += 1;\n'
            yield f'            if (verbose) console.log(`[SKIP] {struct_name}: ${{skip}}`);\n'
            yield f'        }} else {{\n'
            yield f'            const r = {test_func}(config, getInfoFn);\n'
            yield f'            if (r.passed) {{\n'
            yield f'                passed += 1;\n'
            yield f'                tested[{idx}] = true;\n'
            yield f'                if (verbose) console.log(`[PASS] ${{r.name}}`);\n'
            yield f'            }} else if (verbose) {{\n'
            yield f'                console.log(`[FAIL] ${{r.name}}: ${{r.error}}`);\n'
            yield f'            }}\n'
            yield f'        }}\n'
            yield f'    }}\n'
        yield '    if (verbose) console.log(`  -> ${passed}/${TEST_MESSAGE_COUNT - skipped} passed (${skipped} skipped)`);\n'
        yield '    return [passed, skipped];\n'
        yield '}\n\n'

        yield 'function runRoundtripAllProfiles(verbose) {\n'
        yield '    verbose = !!verbose;\n'
        yield '    let allOk = true;\n'
        yield '    const tested = new Array(TEST_MESSAGE_COUNT).fill(false);\n'
        yield '    for (const p of PROFILES) {\n'
        yield '        if (verbose) console.log(`\\n--- ${p.name} ---`);\n'
        yield '        const [passed, skipped] = runAllTests(p.config, getMessageInfo, p.hasPkgId, p.maxPayload, tested, verbose);\n'
        yield '        const expected = TEST_MESSAGE_COUNT - skipped;\n'
        yield '        if (passed !== expected) {\n'
        yield '            allOk = false;\n'
        yield '            console.log(`[FAIL] ${p.name}: ${passed}/${expected} passed (${skipped} skipped)`);\n'
        yield '        } else if (verbose) {\n'
        yield '            console.log(`[OK] ${p.name}: ${passed}/${expected} passed (${skipped} skipped)`);\n'
        yield '        }\n'
        yield '    }\n'
        yield '    // Messages skipped under every profile are not exercised by this\n'
        yield '    // generated suite (e.g. cross-package messages the per-package registry\n'
        yield '    // cannot resolve). Reported loudly but non-fatally -- a profile that\n'
        yield '    // *attempts* a message and fails is already caught above.\n'
        yield '    const neverTested = [];\n'
        yield '    for (let i = 0; i < TEST_MESSAGE_COUNT; i++) { if (!tested[i]) neverTested.push(i); }\n'
        yield '    if (neverTested.length > 0) {\n'
        yield '        console.log(`[WARN] ${neverTested.length} message(s) skipped under every profile, not exercised by this suite (indices ${JSON.stringify(neverTested)})`);\n'
        yield '    }\n'
        yield '    return allOk;\n'
        yield '}\n'
        yield 'module.exports.runRoundtripAllProfiles = runRoundtripAllProfiles;\n\n'

        yield 'if (require.main === module) {\n'
        yield '    const verbose = process.argv.includes("-v") || process.argv.includes("--verbose");\n'
        yield f'    console.log("Running round-trip tests for package \'{package.name}\' across 5 profiles...");\n'
        yield '    const ok = runRoundtripAllProfiles(verbose);\n'
        yield '    if (ok) {\n'
        yield f'        console.log("[TEST PASSED] All round-trip tests for \'{package.name}\' succeeded.");\n'
        yield '        process.exit(0);\n'
        yield '    } else {\n'
        yield f'        console.log("[TEST FAILED] Round-trip tests for \'{package.name}\' had failures.");\n'
        yield '        process.exit(1);\n'
        yield '    }\n'
        yield '}\n'
