#!/usr/bin/env python3
# kate: replace-tabs on; indent-width 4;
"""
TypeScript and JavaScript code generator for struct-frame.

One generator writes both outputs: TypeScript as ES modules with type annotations and
``enum`` declarations, JavaScript as CommonJS with JSDoc types and frozen objects. The
message layout, accessors and codecs are the same code; ``Dialect`` holds what differs.
ts_gen.py and js_gen.py expose the two entry points.
"""

from struct_frame import version, NamingStyleC, pascal_case, build_enum_leading_comments, build_enum_values, get_discriminator_enum_name, build_discriminator_enum_values
from struct_frame.base import format_file_docs, length_clamp_needed
from struct_frame import literals as _lit
from struct_frame.ts_js_base import (
    to_camel_case,
    needs_default_bytes,
    field_props_literal,
    ts_default_bytes_literal,
    TYPE_SIZES,
    TS_TYPE_ANNOTATIONS,
    TS_ARRAY_TYPE_ANNOTATIONS,
    TS_TYPED_ARRAY_NAMES,
    READ_ARRAY_METHODS,
    WRITE_ARRAY_METHODS,
    BUFFER_READ_METHODS,
    BUFFER_WRITE_METHODS,
    calculate_field_layout,
)

_style_c = NamingStyleC()



def _ts_cap_counts(msg, indent):
    """After a raw copy into msg._buffer: cap each count/length at its max_size, as the
    variable decoder does (the fixed layout has room for max_size elements only)."""
    out = ''
    offset = 0
    for field in msg.fields.values():
        if (field.max_size is not None and length_clamp_needed(field.max_size)
                and (field.is_array or field.field_type in ("string", "bytes"))):
            rd, wr = ('readUInt16LE', 'writeUInt16LE') if field.max_size > 255 else ('readUInt8', 'writeUInt8')
            out += (f'{indent}if (msg._buffer.{rd}({offset}) > {field.max_size}) '
                    f'msg._buffer.{wr}({field.max_size}, {offset});\n')
        offset += field.size
    return out

class Dialect:
    """What differs between the TypeScript and the JavaScript output.

    Calling it picks a fragment: ``d(': number')`` is a type annotation in TypeScript and
    nothing in JavaScript; ``d('export ', '')`` likewise for any pair of alternatives.
    """

    def __init__(self, ts: bool):
        self.ts = ts
        # Enums are indented by 4 spaces in TypeScript and by 2 in JavaScript.
        self.enum_indent = '    ' if ts else '  '

    def __call__(self, ts_text: str, js_text: str = '') -> str:
        return ts_text if self.ts else js_text

    def jsdoc(self, js_type: str) -> str:
        """A JSDoc type (``{Buffer} ``) in JavaScript; TypeScript has real annotations."""
        return '' if self.ts else '{%s} ' % js_type

    def cast(self, expr: str, ts_type: str) -> str:
        """``expr as T`` in TypeScript, ``expr`` in JavaScript."""
        return f'{expr} as {ts_type}' if self.ts else expr

    def static(self, name: str, ts_type: str, value, comment: str = '') -> str:
        """A static class property: ``readonly`` and typed in TypeScript."""
        decl = f'static readonly {name}: {ts_type}' if self.ts else f'static {name}'
        return f'  {decl} = {value};{" // " + comment if comment else ""}\n'

    def export_name(self, name: str) -> str:
        """The CommonJS export after a JavaScript declaration (TypeScript exports inline)."""
        return '' if self.ts else f'module.exports.{name} = {name};'

    def enum_open(self, name: str) -> str:
        return f'export enum {name} {{\n' if self.ts else f'const {name} = Object.freeze({{\n'

    def enum_entry(self, key: str, value, comma: str) -> str:
        return f'    {key} = {value}{comma}' if self.ts else f'  {key}: {value}{comma}'

    def enum_close(self, name: str) -> str:
        return '}' if self.ts else f'}});\n{self.export_name(name)}'


TS = Dialect(ts=True)
JS = Dialect(ts=False)


class EnumGen():
    @staticmethod
    def generate(d, field, package_name):
        result = build_enum_leading_comments(field.comments)

        # Short name, without the package prefix
        result += d.enum_open(field.name)

        enum_values = build_enum_values(
            field, _style_c,
            value_generator=lambda name, _, val, comma: d.enum_entry(pascal_case(name), val, comma),
            comment_formatter=None if d.ts else (lambda comments: [d.enum_indent + c for c in comments]),
            skip_trailing_comma=True
        )

        result += '\n'.join(enum_values)
        result += '\n' + d.enum_close(field.name)

        return result

    @staticmethod
    def generate_for_message(d, field, msg_name):
        """Generate a prefixed enum for a message-nested enum.

        Neither language can nest an enum inside a class, so the enum is emitted at module
        scope with a prefixed name: MsgNameEnumName.
        """
        result = build_enum_leading_comments(field.comments)
        enum_name = f'{msg_name}{field.name}'
        result += d.enum_open(enum_name)

        entries = list(field.data.items())
        for i, (entry_name, (value, comments)) in enumerate(entries):
            for c in comments:
                result += f'{d.enum_indent}// {c}\n'
            comma = ',' if i < len(entries) - 1 else ''
            result += d.enum_entry(pascal_case(entry_name), value, comma) + '\n'

        result += d.enum_close(enum_name)
        return result

    @staticmethod
    def generate_discriminator_enum(d, oneof, msg_name):
        """Generate a discriminator enum for field_order oneofs."""
        if not oneof.auto_discriminator or oneof.discriminator_type != "field_order":
            return ''

        enum_name = get_discriminator_enum_name(oneof, msg_name)

        def none_entry():
            return d.enum_entry('None', 0, ',')

        def field_entry(field_name, field_order, is_last):
            return d.enum_entry(pascal_case(field_name), field_order, '' if is_last else ',')

        lines = build_discriminator_enum_values(oneof, none_entry, field_entry)
        result = f'/** Discriminator enum for {msg_name}.{oneof.name} oneof */\n'
        result += d.enum_open(enum_name)
        result += '\n'.join(lines) + '\n'
        result += d.enum_close(enum_name) + '\n'
        return result


class MessageClassGen():
    """Generate message classes that extend MessageBase."""

    @staticmethod
    def generate(d, msg, package_name, package, packages, equality=False):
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

        # TypeScript: the init and plain-object interfaces (only if there are fields)
        if d.ts and fields:
            result += MessageClassGen._generate_init_interface(d, package_msg_name, fields)
            result += MessageClassGen._generate_object_interface(d, package_msg_name, fields)

        # Generate class declaration
        result += f'{d("export ")}class {package_msg_name} extends MessageBase {{\n'

        # Package-qualified ID ((PACKAGE_ID << 8) | msgid) when the package has an ID,
        # as in C, C++, Python and C#: the writer takes the package byte from it and
        # frame.msgId reports it, so dispatching on _msgid / MSG_ID works for every profile.
        effective_msg_id = msg.id
        if msg.id is not None and package is not None and package.package_id is not None:
            effective_msg_id = (package.package_id << 8) | msg.id
        # Static properties. MSG_ID / MAX_SIZE are the public names; the underscore
        # forms are kept for existing code.
        result += d.static('_size', 'number', total_size)
        result += d.static('MAX_SIZE', 'number', total_size)
        if msg.id is not None:
            result += d.static('_msgid', 'number', effective_msg_id)
            result += d.static('MSG_ID', 'number', effective_msg_id)

        # Add magic numbers for checksum
        if msg.id is not None and msg.magic_bytes:
            magic = 'Checksum magic (based on field types and positions)'
            result += d.static('_magic1', 'number', msg.magic_bytes[0], magic)
            result += d.static('_magic2', 'number', msg.magic_bytes[1], magic)
            result += d.static('_baseSize', 'number', msg.base_size,
                               'Non-extension portion size (== _size when no extensions)')

        # Add variable message constants
        if msg.variable:
            result += d.static('_minSize', 'number', msg.min_size,
                               'Minimum size when all variable fields are empty')
            result += d.static('_isVariable', 'boolean', 'true',
                               'This message uses variable-length encoding')

        # Wire-format bytes with schema [default = ...] values applied to
        # unset fields (zero elsewhere). MessageBase's constructor uses this
        # to pre-fill _buffer instead of zero-allocating, so a fresh instance
        # (or a decoded buffer shorter than _size -- wire evolution) reads
        # back the schema default for any field it didn't explicitly set.
        if needs_default_bytes(msg):
            result += d.static('_defaultBytes', 'Uint8Array', ts_default_bytes_literal(msg.default_bytes))
        # Accessor properties of each schema field (used by isDefault(field)).
        result += d.static('_fieldProps', 'Record<string, readonly string[]>', field_props_literal(msg))

        result += '\n'

        # Constructor taking a buffer or an init object (TypeScript only names the
        # Init type when the message has fields)
        if not d.ts:
            result += f'  /**\n'
            result += f'   * Create a new {package_msg_name} instance.\n'
            result += f'   * @param {{Buffer|Object}} [bufferOrInit] - Buffer to wrap or init object with field values\n'
            result += f'   */\n'
        if fields or not d.ts:
            result += f'  constructor(bufferOrInit{d(f"?: Buffer | Uint8Array | {package_msg_name}Init")}) {{\n'
            result += f'    super(bufferOrInit instanceof Uint8Array || Buffer.isBuffer(bufferOrInit) ? bufferOrInit : undefined);\n'
            result += f'    if (bufferOrInit && !Buffer.isBuffer(bufferOrInit) && !(bufferOrInit instanceof Uint8Array)) {{\n'
            result += f'      this._applyInit({d.cast("bufferOrInit", "Record<string, unknown>")});\n'
            result += f'    }}\n'
            result += f'  }}\n\n'
        else:
            result += f'  constructor(buffer?: Buffer | Uint8Array) {{\n'
            result += f'    super(buffer);\n'
            result += f'  }}\n\n'

        # Generate getters and setters for each field
        for field_info in fields:
            result += MessageClassGen._generate_field_accessors(d, field_info, package_msg_name, packages)

        # Generate equals method if requested
        if equality:
            result += MessageClassGen.generate_equals_method(d, msg, package_msg_name, fields)

        # Generate variable message methods if this is a variable message
        if msg.variable:
            result += MessageClassGen._generate_variable_methods(d, msg, package_msg_name)
        else:
            # For non-variable messages, add a serialize() method that returns the buffer
            result += f'\n  /**\n'
            result += f'   * Serialize message to binary data.\n'
            result += f'   * Returns a copy of the internal buffer.\n'
            result += f'   * @returns {d.jsdoc("Buffer")}Buffer with serialized message data\n'
            result += f'   */\n'
            result += f'  serialize(){d(": Buffer")} {{\n'
            result += f'    return Buffer.from(this._buffer);\n'
            result += f'  }}\n'

        # Generate unified deserialize method for messages with MSG_ID
        if msg.id is not None:
            result += MessageClassGen._generate_unified_unpack(d, msg, package_msg_name)

        # Generate envelope methods if this is an envelope message
        if msg.is_envelope:
            result += MessageClassGen._generate_envelope_methods(d, msg, package_msg_name, package_name, packages)

        # toObject() for efficient repeated field reads
        if fields:
            result += MessageClassGen._generate_to_object_method(d, package_msg_name, fields)

        # Static getSize method
        result += f'  static getSize(){d(": number")} {{\n'
        result += f'    return {total_size};\n'
        result += f'  }}\n'

        result += '}\n'
        if not d.ts:
            result += d.export_name(package_msg_name) + '\n'
        return result + '\n'

    @staticmethod
    def _generate_unified_unpack(d, msg, package_msg_name):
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
        result += f'   * @param {d.jsdoc("Buffer|Object")}buffer Input buffer containing serialized message data, or FrameMsgInfo from frame parser\n'
        modes = '"wire"|"fixed"|"auto"'
        mode_param = d('mode', '[mode="auto"]')
        result += f'   * @param {d.jsdoc(modes)}{mode_param} Decode mode: "auto" (default, heuristic), "wire" (force wire decode), "fixed" (force fixed-layout)\n'
        result += f'   * @returns {d.jsdoc(package_msg_name)}New instance with deserialized data\n'
        result += f'   */\n'
        buffer_type = d(': Buffer | Uint8Array | { msgData: Uint8Array; msgLen: number }')
        mode_type = d(': "wire" | "fixed" | "auto"')
        result += f'  static deserialize(buffer{buffer_type}, mode{mode_type} = "auto"){d(": " + package_msg_name)} {{\n'
        if not msg.variable:
            result += '    void mode;  // a fixed-size message has a single layout\n'
        if msg.variable:
            result += f'    if (buffer && typeof buffer === "object" && "msgData" in buffer) {{\n'
            result += f'      const msgBuf = Buffer.from(buffer.msgData);\n'
            if wire_only_oneof:
                result += f'      // Discriminator-less variable oneof: only the wire encoding records\n'
                result += f'      // the active variant, so the fixed layout cannot be read.\n'
                result += f'      if (mode === "fixed") {{\n'
            elif has_variable_oneof:
                result += f'      // msgLen heuristic: minimal profiles always send _size bytes (fixed layout);\n'
                result += f'      // length-bearing profiles send wire-encoded size, which can also equal _size\n'
                result += f'      // when the largest union variant is active. The layouts differ at that\n'
                result += f'      // length (the wire form has the union length prefix), so a max-length wire\n'
                result += f'      // frame must be decoded with mode="wire" / deserializeWire().\n'
                result += f'      // A frame produced by a reader carries variableEncoding, which settles the\n'
                result += f'      // question without guessing from the length.\n'
                result += f'      const hint = {d("(buffer as { variableEncoding?: boolean })", "buffer")}.variableEncoding;\n'
                result += f'      if (mode === "fixed" || (mode !== "wire" && (hint === false || (hint === undefined && buffer.msgLen === {package_msg_name}._size)))) {{\n'
            else:
                result += f'      // msgLen heuristic: minimal profiles always send _size bytes (fixed layout);\n'
                result += f'      // length-bearing profiles send wire-encoded size, which can equal _size when\n'
                result += f'      // all variable fields are at max capacity — the two encodings are identical\n'
                result += f'      // in that case, so either decoder yields the same message.\n'
                result += f'      if (mode === "fixed" || (mode !== "wire" && buffer.msgLen === {package_msg_name}._size)) {{\n'
            result += f'        return {package_msg_name}.deserializeFixed(msgBuf);\n'
            result += f'      }}\n'
            result += f'      return {package_msg_name}._deserializeVariable(msgBuf);\n'
            result += f'    }}\n'
            result += f'    // buffer is now narrowed to Buffer | Uint8Array (msgData branch returned above)\n'
            result += f'    const buf{d(": Buffer")} = Buffer.isBuffer(buffer) ? buffer : Buffer.from({d.cast("buffer", "Uint8Array")});\n'
            result += f'    if (mode === "fixed") {{\n'
            result += f'      return {package_msg_name}.deserializeFixed(buf);\n'
            result += f'    }}\n'
            if wire_only_oneof:
                result += f'    // Discriminator-less variable oneof: always wire-encoded.\n'
            else:
                result += f'    if (mode === "auto" && buf.length === {package_msg_name}._size) {{\n'
                result += f'      return {package_msg_name}.deserializeFixed(buf);\n'
                result += f'    }}\n'
            result += f'    return {package_msg_name}._deserializeVariable(buf);\n'
            result += f'  }}\n'
            result += f'\n'
            result += f'  /** Decode a variable message from wire encoding (length-prefixed fields). */\n'
            result += f'  static deserializeWire(buffer{d(": Buffer | Uint8Array")}){d(": " + package_msg_name)} {{\n'
            result += f'    if (buffer instanceof Uint8Array && !Buffer.isBuffer(buffer)) {{\n'
            result += f'      buffer = Buffer.from(buffer);\n'
            result += f'    }}\n'
            result += f'    return {package_msg_name}._deserializeVariable({d.cast("buffer", "Buffer")});\n'
            result += f'  }}\n'
            result += f'\n'
            result += f'  /** Decode a variable message from fixed-width (minimal profile) encoding. */\n'
            result += f'  static deserializeFixed(buffer{d(": Buffer | Uint8Array")}){d(": " + package_msg_name)} {{\n'
            result += f'    if (buffer instanceof Uint8Array && !Buffer.isBuffer(buffer)) {{\n'
            result += f'      buffer = Buffer.from(buffer);\n'
            result += f'    }}\n'
            result += f'    const msg = new {package_msg_name}();\n'
            result += f'    {d("(buffer as Buffer)", "buffer")}.copy(msg._buffer);\n'
            result += _ts_cap_counts(msg, '    ')
            result += f'    return msg;\n'
        else:
            result += f'    const buf{d(": Buffer")} = (buffer && typeof buffer === "object" && "msgData" in buffer)\n'
            result += f'      ? Buffer.from(buffer.msgData)\n'
            result += f'      : Buffer.isBuffer(buffer) ? buffer : Buffer.from({d.cast("buffer", "Uint8Array")});\n'
            result += f'    // Fixed-size message - use direct copy\n'
            result += f'    const msg = new {package_msg_name}();\n'
            result += f'    buf.copy(msg._buffer);\n'
            result += _ts_cap_counts(msg, '    ')
            result += f'    return msg;\n'
        
        result += f'  }}\n'
        
        return result
    
    @staticmethod
    def _generate_envelope_methods(d, msg, package_msg_name, package_name, packages):
        """Generate envelope-specific helper methods for wrapping inner messages."""
        result = ''
        
        # Get the single oneof (validation ensures exactly one exists)
        oneof_name = list(msg.oneofs.keys())[0]
        oneof = msg.oneofs[oneof_name]
        
        result += f'\n  // ========================================\n'
        result += f'  // Envelope message helper methods\n'
        result += f'  // ========================================\n'
        
        # Build list of valid payload types
        payload_types = []
        for field_name, field in oneof.fields.items():
            payload_type = field.field_type
            payload_types.append((field_name, payload_type))
        
        # Create union type for valid payloads
        payload_union = ' | '.join([pt[1] for pt in payload_types])
        
        # Generate parameter list for envelope fields (non-oneof fields)
        field_params = []
        for f_name, f in msg.fields.items():
            base_ts_type = TS_TYPE_ANNOTATIONS.get(f.field_type, 'number')
            if f.field_type in ("string", "bytes"):
                ts_type = "string"
            elif f.is_array:
                ts_type = f'{base_ts_type}[]'
            else:
                ts_type = base_ts_type
            field_params.append(f'{to_camel_case(f.name)}{d("?: " + ts_type)}')

        # Build parameter list: payload first, then optional envelope fields
        all_params_list = [f'payload{d(": " + payload_union)}'] + field_params

        result += f'\n  /**\n'
        result += f'   * Create a {package_msg_name} envelope wrapping a payload message.\n'
        if d.ts:
            result += f'   * @param payload The message to wrap (must be one of: {payload_union})\n'
        else:
            result += f'   * @param {{{payload_union}}} payload The message to wrap\n'
        for f_name, f in msg.fields.items():
            result += f'   * @param {d(to_camel_case(f.name), "{*} [" + to_camel_case(f.name) + "]")} Envelope field value\n'
        result += f'   * @returns {d.jsdoc(package_msg_name)}A fully initialized {package_msg_name} envelope\n'
        result += f'   */\n'
        result += f'  static wrap({", ".join(all_params_list)}){d(": " + package_msg_name)} {{\n'
        result += f'    const envelope = new {package_msg_name}();\n'
        
        # Initialize envelope fields
        for f_name, f in msg.fields.items():
            camel_fname = to_camel_case(f.name)
            result += f'    if ({camel_fname} !== undefined) envelope.{camel_fname} = {camel_fname};\n'
        
        # Set the discriminator to the payload's message ID or field order
        if oneof.auto_discriminator:
            if oneof.discriminator_type == "msgid":
                result += f'    envelope.{to_camel_case(oneof_name)}Discriminator = {d("(payload.constructor as any)", "payload.constructor")}._msgid;\n'
            else:  # field_order - use enum values
                enum_name = get_discriminator_enum_name(oneof, package_msg_name)
                result += f'    // Set discriminator based on payload type\n'
                for idx, (field_name, payload_type) in enumerate(payload_types):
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
                result += f'   * @returns {d.jsdoc("number")}The message ID of the payload in the {oneof_name} union\n'
                result += f'   */\n'
                result += f'  getPayloadMessageId(){d(": number")} {{\n'
                result += f'    return this.{to_camel_case(oneof_name)}Discriminator;\n'
                result += f'  }}\n'
            else:  # field_order - return enum type
                enum_name = get_discriminator_enum_name(oneof, package_msg_name)
                result += f'\n  /**\n'
                result += f'   * Get the discriminator enum value for the wrapped payload.\n'
                result += f'   * @returns {d.jsdoc(enum_name)}The {enum_name} enum value for the active payload\n'
                result += f'   */\n'
                result += f'  getPayloadField(){d(": " + enum_name)} {{\n'
                result += f'    return this.{to_camel_case(oneof_name)}Discriminator;\n'
                result += f'  }}\n'
        
        # Generate helper to get the union offset (needed for envelope operations)
        result += f'\n  {d("private ")}_getUnionOffset(name{d(": string")}){d(": number")} {{\n'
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
    def _generate_variable_methods(d, msg, package_msg_name):
        """Generate the variable-length encoding methods of a message class."""
        result = ''
        
        # Add isVariable() instance method
        result += f'\n  /**\n'
        result += f'   * Check if this message uses variable-length encoding.\n'
        result += f'   * @returns {d.jsdoc("boolean")}true (this message is variable-length)\n'
        result += f'   */\n'
        result += f'  isVariable(){d(": boolean")} {{\n'
        result += f'    return true;\n'
        result += f'  }}\n'
        
        # Generate serializedSize method (formerly packSize)
        result += f'\n  /**\n'
        result += f'   * Calculate the serialized size using variable-length encoding.\n'
        result += f'   * @returns {d.jsdoc("number")}The size in bytes when serialized (between _minSize and _size)\n'
        result += f'   */\n'
        result += f'  serializedSize(){d(": number")} {{\n'
        result += f'    let size = 0;\n'
        
        for key, field in msg.fields.items():
            name = to_camel_case(field.name)
            if field.is_array and field.max_size is not None:
                # Variable array: count prefix + elements
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                count_size = 2 if field.max_size > 255 else 1
                if field.field_type in ("string", "bytes"):
                    element_size = field.element_size if field.element_size else 1
                else:
                    element_size = type_sizes.get(field.field_type, (field.size - count_size) // field.max_size)
                result += f'    size += {count_size} + (this.{name}Count * {element_size}); // {name}\n'
            elif field.field_type in ("string", "bytes") and field.max_size is not None:
                # Variable string: length prefix + bytes
                length_size = 2 if field.max_size > 255 else 1
                result += f'    size += {length_size} + this.{name}Length; // {name}\n'
            else:
                result += f'    size += {field.size}; // {name}\n'
        
        # Track _buffer offset for oneof discriminator reads
        sz_msg_offset = sum(f.size for f in msg.fields.values())
        # Oneofs: discriminator + union payload (or length-prefix + variant size for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                result += f'    size += {disc_bytes}; // {oneof_name} discriminator\n'
            if oneof.variable:
                result += f'    size += 2; // {oneof_name} variable-length prefix\n'
                if oneof.auto_discriminator:
                    disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                    disc_read_method = 'readUInt16LE' if oneof.discriminator_type == "msgid" else 'readUInt8'
                    result += f'    const _{oneof_name}Disc = this._buffer.{disc_read_method}({sz_msg_offset});\n'
                    sz_msg_offset += disc_bytes
                else:
                    result += f'    const _{oneof_name}Disc = 0;\n'
                result += f'    let _{oneof_name}VSize = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'    if (_{oneof_name}Disc === {disc_val}) _{oneof_name}VSize = {field_size};  // {field_name}\n'
                if oneof.min_size_override:
                    result += f'    if (_{oneof_name}VSize < {oneof.min_size_override}) _{oneof_name}VSize = {oneof.min_size_override};\n'
                result += f'    size += _{oneof_name}VSize; // {oneof_name} variant\n'
                sz_msg_offset += oneof.size
            elif oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                disc_read_method = 'readUInt16LE' if oneof.discriminator_type == "msgid" else 'readUInt8'
                result += f'    const _{oneof_name}TrimDisc = this._buffer.{disc_read_method}({sz_msg_offset});\n'
                sz_msg_offset += disc_bytes
                result += f'    let _{oneof_name}TLen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'    if (_{oneof_name}TrimDisc === {disc_val}) _{oneof_name}TLen = {field_size};\n'
                if oneof.min_size_override:
                    result += f'    if (_{oneof_name}TLen < {oneof.min_size_override}) _{oneof_name}TLen = {oneof.min_size_override};\n'
                result += f'    size += _{oneof_name}TLen; // {oneof_name} trimmed union payload\n'
                sz_msg_offset += oneof.size
            else:
                if oneof.auto_discriminator:
                    disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                    sz_msg_offset += disc_bytes
                result += f'    size += {oneof.size}; // {oneof_name} union payload\n'
                sz_msg_offset += oneof.size
        
        result += f'    return size;\n'
        result += f'  }}\n'
        
        # Generate serialize method (was packVariable)
        result += f'\n  /**\n'
        result += f'   * Serialize message using variable-length encoding.\n'
        result += f'   * @returns {d.jsdoc("Buffer")}Buffer with serialized data (only used bytes)\n'
        result += f'   */\n'
        result += f'  serialize(){d(": Buffer")} {{\n'
        result += f'    const size = this.serializedSize();\n'
        result += f'    const buffer = Buffer.alloc(size);\n'
        result += f'    let offset = 0;\n'
        
        msg_offset = 0
        for key, field in msg.fields.items():
            name = to_camel_case(field.name)
            field_type = field.field_type
            if field.is_array and field.max_size is not None:
                # Variable array: count prefix + elements
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                count_bytes = 2 if field.max_size > 255 else 1
                if field_type in ("string", "bytes"):
                    element_size = field.element_size if field.element_size else 1
                else:
                    element_size = type_sizes.get(field_type, (field.size - count_bytes) // field.max_size)
                max_len = field.max_size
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
                    # String array: each element is stored at its full size; copy the raw
                    # bytes (slicing the text by characters could overrun multi-byte UTF-8).
                    result += f'    this._buffer.copy(buffer, offset, {msg_offset + count_bytes}, {msg_offset + count_bytes} + {name}Count * {element_size});\n'
                    result += f'    offset += {name}Count * {element_size};\n'
                else:
                    # Buffer API write method; bool and enum elements are a uint8
                    write_method_name = BUFFER_WRITE_METHODS.get(field_type if not field.is_enum else "uint8", "writeUInt8")
                    result += f'    for (let i = 0; i < {name}Count; i++) {{\n'
                    result += f'      buffer.{write_method_name}(this.{name}Data[i], offset);\n'
                    result += f'      offset += {element_size};\n'
                    result += f'    }}\n'
            elif field_type in ("string", "bytes") and field.max_size is not None:
                # Variable string - copy from internal buffer (string is stored there)
                max_len = field.max_size
                length_bytes = 2 if field.max_size > 255 else 1
                result += f'    // {name}: variable string\n'
                result += f'    const {name}Len = this.{name}Length;\n'
                if length_bytes == 2:
                    result += f'    buffer.writeUInt16LE({name}Len, offset); offset += 2;\n'
                else:
                    result += f'    buffer.writeUInt8({name}Len, offset++);\n'
                # Copy string data from internal buffer (after the length field)
                result += f'    this._buffer.copy(buffer, offset, {msg_offset + length_bytes}, {msg_offset + length_bytes} + {name}Len);\n'
                result += f'    offset += {name}Len;\n'
            else:
                # Fixed field - copy from internal buffer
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
        result += f'\n  /**\n'
        result += f'   * Deserialize message from variable-length encoded buffer.\n'
        result += f'   * Internal method used by deserialize().\n'
        result += f'   * @param {d.jsdoc("Buffer")}buffer Input buffer with variable-length encoded data\n'
        result += f'   * @returns {d.jsdoc(package_msg_name)}New instance with deserialized data\n'
        result += f'   */\n'
        result += f'  static _deserializeVariable(buffer{d(": Buffer")}){d(": " + package_msg_name)} {{\n'
        result += f'    const msg = new {package_msg_name}();\n'
        result += f'    let offset = 0;\n'
        
        msg_offset = 0
        for key, field in msg.fields.items():
            name = to_camel_case(field.name)
            field_type = field.field_type
            field_lines = []
            min_prefix = 0
            if field.is_array and field.max_size is not None:
                # Variable array
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                count_bytes = 2 if field.max_size > 255 else 1
                if field_type in ("string", "bytes"):
                    element_size = field.element_size if field.element_size else 1
                else:
                    element_size = type_sizes.get(field_type, (field.size - count_bytes) // field.max_size)
                max_len = field.max_size
                min_prefix = count_bytes
                field_lines.append(f'// {name}: variable array')
                if count_bytes == 2:
                    field_lines.append(f'const {name}Wire = buffer.readUInt16LE(offset); offset += 2;')
                else:
                    field_lines.append(f'const {name}Wire = buffer.readUInt8(offset++);')
                # A count above max_size (from a sender whose schema allows more): keep the
                # first max_size elements and skip the rest, so later fields still line up.
                field_lines.append(f'const {name}Count = Math.min({name}Wire, {max_len});')
                field_lines.append(f'const {name}End = offset + {name}Wire * {element_size};')

                # Count write + element copy loop is identical for nested
                # struct, string, and primitive arrays.
                field_lines.append(f'// Write count to internal buffer')
                if count_bytes == 2:
                    field_lines.append(f'msg._buffer.writeUInt16LE({name}Count, {msg_offset});')
                else:
                    field_lines.append(f'msg._buffer.writeUInt8({name}Count, {msg_offset});')
                # Buffer.copy() clamps sourceEnd to the source length, so a truncated
                # frame would silently short-copy and leave later fields misaligned.
                field_lines.append(f'if ({name}End > buffer.length) {{')
                field_lines.append(f'  throw new RangeError("Truncated data reading {field.name}");')
                field_lines.append(f'}}')
                field_lines.append(f'for (let i = 0; i < {name}Count; i++) {{')
                field_lines.append(f'  buffer.copy(msg._buffer, {msg_offset + count_bytes} + i * {element_size}, offset, offset + {element_size});')
                field_lines.append(f'  offset += {element_size};')
                field_lines.append(f'}}')
                field_lines.append(f'offset = {name}End;')
            elif field_type in ("string", "bytes") and field.max_size is not None:
                # Variable string
                max_len = field.max_size
                length_bytes = 2 if field.max_size > 255 else 1
                min_prefix = length_bytes
                field_lines.append(f'// {name}: variable string')
                if length_bytes == 2:
                    field_lines.append(f'const {name}Wire = buffer.readUInt16LE(offset); offset += 2;')
                else:
                    field_lines.append(f'const {name}Wire = buffer.readUInt8(offset++);')
                # A length above max_size: keep max_size bytes and skip the rest.
                field_lines.append(f'const {name}Len = Math.min({name}Wire, {max_len});')
                field_lines.append(f'// Write length to internal buffer')
                if length_bytes == 2:
                    field_lines.append(f'msg._buffer.writeUInt16LE({name}Len, {msg_offset});')
                else:
                    field_lines.append(f'msg._buffer.writeUInt8({name}Len, {msg_offset});')
                field_lines.append(f'if (offset + {name}Wire > buffer.length) {{')
                field_lines.append(f'  throw new RangeError("Truncated data reading {field.name}");')
                field_lines.append(f'}}')
                field_lines.append(f'buffer.copy(msg._buffer, {msg_offset + length_bytes}, offset, offset + {name}Len);')
                field_lines.append(f'offset += {name}Wire;')
            else:
                # Fixed field
                min_prefix = field.size
                field_lines.append(f'// {name}: fixed size ({field.size} bytes)')
                field_lines.append(f'if (offset + {field.size} > buffer.length) {{')
                field_lines.append(f'  throw new RangeError("Truncated data reading {field.name}");')
                field_lines.append(f'}}')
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
                disc_read = f'msg._buffer.readUInt16LE({msg_offset - 2})' if oneof.discriminator_type == "msgid" else f'msg._buffer.readUInt8({msg_offset - 1})'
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
    def generate_equals_method(d, msg, package_msg_name, fields):
        """Generate equals() method for equality comparison."""
        result = '\n'
        if not d.ts:
            result += f'  /**\n'
            result += f'   * Compare this message with another for equality.\n'
            result += f'   * @param {{{package_msg_name}}} other - The other message to compare with\n'
            result += f'   * @returns {{boolean}} - True if the messages are equal\n'
            result += f'   */\n'
        result += f'  equals(other{d(": " + package_msg_name)}){d(": boolean")} {{\n'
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
    def _generate_init_interface(d, class_name, fields):
        """Generate the Init interface for a message class."""
        result = f'export interface {class_name}Init {{\n'
        
        for field_info in fields:
            ts_type = MessageClassGen._get_ts_type_for_field(d, field_info, for_init=True)
            result += f'  {field_info.name}?: {ts_type};\n'

        result += '}\n\n'
        return result

    @staticmethod
    def _generate_object_interface(d, class_name, fields):
        """Generate the Object interface returned by toObject()."""
        result = f'export interface {class_name}Object {{\n'
        for field_info in fields:
            ts_type = MessageClassGen._get_ts_type_for_field(d, field_info)
            result += f'  {field_info.name}: {ts_type};\n'
        result += '}\n\n'
        return result

    @staticmethod
    def _generate_to_object_method(d, class_name, fields):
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
        result += f'   * @returns {d.jsdoc("Object")}Plain object with all field values decoded\n'
        result += '   */\n'
        result += f'  toObject(){d(": " + class_name + "Object")} {{\n'
        result += '    return {\n'
        for field_info in fields:
            name = field_info.name
            field_type = field_info.field_type
            offset = field_info.offset
            if field_info.is_array or field_info.is_nested:
                # Arrays and nested structs: delegate to getter
                result += f'      {name}: this.{name},\n'
            elif field_type in ("string", "bytes"):
                # Strings: delegate to wrapper (UTF-8 decode cannot be trivially inlined)
                size = field_info.element_size or field_info.size
                result += f'      {name}: this._readString({offset}, {size}),\n'
            elif field_type == "bool":
                result += f'      {name}: this._buffer.readUInt8({offset}) !== 0,\n'
            else:
                # Scalar primitive: inline the Buffer read directly
                actual_type = "uint8" if field_info.is_enum else field_type
                buf_read = BUFFER_READ_METHODS.get(actual_type, "readUInt8")
                result += f'      {name}: this._buffer.{buf_read}({offset}),\n'
        result += '    };\n'
        result += '  }\n'
        return result
    
    @staticmethod
    def _get_ts_type_for_field(d, field_info, for_init: bool = False):
        """Get the TypeScript type annotation for a field.

        When for_init=True the returned type is used in the Init interface, so
        numeric array fields accept ArrayLike<number/bigint> (plain arrays and
        typed arrays both satisfy it).  When for_init=False the returned type is
        used in the Object interface / toObject() return type, matching the actual
        getter return type (e.g. Int32Array).
        """
        field_type = field_info.field_type

        if field_info.is_array:
            if field_info.is_nested:
                return f'({field_info.nested_type} | Record<string, unknown>)[]'
            elif field_type in ("string", "bytes"):
                return 'string[]'
            else:
                if field_info.is_enum:
                    field_type = "uint8"
                typed_arr = TS_TYPED_ARRAY_NAMES.get(field_type)
                if typed_arr:
                    if for_init:
                        # Init interface must accept plain number[] literals; use
                        # ArrayLike so both number[] and typed arrays are valid.
                        elem_type = "bigint" if field_type in ("int64", "uint64") else "number"
                        return f'ArrayLike<{elem_type}>'
                    return typed_arr
                return f'{TS_ARRAY_TYPE_ANNOTATIONS.get(field_type, "number")}[]'
        elif field_info.is_nested:
            if for_init:
                return f'{field_info.nested_type} | Record<string, unknown>'
            return field_info.nested_type
        elif field_type in ("string", "bytes"):
            return 'string'
        else:
            if field_info.is_enum:
                field_type = "uint8"
            return TS_TYPE_ANNOTATIONS.get(field_type, "number")
    
    @staticmethod
    def _generate_field_accessors(d, field_info, class_name, packages):
        """Generate getter and setter for a single field."""
        field_type = field_info.field_type
        result = ''
        
        # Add comments if present
        for comment in field_info.comments:
            result += f'{comment}\n'
        
        if field_info.is_array:
            result += MessageClassGen._generate_array_accessors(d, field_info)
        elif field_info.is_nested:
            result += MessageClassGen._generate_nested_accessors(d, field_info)
        elif field_type in ("string", "bytes"):
            result += MessageClassGen._generate_string_accessors(d, field_info)
        elif field_info.is_enum or field_type in TYPE_SIZES:
            result += MessageClassGen._generate_primitive_accessors(d, field_info)
        
        return result
    
    @staticmethod
    def _generate_primitive_accessors(d, field_info):
        """Generate accessors for primitive types."""
        name = field_info.name
        offset = field_info.offset
        field_type = field_info.field_type
        
        # Handle enum as uint8
        if field_info.is_enum:
            field_type = "uint8"
        
        ts_type = d(': ' + TS_TYPE_ANNOTATIONS.get(field_type, 'number'))
        
        # Boolean needs special transforms (readUInt8 + !== 0, writeUInt8 + ternary)
        if field_type == "bool":
            result = f'  get {name}(){ts_type} {{\n'
            result += f'    return this._buffer.readUInt8({offset}) !== 0;\n'
            result += f'  }}\n'
            result += f'  set {name}(value{ts_type}) {{\n'
            result += f'    this._buffer.writeUInt8(value ? 1 : 0, {offset});\n'
            result += f'  }}\n\n'
        else:
            # Inline the Buffer method call directly — eliminates the MessageBase
            # wrapper hop on the hot read path (getter → Buffer, not getter → wrapper → Buffer).
            # Note: Buffer.readXxx(offset) but Buffer.writeXxx(value, offset) — different arg order.
            buf_read = BUFFER_READ_METHODS.get(field_type, "readUInt8")
            buf_write = BUFFER_WRITE_METHODS.get(field_type, "writeUInt8")
            result = f'  get {name}(){ts_type} {{\n'
            result += f'    return this._buffer.{buf_read}({offset});\n'
            result += f'  }}\n'
            result += f'  set {name}(value{ts_type}) {{\n'
            result += f'    this._buffer.{buf_write}(value, {offset});\n'
            result += f'  }}\n\n'
        
        return result
    
    @staticmethod
    def _generate_string_accessors(d, field_info):
        """Generate accessors for string types."""
        name = field_info.name
        offset = field_info.offset
        size = field_info.element_size or field_info.size
        
        result = f'  get {name}(){d(": string")} {{\n'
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
            result += f'  set {name}(value{d(": string")}) {{\n'
            result += f'    const written = this._writeString({offset}, {size}, value);\n'
            result += f'    this._buffer.{length_write}(written, {length_offset});\n'
            result += f'  }}\n\n'
        else:
            result += f'  set {name}(value{d(": string")}) {{\n'
            result += f'    this._writeString({offset}, {size}, value);\n'
            result += f'  }}\n\n'

        return result
    
    @staticmethod
    def _generate_nested_accessors(d, field_info):
        """Accessors for a singular nested message field.

        The getter returns a view into this message's buffer, so `msg.pos.lat = 1` writes
        through; the setter copies a message or a plain object.
        """
        name = field_info.name
        offset = field_info.offset
        size = field_info.element_size
        nested_type = field_info.nested_type
        result = f'  get {name}(){d(": " + nested_type)} {{\n'
        result += f'    return new {nested_type}(this._buffer.subarray({offset}, {offset + size}));\n'
        result += f'  }}\n'
        result += f'  set {name}(value{d(": " + nested_type + " | Record<string, unknown>")}) {{\n'
        result += f'    if (Array.isArray(value)) throw new TypeError("{name} is a single {nested_type}, not an array");\n'
        result += f'    this._writeStructArray({offset}, 1, {size}, [value], {nested_type});\n'
        result += f'  }}\n\n'
        return result

    @staticmethod
    def _generate_array_accessors(d, field_info):
        """Generate accessors for array types."""
        name = field_info.name
        offset = field_info.offset
        field_type = field_info.field_type
        length = field_info.array_length
        elem_size = field_info.element_size
        
        if field_info.is_nested:
            # Struct array
            nested_type = field_info.nested_type
            result = f'  get {name}(){d(": " + nested_type + "[]")} {{\n'
            result += f'    return this._readStructArray({offset}, {length}, {nested_type});\n'
            result += f'  }}\n'
            result += f'  set {name}(value{d(f": ({nested_type} | Record<string, unknown>)[]")}) {{\n'
            result += f'    this._writeStructArray({offset}, {length}, {elem_size}, value, {nested_type});\n'
            result += f'  }}\n\n'
        elif field_type in ("string", "bytes"):
            # String array: fixed-size elements, each a string
            result = f'  get {name}(){d(": string[]")} {{\n'
            result += f'    const result{d(": string[]")} = [];\n'
            result += f'    for (let i = 0; i < {length}; i++) {{\n'
            result += f'      result.push(this._readString({offset} + i * {elem_size}, {elem_size}));\n'
            result += f'    }}\n'
            result += f'    return result;\n'
            result += f'  }}\n'
            result += f'  set {name}(value{d(": string[]")}) {{\n'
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
            typed_arr = TS_TYPED_ARRAY_NAMES.get(field_type, "Uint8Array")
            # Setter accepts ArrayLike so callers can pass plain number[] or a typed array
            elem_type = "bigint" if field_type in ("int64", "uint64") else "number"

            result = f'  get {name}(){d(": " + typed_arr)} {{\n'
            result += f'    return this.{read_method}({offset}, {length});\n'
            result += f'  }}\n'
            result += f'  set {name}(value{d(f": ArrayLike<{elem_type}>")}) {{\n'
            result += f'    this.{write_method}({offset}, {length}, value);\n'
            result += f'  }}\n\n'
        
        return result


class FileGen():
    @staticmethod
    def generate(d, package, packages=None, equality=False):
        yield '/* Automatically generated struct frame header */\n'
        yield '/* Generated by struct-frame %s. */\n\n' % version
        yield format_file_docs(package, '// ')
        yield d('', '"use strict";\n\n')

        # Only import MessageBase if there are messages. Buffer comes from the runtime's
        # bytes module (Node's Buffer, or a Uint8Array-based one where there is none).
        if package.messages:
            yield d("import { Buffer } from './bytes';\n",
                    "const { Buffer } = require('./bytes');\n")
            yield d("import { MessageBase } from './struct-base';\n",
                    "const { MessageBase } = require('./struct-base');\n")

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

        # Import (TypeScript) or require (JavaScript) cross-package types
        for ext_package, type_names in sorted(external_types.items()):
            module = ext_package.replace('_', '-')
            if d.ts:
                yield "import { %s } from './%s.structframe';\n" % (', '.join(sorted(type_names)), module)
            else:
                for t in sorted(type_names):
                    yield "const { %s } = require('./%s.structframe');\n" % (t, module)

        if d.ts or external_types:
            yield "\n"

        # Add package ID constant if present
        if package.package_id is not None:
            yield f'/* Package ID for extended message IDs */\n'
            yield d(f'export const PACKAGE_ID = {package.package_id};\n\n',
                    f'const PACKAGE_ID = {package.package_id};\n{d.export_name("PACKAGE_ID")}\n\n')

        consts = _lit.package_consts(package)
        if consts:
            yield '/* Constants */\n'
            for const in consts:
                lines = _lit.doc_lines(const.comments)
                if lines:
                    yield '/**\n' + ''.join(f' * {line}'.rstrip() + '\n' for line in lines) + ' */\n'
                cname = _lit.const_name(const)
                value = _lit.js_scalar(const.const_type, const.value)
                yield d(f'export const {cname}: {_lit.ts_type(const.const_type)} = {value};\n',
                        f'const {cname} = {value};\n{d.export_name(cname)}\n')
            yield '\n'

        package_name_pascal = pascal_case(package.name)

        if package.enums:
            yield '/* Enum definitions */\n'
            for key, enum in package.enums.items():
                yield EnumGen.generate(d, enum, package_name_pascal) + '\n\n'

        # Generate nested message enums (prefixed at module scope)
        has_nested_enums = False
        for key, msg in package.messages.items():
            structName = msg.name
            if msg.enums:
                if not has_nested_enums:
                    yield '/* Nested message enums (prefixed at module scope) */\n'
                    has_nested_enums = True
                for enum_name, enum in msg.enums.items():
                    yield EnumGen.generate_for_message(d, enum, structName) + '\n\n'

        # Generate discriminator enums for field_order oneofs (must come before message definitions)
        has_discriminator_enums = False
        for key, msg in package.messages.items():
            structName = msg.name
            for oneof_name, oneof in msg.oneofs.items():
                enum_code = EnumGen.generate_discriminator_enum(d, oneof, structName)
                if enum_code:
                    if not has_discriminator_enums:
                        yield '/* Oneof discriminator enums */\n'
                        has_discriminator_enums = True
                    yield enum_code + '\n'

        if package.messages:
            yield '/* Message class definitions */\n'
            for key, msg in package.sortedMessages().items():
                yield MessageClassGen.generate(d, msg, package_name_pascal, package, packages or {}, equality) + '\n'
            yield '\n'

        if package.messages:
            # Only generate getMessageInfo if there are messages with IDs
            messages_with_id = [
                msg for key, msg in package.sortedMessages().items() if msg.id is not None]
            if messages_with_id:
                yield from FileGen._get_message_info(d, package, messages_with_id)
                yield from FileGen._decode_message(d, messages_with_id)
            yield '\n'

    @staticmethod
    def _get_message_info(d, package, messages):
        """Emit getMessageInfo(msgId): size, magic bytes and layout facts for a message ID."""
        # Indented by 4 spaces in TypeScript and by 2 in JavaScript, like the enums.
        i = '    ' if d.ts else '  '
        if d.ts:
            yield "import { MessageInfo } from './frame-profiles';\n\n"
        else:
            yield '/**\n'
            yield ' * Get message info (size and magic numbers) for a message ID.\n'
            if package.package_id is not None:
                yield ' * @param {number} msgId - 16-bit message ID (pkg_id << 8 | local_msg_id)\n'
            else:
                yield ' * @param {number} msgId - Message ID\n'
            yield ' * @returns {{size: number, minSize: number, isVariable: boolean, magic1: number, magic2: number}|undefined}\n'
            yield ' */\n'
        yield f'{d("export ")}function getMessageInfo(msgId{d(": number")}){d(": MessageInfo | undefined")} {{\n'
        if package.package_id is not None:
            # With a package ID the message ID is 16-bit (package_id << 8 | msg_id)
            yield f'{i}// Extract package ID and message ID from 16-bit message ID\n'
            yield f'{i}const pkg_id = (msgId >> 8) & 0xFF;\n'
            yield f'{i}const local_msg_id = msgId & 0xFF;\n'
            yield f'{i}\n'
            yield f'{i}// Check if this is our package\n'
            yield f'{i}if (pkg_id !== PACKAGE_ID) {{\n'
            yield f'{i}{i}return undefined;\n'
            yield f'{i}}}\n'
            yield f'{i}\n'
            yield f'{i}switch (local_msg_id) {{\n'
        else:
            yield f'{i}switch (msgId) {{\n'

        for msg in messages:
            name = msg.name
            # minSize for the cntLenErrors range check: MIN_SIZE for variable
            # messages, BASE_SIZE otherwise (extensions may be truncated) — matches c_gen
            min_size = msg.min_size if msg.variable else msg.base_size
            is_variable = 'true' if msg.variable else 'false'
            # With a package ID the switch is on the local ID; _msgid is package-qualified.
            case = str(msg.id) if package.package_id is not None else f'{name}._msgid'
            yield (f'{i}{i}case {case}: return {{ size: {name}._size, minSize: {min_size}, '
                   f'isVariable: {is_variable}, magic1: {name}._magic1, magic2: {name}._magic2, '
                   f'baseSize: {name}._baseSize }};\n')

        if d.ts:
            yield '        default: return undefined;\n'
            yield '    }\n'
        else:
            yield '    default: break;\n'
            yield '  }\n'
            yield '  return undefined;\n'
        yield '}\n'
        if not d.ts:
            yield d.export_name('getMessageInfo') + '\n'

    @staticmethod
    def _decode_message(d, messages):
        """Emit decodeMessage(frame): deserialize a reader's frame into its message class.

        Dispatches on the package-qualified _msgid, which is what frame.msgId reports.
        """
        names = [m.name for m in messages]
        yield '\n/**\n'
        yield ' * Decode a frame from a reader into the message class for its ID.\n'
        yield ' * Returns undefined for an invalid frame or an ID this package does not define,\n'
        yield ' * so one reader can feed several packages\' decodeMessage in turn.\n'
        yield ' */\n'
        if d.ts:
            yield ('export function decodeMessage(frame: { valid?: boolean; msgId: number; '
                   'msgData: Uint8Array; msgLen: number }): ' + ' | '.join(names) + ' | undefined {\n')
        else:
            yield 'function decodeMessage(frame) {\n'
        yield '    if (frame.valid === false) return undefined;\n'
        yield '    switch (frame.msgId) {\n'
        for name in names:
            yield f'        case {name}._msgid: return {name}.deserialize(frame);\n'
        yield '        default: return undefined;\n'
        yield '    }\n'
        yield '}\n'
        if not d.ts:
            yield d.export_name('decodeMessage') + '\n'


# =============================================================================
# Round-trip test code generator
# =============================================================================

# Field type set for primitives (used by the test generator below).
_PRIM_TYPES = {"uint8", "int8", "uint16", "int16", "uint32", "int32",
                  "uint64", "int64", "float", "double", "bool"}


class TestGen():
    """Generator for round-trip test code with dummy values."""

    @staticmethod
    def _get_dummy_value(d, field, index=0):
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
        # Nested struct - empty plain object accepted by the init applier
        return "{}"

    @staticmethod
    def _generate_field_init(d, field, prefix="msg", index=0):
        """Generate setter assignment code for a single field."""
        var_name = to_camel_case(field.name)
        type_name = field.field_type
        result = ""

        # Variable arrays / nested struct fields are modelled as arrays.
        if field.is_array:
            if field.size_option is not None:
                count = min(field.size_option, 3)
                if type_name in ("string", "bytes"):
                    items = [f'"test_{i}"' for i in range(count)]
                    pad = ['""' for _ in range(field.size_option - count)]
                elif type_name == "bool":
                    # Setters for primitive bool arrays accept ``number[]``.
                    items = [str((42 + i) % 2) for i in range(count)]
                    pad = ["0" for _ in range(field.size_option - count)]
                elif type_name not in _PRIM_TYPES and not field.is_enum:
                    # Nested struct array - use empty object literals
                    items = ["{}" for _ in range(count)]
                    pad = ["{}" for _ in range(field.size_option - count)]
                else:
                    items = [TestGen._get_dummy_value(d, field, i) for i in range(count)]
                    pad = ["0" for _ in range(field.size_option - count)]
                arr_literal = "[" + ", ".join(items + pad) + "]"
                result += f"    {prefix}.{var_name} = {arr_literal};\n"
            elif field.max_size is not None:
                num_elements = min(field.max_size, 3)
                if type_name in ("string", "bytes"):
                    items = [f'"test_{i}"' for i in range(num_elements)]
                elif type_name == "bool":
                    items = [str((42 + i) % 2) for i in range(num_elements)]
                elif type_name not in _PRIM_TYPES and not field.is_enum:
                    items = ["{}" for _ in range(num_elements)]
                else:
                    items = [TestGen._get_dummy_value(d, field, i) for i in range(num_elements)]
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
        elif type_name not in _PRIM_TYPES and not field.is_enum:
            # Single nested message: the setter accepts a plain object.
            result += f"    {prefix}.{var_name} = {{}};\n"
        else:
            result += f"    {prefix}.{var_name} = {TestGen._get_dummy_value(d, field, index)};\n"

        return result

    @staticmethod
    def generate(d, package, imported_packages=None):
        """Generate the round-trip test module for a package."""
        package_kebab = package.name.replace('_', '-')

        yield '/**\n'
        yield ' * Automatically generated round-trip test code for struct-frame messages.\n'
        yield ' * For every message in the package this file populates fields with\n'
        yield ' * deterministic dummy values, encodes via BufferWriter, decodes back via\n'
        yield ' * AccumulatingReader and verifies that the decoded message matches the\n'
        yield ' * original. Every message is exercised against all five frame profiles.\n'
        yield f' * Generated by struct-frame {version}.\n'
        yield ' */\n\n'

        yield d('', '"use strict";\n\n')
        yield d("import {\n", "const {\n")
        yield "    BufferWriter, AccumulatingReader,\n"
        yield "    ProfileStandardConfig, ProfileSensorConfig, ProfileIPCConfig,\n"
        yield "    ProfileBulkConfig, ProfileNetworkConfig,\n"
        yield d("} from './frame-profiles';\n", "} = require('./frame-profiles');\n")
        yield d("import { Buffer } from './bytes';\n", "const { Buffer } = require('./bytes');\n")
        if d.ts:
            yield f"import * as Pkg from './{package_kebab}.structframe';\n"
            yield f"import {{ getMessageInfo }} from './{package_kebab}.structframe';\n"
        else:
            yield f"const Pkg = require('./{package_kebab}.structframe');\n"
            yield "const { getMessageInfo } = Pkg;\n"
        if imported_packages:
            for imp in imported_packages:
                imp_kebab = imp.replace('_', '-')
                yield d(f"import * as {pascal_case(imp)}Pkg from './{imp_kebab}.structframe';\n",
                        f"const {pascal_case(imp)}Pkg = require('./{imp_kebab}.structframe');\n")
        yield "\n"

        # Profile name -> config/has_pkg_id/max_payload table.
        # Profiles without ``has_pkg_id`` cannot encode messages with msg_id > 255.
        # Profiles with a finite ``maxPayload`` reject messages whose ``_size`` exceeds it.
        if d.ts:
            yield "interface ProfileEntry {\n"
            yield "    name: string;\n"
            yield "    config: any;\n"
            yield "    hasPkgId: boolean;\n"
            yield "    maxPayload: number | null;\n"
            yield "}\n\n"

        yield f"const PROFILES{d(': ProfileEntry[]')} = [\n"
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

        # Per-message factory functions.
        for key, msg in testable_messages:
            struct_name = msg.name
            func_name = f'createTest{struct_name}'
            yield f'{d("export ")}function {func_name}(){d(": Pkg." + struct_name)} {{\n'
            yield f'    const msg = new Pkg.{struct_name}();\n'
            field_index = 0
            for field_key, field in msg.fields.items():
                yield TestGen._generate_field_init(d, field, "msg", field_index)
                field_index += 1
            for oneof_name, oneof in getattr(msg, 'oneofs', {}).items():
                if oneof.auto_discriminator and oneof.variant_info:
                    yield f'    msg.{to_camel_case(oneof_name)}Discriminator = {oneof.variant_info[0][0]};\n'
            yield '    return msg;\n'
            yield '}\n' + d('', d.export_name(func_name) + '\n') + '\n'

        if d.ts:
            yield 'interface TestResult { passed: boolean; name: string; error: string; }\n\n'

        yield d('function verifyRoundtrip(msg: any, MsgCls: any, config: any, getInfoFn: any): [boolean, string] {\n',
                'function verifyRoundtrip(msg, MsgCls, config, getInfoFn) {\n')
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
        yield f'    }} catch (e{d(": any")}) {{\n'
        yield '        return [false, `exception: ${e && e.message ? e.message : e}`];\n'
        yield '    }\n'
        yield '}\n\n'

        yield d('function isCompatible(MsgCls: any, hasPkgId: boolean, maxPayload: number | null, getInfoFn: any): string | null {\n',
                'function isCompatible(MsgCls, hasPkgId, maxPayload, getInfoFn) {\n')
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

        # Per-message test wrappers.
        for key, msg in testable_messages:
            struct_name = msg.name
            create_func = f'createTest{struct_name}'
            test_func = f'test{struct_name}'
            yield f'function {test_func}(config{d(": any")}, getInfoFn{d(": any")}){d(": TestResult")} {{\n'
            yield f'    const msg = {create_func}();\n'
            yield f'    const [passed, reason] = verifyRoundtrip(msg, Pkg.{struct_name}, config, getInfoFn);\n'
            yield f'    return {{ passed, name: "{struct_name}", error: passed ? "" : reason }};\n'
            yield '}\n\n'

        yield d(f'export const TEST_MESSAGE_COUNT = {len(testable_messages)};\n\n',
                f'const TEST_MESSAGE_COUNT = {len(testable_messages)};\n{d.export_name("TEST_MESSAGE_COUNT")}\n\n')

        # Driver that runs all messages for one profile.
        yield '// Runs all message tests for one profile. Skipped (profile-incompatible)\n'
        yield '// messages are tracked separately from passes (NOT counted as passes);\n'
        yield '// tested[i] is set true when message i round-trips under this profile.\n'
        yield '// Returns [passed, skipped].\n'
        yield d('function runAllTests(config: any, getInfoFn: any, hasPkgId: boolean, maxPayload: number | null, tested: boolean[], verbose: boolean): [number, number] {\n',
                'function runAllTests(config, getInfoFn, hasPkgId, maxPayload, tested, verbose) {\n')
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

        yield f'{d("export ")}function runRoundtripAllProfiles(verbose{d(": boolean")} = false){d(": boolean")} {{\n'
        yield '    let allOk = true;\n'
        yield f'    const tested{d(": boolean[]")} = new Array(TEST_MESSAGE_COUNT).fill(false);\n'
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
        yield f'    const neverTested{d(": number[]")} = [];\n'
        yield '    for (let i = 0; i < TEST_MESSAGE_COUNT; i++) { if (!tested[i]) neverTested.push(i); }\n'
        yield '    if (neverTested.length > 0) {\n'
        yield '        console.log(`[WARN] ${neverTested.length} message(s) skipped under every profile, not exercised by this suite (indices ${JSON.stringify(neverTested)})`);\n'
        yield '    }\n'
        yield '    return allOk;\n'
        yield '}\n' + d('', d.export_name('runRoundtripAllProfiles') + '\n') + '\n'

        # Module-as-script entrypoint.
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



