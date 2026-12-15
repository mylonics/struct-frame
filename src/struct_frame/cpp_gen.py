#!/usr/bin/env python3
# kate: replace-tabs on; indent-width 4;
"""
C++ code generator for struct-frame.

This module generates C++ code for struct serialization with template-based
Pack/Unpack methods and optional namespace support.
"""

from struct_frame import version, NamingStyleCpp, camel_to_snake_case, pascal_case, build_enum_leading_comments, build_enum_values
from struct_frame.base import (c_copy_test_text, format_file_docs, length_clamp_needed,
                               message_type_dependencies, type_header_include)
from struct_frame import literals as _lit

_style_cpp = NamingStyleCpp()


def _c_byte_array_literal(data):
    """Render `data` as a C/C++ brace-initializer list body, e.g. "0x01, 0x02"."""
    return ', '.join('0x%02x' % b for b in data)

cpp_types = {"uint8": "uint8_t",
             "int8": "int8_t",
             "uint16": "uint16_t",
             "int16": "int16_t",
             "uint32": "uint32_t",
             "int32": "int32_t",
             "bool": "bool",
             "float": "float",
             "double": "double",
             "uint64": 'uint64_t',
             "int64":  'int64_t',
             "string": "char",
             "bytes": "char",   # bytes treated identically to string (same wire format)
             }


class EnumCppGen():
    @staticmethod
    def generate(field, use_namespace=False):
        result = build_enum_leading_comments(field.comments)

        # When using namespaces, don't prefix with package name
        if use_namespace:
            enum_name = field.name
        else:
            enum_name = '%s%s' % (pascal_case(field.package), field.name)
        # Use enum class for C++
        result += 'enum class %s : uint8_t {\n' % (enum_name)

        enum_values = build_enum_values(
            field, _style_cpp,
            value_format='{indent}{name} = {value}{comma}',
            skip_trailing_comma=True
        )

        result += '\n'.join(enum_values)
        result += '\n};\n'

        # Add enum-to-string helper function
        result += f'\n/* Convert {enum_name} to string */\n'
        result += f'inline const char* {enum_name}_to_string({enum_name} value) {{\n'
        result += '    switch (value) {\n'
        for d in field.data:
            result += f'        case {enum_name}::{_style_cpp.enum_entry(d)}: return "{d}";\n'
        result += '        default: return "UNKNOWN";\n'
        result += '    }\n'
        result += '}\n'

        return result

    @staticmethod
    def generate_nested(field):
        """Generate an enum class nested inside a struct body (indented, no package prefix, no to_string helper)."""
        result = ''
        if field.comments:
            for c in field.comments:
                result += f'    {c}\n'
        enum_name = field.name
        result += f'    enum class {enum_name} : uint8_t {{\n'

        enum_values = build_enum_values(
            field, _style_cpp,
            value_format='{indent}{name} = {value}{comma}',
            skip_trailing_comma=True
        )
        # Re-indent the values to be inside the struct
        for line in enum_values:
            result += f'    {line}\n'
        result += '    };\n'
        return result


def _cpp_field_base_type(field, use_namespace=False):
    """Resolve the C++ type name FieldCppGen.generate() would declare for
    `field` (before array/string wrapping). Also used to build qualified
    enum-member references for [default = ...] initializers.
    """
    type_name = field.field_type
    if type_name in cpp_types:
        return cpp_types[type_name]
    if use_namespace:
        # When using namespaces, use namespace-qualified name for cross-package types
        type_pkg = field.type_package if field.type_package else field.package
        if type_pkg != field.package:
            return '%s::%s' % (camel_to_snake_case(type_pkg), type_name)
        return type_name
    elif getattr(field, 'type_message', None):
        # Nested enum: use OwnerMessage::EnumName (valid even inside the same struct)
        return '%s::%s' % (field.type_message, type_name)
    else:
        # Flat namespace mode: prefix with the type's defining package name
        pkg_prefix = field.type_package if field.type_package else field.package
        return '%s%s' % (pascal_case(pkg_prefix), type_name)


def _message_has_member_initializers(msg, _seen=None):
    """True when the generated C++ struct for *msg* has non-trivial default construction.

    That is the case when a field carries a ``[default = ...]`` (emitted as a default member
    initializer) or when a nested message-typed field or oneof variant does, transitively.
    Such a type cannot be a member of an unnamed union (its default constructor would be
    implicitly deleted), so a oneof holding one gets a named union with a constructor.
    """
    _seen = _seen if _seen is not None else set()
    if id(msg) in _seen:
        return False
    _seen.add(id(msg))
    members = list(msg.fields.values())
    for oneof in getattr(msg, 'oneofs', {}).values():
        members.extend(oneof.fields.values())
    for f in members:
        if f.default is not None:
            return True
        ref = getattr(f, 'type_ref', None)
        if (not f.is_default_type and not f.is_enum and ref is not None
                and hasattr(ref, 'fields') and _message_has_member_initializers(ref, _seen)):
            return True
    return False


def _cpp_char_list(data):
    """Brace-list body of char literals; char literals (not integers) avoid narrowing
    errors for bytes above 0x7F."""
    return ', '.join("'\\x%02x'" % b for b in data)


def _cpp_bytes_of(value):
    return value if isinstance(value, (bytes, bytearray)) else value.encode('utf-8')


def _cpp_is_struct_field(field):
    return not field.is_default_type and not field.is_enum and field.type_ref is not None


def _cpp_struct_type(field, use_namespace):
    return _cpp_field_base_type(field, use_namespace)


def _cpp_enum_expr(field, member, use_namespace):
    return f'{_cpp_field_base_type(field, use_namespace)}::{_style_cpp.enum_entry(member)}'


def _cpp_element_expr(field, value, use_namespace):
    """Initializer expression for one element of *field* holding canonical *value*."""
    if field.is_enum:
        return _cpp_enum_expr(field, value, use_namespace)
    if field.field_type in ("string", "bytes"):
        data = _cpp_bytes_of(value)
        if field.is_array or field.size_option is not None:
            return '{' + _cpp_char_list(data) + '}'
        return '{' + f'{len(data)}, {{{_cpp_char_list(data)}}}' + '}'
    if field.is_default_type:
        return _lit.c_scalar(field.field_type, value, cpp=True)
    # A struct value: start from the struct's own defaults, then set the listed fields.
    struct_type = _cpp_struct_type(field, use_namespace)
    stmts = []
    for name, sub_value in value.items():
        stmts.extend(_cpp_value_stmts(field.type_ref.fields[name], sub_value, f'v.{name}', use_namespace))
    return f'[] {{ {struct_type} v{{}}; {" ".join(stmts)} return v; }}()'


def _cpp_value_stmts(field, value, lhs, use_namespace):
    """Statements that set the (already default-initialized) lvalue *lhs* to *value*."""
    if not field.is_array:
        if field.field_type in ("string", "bytes"):
            data = _cpp_bytes_of(value)
            stmts = [f'std::memset(&{lhs}, 0, sizeof({lhs}));']
            if field.size_option is not None:
                target = lhs
            else:
                target = f'{lhs}.data'
                if data:
                    stmts.append(f'{lhs}.length = {len(data)};')
            if data:
                stmts.append(f'std::memcpy({target}, "{"".join(chr(92) + "x%02x" % b for b in data)}", {len(data)});')
            return stmts
        if _cpp_is_struct_field(field):
            stmts = []
            for name, sub_value in value.items():
                stmts.extend(_cpp_value_stmts(field.type_ref.fields[name], sub_value, f'{lhs}.{name}',
                                              use_namespace))
            return stmts
        return [f'{lhs} = {_cpp_element_expr(field, value, use_namespace)};']
    # Arrays: reset every slot to the element default, then set the listed elements.
    bounded = field.size_option is None
    data = f'{lhs}.data' if bounded else lhs
    if _cpp_is_struct_field(field):
        stmts = [f'for (auto& e_ : {data}) e_ = {_cpp_struct_type(field, use_namespace)}{{}};']
    else:
        stmts = [f'std::memset(&{data}, 0, sizeof({data}));']
    if bounded:
        stmts.append(f'{lhs}.count = {len(value)};')
    for index, item in enumerate(value):
        target = f'{data}[{index}]'
        if field.field_type in ("string", "bytes"):
            payload = _cpp_bytes_of(item)
            if payload:
                stmts.append(f'std::memcpy({target}, "{"".join(chr(92) + "x%02x" % b for b in payload)}", {len(payload)});')
        else:
            stmts.append(f'{target} = {_cpp_element_expr(field, item, use_namespace)};')
    return stmts


def _cpp_array_initializer(field, use_namespace):
    """`` = {...}`` default member initializer of an array field with a default."""
    elems = ', '.join(_cpp_element_expr(field, v, use_namespace) for v in field.default)
    if field.size_option is not None:
        return f' = {{{elems}}}'
    return f' = {{{len(field.default)}, {{{elems}}}}}'


def _cpp_scalar_default_literal(field, use_namespace=False):
    """Render field.default as a C++ literal for a default member initializer."""
    if field.is_enum:
        base_type = _cpp_field_base_type(field, use_namespace)
        return f'{base_type}::{_style_cpp.enum_entry(field.default)}'
    return _lit.c_scalar(field.field_type, field.default, cpp=True)


class FieldCppGen():
    @staticmethod
    def generate(field, use_namespace=False):
        result = ''
        var_name = field.name
        base_type = _cpp_field_base_type(field, use_namespace)

        # Handle arrays
        if field.is_array:
            array_init = _cpp_array_initializer(field, use_namespace) if field.default else ""
            if field.field_type in ("string", "bytes"):
                # String arrays need both array size and individual string size
                if field.size_option is not None:
                    # Fixed string array: size_option strings, each element_size chars
                    declaration = f"char {var_name}[{field.size_option}][{field.element_size}];"
                    comment = f"  // Fixed string array: {field.size_option} strings, each max {field.element_size} chars"
                elif field.max_size is not None:
                    # Variable string array: count (uint8_t or uint16_t) + max_size strings of element_size chars each
                    count_type = "uint16_t" if field.max_size > 255 else "uint8_t"
                    declaration = f"struct {{ {count_type} count; char data[{field.max_size}][{field.element_size}]; }} {var_name};"
                    comment = f"  // Variable string array: up to {field.max_size} strings, each max {field.element_size} chars"
                else:
                    declaration = f"char {var_name}[1][1];"  # Fallback
                    comment = "  // String array (error in size specification)"
            else:
                # Non-string arrays
                if field.size_option is not None:
                    # Fixed array: always exact size
                    declaration = f"{base_type} {var_name}[{field.size_option}];"
                    comment = f"  // Fixed array: always {field.size_option} elements"
                elif field.max_size is not None:
                    # Variable array: count (uint8_t or uint16_t) + max elements
                    count_type = "uint16_t" if field.max_size > 255 else "uint8_t"
                    declaration = f"struct {{ {count_type} count; {base_type} data[{field.max_size}]; }} {var_name};"
                    comment = f"  // Variable array: up to {field.max_size} elements"
                else:
                    declaration = f"{base_type} {var_name}[1];"  # Fallback
                    comment = "  // Array (error in size specification)"

            if array_init:
                declaration = declaration[:-1] + array_init + ";"
            result += f"    {declaration}{comment}"

        # Handle regular strings
        elif field.field_type in ("string", "bytes"):
            default_text = _cpp_bytes_of(field.default) if field.default is not None else b""
            if field.size_option is not None:
                # Fixed string: exactly size_option characters
                init = f" = {{{_cpp_char_list(default_text)}}}" if default_text else ""
                declaration = f"char {var_name}[{field.size_option}]{init};"
                comment = f"  // Fixed string: exactly {field.size_option} chars"
            elif field.max_size is not None:
                # Variable string: length (uint8_t or uint16_t) + max characters
                length_type = "uint16_t" if field.max_size > 255 else "uint8_t"
                length_init = f" = {len(default_text)}" if default_text else ""
                data_init = f" = {{{_cpp_char_list(default_text)}}}" if default_text else ""
                declaration = (f"struct {{ {length_type} length{length_init}; "
                                f"char data[{field.max_size}]{data_init}; }} {var_name};")
                comment = f"  // Variable string: up to {field.max_size} chars"
            else:
                declaration = f"char {var_name}[1];"  # Fallback
                comment = "  // String (error in size specification)"

            result += f"    {declaration}{comment}"

        # Handle regular fields
        else:
            if field.default is None:
                init = ""
            elif _cpp_is_struct_field(field):
                init = f" = {_cpp_element_expr(field, field.default, use_namespace)}"
            else:
                init = f" = {_cpp_scalar_default_literal(field, use_namespace)}"
            result += f"    {base_type} {var_name}{init};"

        # Add leading comments
        leading_comment = field.comments
        if leading_comment:
            result = "".join(c + "\n" for c in leading_comment) + result

        return result



_VARIABLE_ELEMENT_SIZES = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4,
                           "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}


def _prefix_bytes(field):
    """Width of a variable field's count/length prefix on the wire: 2 bytes when max_size is
    above 255, else 1. The same in every runtime, and the width of the struct member."""
    return 2 if field.max_size > 255 else 1


def _variable_element_size(field):
    """Bytes per element of a variable (bounded) array."""
    if field.field_type in ("string", "bytes"):
        return field.element_size if field.element_size else 1
    return _VARIABLE_ELEMENT_SIZES.get(field.field_type,
                                       (field.size - _prefix_bytes(field)) // field.max_size)


def _clamped(var_name, member, field):
    """`var.count` (or `.length`) as size_t, capped at max_size as the C and Python encoders
    do: .data holds max_size elements, so a larger count must not be copied."""
    ref = f'{var_name}.{member}'
    if length_clamp_needed(field.max_size):
        return f'static_cast<size_t>({ref} > {field.max_size} ? {field.max_size} : {ref})'
    return f'static_cast<size_t>({ref})'


def _times(n, element_size):
    return n if element_size == 1 else f'{n} * {element_size}'


def _serialize_prefixed(var_name, member, field, element_size):
    """serialize() lines for a variable array or string: the count/length prefix (1 or 2
    bytes, little-endian) and then the elements in use."""
    nbytes = _times('_n', element_size)
    out = f'        {{  // {var_name}\n'
    out += f'            const size_t _n = {_clamped(var_name, member, field)};\n'
    if _prefix_bytes(field) == 2:
        out += '            const uint16_t _n16 = static_cast<uint16_t>(_n);\n'
        out += '            std::memcpy(buffer + offset, &_n16, 2);\n'
        out += '            offset += 2;\n'
    else:
        out += '            buffer[offset++] = static_cast<uint8_t>(_n);\n'
    out += f'            std::memcpy(buffer + offset, {var_name}.data, {nbytes});\n'
    out += f'            offset += {nbytes};\n'
    out += '        }\n'
    return out


def _deserialize_prefixed(var_name, member, field, element_size):
    """_deserialize_variable() lines for a variable array or string (see _serialize_prefixed).
    A count above max_size (from a sender whose schema allows more) keeps the first max_size
    elements and skips the rest, so the fields after it still line up; only a buffer too
    short for the count is an error."""
    ref = f'{var_name}.{member}'
    if _prefix_bytes(field) == 2:
        lines = ['if (offset + 2 > buffer_size) return 0;',
                 f'std::memcpy(&{ref}, buffer + offset, 2);',
                 'offset += 2;']
    else:
        lines = ['if (offset >= buffer_size) return 0;',
                 f'{ref} = buffer[offset++];']
    lines += ['{',
              f'    const size_t _wire = {_times(f"static_cast<size_t>({ref})", element_size)};  // bytes on the wire',
              '    if (offset + _wire > buffer_size) return 0;']
    if length_clamp_needed(field.max_size):
        lines.append(f'    if ({ref} > {field.max_size}) {ref} = {field.max_size};  // keep max_size, skip the rest')
    lines += [f'    std::memcpy({var_name}.data, buffer + offset, {_times(f"static_cast<size_t>({ref})", element_size)});',
              '    offset += _wire;',
              '}']
    return lines


def _cap_counts(msg, indent):
    """After a raw copy of the struct: cap each count/length at its max_size, as the
    variable decoder does, so no count points past .data."""
    out = ''
    for field in msg.fields.values():
        if field.max_size is None or not length_clamp_needed(field.max_size):
            continue
        if field.is_array:
            member = 'count'
        elif field.field_type in ("string", "bytes"):
            member = 'length'
        else:
            continue
        ref = f'{field.name}.{member}'
        out += f'{indent}if ({ref} > {field.max_size}) {ref} = {field.max_size};\n'
    return out


class OneOfCppGen():
    @staticmethod
    def generate_discriminator_enum(oneof, use_namespace=False):
        """Generate a nested discriminator enum for field_order oneofs (indented for struct body)."""
        if not oneof.auto_discriminator or oneof.discriminator_type != "field_order":
            return ''
        
        result = ''
        enum_name = OneOfCppGen.get_discriminator_enum_name(oneof)
        
        result += f'    /* Discriminator enum for {oneof.name} oneof */\n'
        result += f'    enum class {enum_name} : uint8_t {{\n'
        result += f'        NONE = 0,\n'
        
        for idx, (field_name, field) in enumerate(oneof.fields.items()):
            field_order = idx + 1
            # Use SCREAMING_SNAKE_CASE for enum values
            enum_value = camel_to_snake_case(field_name).upper()
            result += f'        {enum_value} = {field_order},\n'
        
        result += f'    }};\n'
        return result
    
    @staticmethod
    def get_discriminator_enum_name(oneof, msg_name=None):
        """Get the enum type name for a field_order discriminator (scoped inside the struct)."""
        return f'{pascal_case(oneof.name)}Field'
    
    @staticmethod
    def generate(oneof, use_namespace=False, package=None, msg_name=None):
        """Generate C++ union for a oneof construct."""
        result = ''
        
        # Add comments
        if oneof.comments:
            for c in oneof.comments:
                result += '%s\n' % c
        
        # If discriminator is enabled, add discriminator field first
        if oneof.auto_discriminator:
            if oneof.discriminator_type == "msgid":
                # Use uint16_t since message IDs can be up to 65535
                result += f'    uint16_t {oneof.name}_discriminator;  // Auto-generated message ID discriminator\n'
            else:  # field_order
                # Use the generated enum type for better type safety
                enum_name = OneOfCppGen.get_discriminator_enum_name(oneof)
                result += f'    {enum_name} {oneof.name}_discriminator;  // Auto-generated field order discriminator\n'
        
        # Generate the union
        # A variant whose message type declares schema defaults has non-trivial
        # default member initializers, which would implicitly delete the
        # default constructor of an unnamed union. Give such unions a named
        # type with a constructor that initializes the first variant, so the
        # enclosing message stays default-constructible.
        _first_variant = next(iter(oneof.fields.keys()), None)
        # A message-typed variant that (transitively) carries default member
        # initializers, including [default = 0], needs the named union. Plain
        # variants keep the unnamed union so the message stays an aggregate. The
        # constructor also zeroes the bytes past the first variant so whole-union
        # memcmp/equality stays well defined.
        _defaulted = any(
            not f.is_default_type and not f.is_enum
            and getattr(f, 'type_ref', None) is not None
            and hasattr(f.type_ref, 'fields')
            and _message_has_member_initializers(f.type_ref)
            for f in oneof.fields.values())
        if _defaulted and _first_variant is not None:
            result += f'    union {oneof.name}_union_t {{\n'
            result += f'        {oneof.name}_union_t() : {_first_variant}() {{\n'
            result += f'            if (sizeof(*this) > sizeof({_first_variant}))\n'
            result += f'                std::memset(reinterpret_cast<unsigned char*>(this) + sizeof({_first_variant}), 0, sizeof(*this) - sizeof({_first_variant}));\n'
            result += f'        }}\n'
        else:
            result += f'    union {{\n'
        
        # Generate each field in the union
        for key, field in oneof.fields.items():
            field_code = FieldCppGen.generate(field, use_namespace)
            # Indent the field code properly (remove leading spaces and add union indent)
            field_code = field_code.strip()
            result += f'        {field_code}\n'
        
        # Pad union to oneof.size if min_size_override or max_size_override inflated it
        # beyond the largest variant. This keeps sizeof(union) == oneof.size so the
        # struct memory layout matches the wire layout (needed for the fast memcpy path).
        _max_variant = max((fs for _, _, fs in oneof.variant_info), default=0)
        if oneof.size > _max_variant:
            result += f'        uint8_t _padding[{oneof.size}];  // pad union to oneof.size\n'
        
        result += f'    }} {oneof.name};'
        
        return result


class MessageCppGen():
    @staticmethod
    def _mem_compare_expr(var_name):
        """Generate memcmp comparison for fixed-size arrays and structs."""
        return f'(std::memcmp({var_name}, other.{var_name}, sizeof({var_name})) == 0)'
    
    @staticmethod
    def _variable_array_compare_expr(var_name):
        """Generate comparison for variable-length arrays with count field.
        
        Compares count first, then compares the full data buffer. Using sizeof(data)
        compares the entire allocated buffer which is safe for equality checking.
        """
        return f'({var_name}.count == other.{var_name}.count && std::memcmp({var_name}.data, other.{var_name}.data, sizeof({var_name}.data)) == 0)'
    
    @staticmethod
    def _generate_field_comparison(field, use_namespace=False):
        """Generate comparison code for a single field."""
        var_name = field.name
        type_name = field.field_type
        has_fixed_size = field.size_option is not None
        has_max_size = field.max_size is not None
        
        # Arrays use memcmp-based comparison
        if field.is_array:
            if has_max_size:
                return MessageCppGen._variable_array_compare_expr(var_name)
            return MessageCppGen._mem_compare_expr(var_name)
        
        # String fields need special handling
        if field.field_type in ("string", "bytes"):
            if has_fixed_size:
                return f'(std::strncmp({var_name}, other.{var_name}, {field.size_option}) == 0)'
            if has_max_size:
                return f'({var_name}.length == other.{var_name}.length && std::strncmp({var_name}.data, other.{var_name}.data, {field.max_size}) == 0)'
            return f'(std::strcmp({var_name}, other.{var_name}) == 0)'
        
        # Enums and primitives use direct equality
        if field.is_enum or type_name in cpp_types:
            return f'({var_name} == other.{var_name})'
        
        # Nested structs use memcmp
        return f'(std::memcmp(&{var_name}, &other.{var_name}, sizeof({var_name})) == 0)'
    
    @staticmethod
    def _generate_oneof_comparison(oneof):
        """Generate comparison code for a oneof (union)."""
        comparisons = []
        
        # If auto-discriminator is enabled, compare discriminator first
        if oneof.auto_discriminator:
            comparisons.append(f'({oneof.name}_discriminator == other.{oneof.name}_discriminator)')
        
        # Compare the union as raw bytes (since we don't know which variant is active)
        comparisons.append(f'(std::memcmp(&{oneof.name}, &other.{oneof.name}, sizeof({oneof.name})) == 0)')
        
        return ' && '.join(comparisons)
    
    @staticmethod
    def generate(msg, use_namespace=False, package=None, equality=False, packed_structs=True):
        leading_comment = msg.comments

        result = ''
        if leading_comment:
            for c in msg.comments:
                result += '%s\n' % c

        # When using namespaces, don't prefix struct name
        if use_namespace:
            structName = msg.name
        else:
            structName = '%s%s' % (pascal_case(msg.package), msg.name)

        size = 1
        if not msg.fields and not msg.oneofs:
            # Empty structs are allowed in C++ but we add a dummy field
            # for consistency with the C implementation
            size = 1
        else:
            size = msg.size

        # Determine if this message has an ID (for MessageBase inheritance)
        has_msg_id = msg.id is not None
        
        # Compute the message ID value
        msg_id_value = None
        if has_msg_id:
            if package and package.package_id is not None:
                msg_id_value = (package.package_id << 8) | msg.id
            else:
                msg_id_value = msg.id

        # Get magic bytes (default to 0 if not present)
        magic1 = msg.magic_bytes[0] if msg.magic_bytes else 0
        magic2 = msg.magic_bytes[1] if msg.magic_bytes else 0

        # Generate struct with optional MessageBase inheritance
        if has_msg_id:
            result += 'struct %s : structframe::MessageBase<%s, %d, %d, %d, %d, %d> {\n' % (
                structName, structName, msg_id_value, size, magic1, magic2, msg.base_size)
        else:
            result += 'struct %s {' % structName

        result += '\n'

        # Generate nested enum classes at top of struct body
        for enum_name, enum in msg.enums.items():
            result += EnumCppGen.generate_nested(enum)
            result += '\n'

        # Generate nested discriminator enums at top of struct body
        for oneof_name, oneof in msg.oneofs.items():
            enum_code = OneOfCppGen.generate_discriminator_enum(oneof, use_namespace)
            if enum_code:
                result += enum_code
                result += '\n'

        if not msg.fields and not msg.oneofs:
            result += '    char dummy_field;\n'

        # Generate regular fields
        result += '\n'.join([FieldCppGen.generate(f, use_namespace)
                            for key, f in msg.fields.items()])
        
        # Generate oneofs
        if msg.oneofs:
            if msg.fields:
                result += '\n'
            result += '\n'.join([OneOfCppGen.generate(o, use_namespace, package, structName)
                                for key, o in msg.oneofs.items()])
        
        # Ensure newline after fields/oneofs
        if msg.fields or msg.oneofs:
            result += '\n'
        
        # Generate equality operator if requested
        if equality:
            result += '\n'
            result += f'    bool operator==(const {structName}& other) const {{\n'
            
            comparisons = []
            
            # Handle empty structs
            if not msg.fields and not msg.oneofs:
                comparisons.append('(dummy_field == other.dummy_field)')
            else:
                # Generate field comparisons
                for key, field in msg.fields.items():
                    comparisons.append(MessageCppGen._generate_field_comparison(field, use_namespace))
                
                # Generate oneof comparisons
                for key, oneof in msg.oneofs.items():
                    comparisons.append(MessageCppGen._generate_oneof_comparison(oneof))
            
            if comparisons:
                result += '        return ' + ' &&\n               '.join(comparisons) + ';\n'
            else:
                result += '        return true;\n'
            
            result += '    }\n'
            result += f'    bool operator!=(const {structName}& other) const {{ return !(*this == other); }}\n'
        
        # Add variable message constants and methods
        if msg.variable:
            result += MessageCppGen._generate_variable_methods(msg, structName, packed_structs)
        
        # Add unified unpack() method only for messages with MSG_ID (have MessageBase)
        if has_msg_id:
            result += MessageCppGen._generate_unified_unpack(msg, structName)
            result += MessageCppGen._generate_default_helpers(msg, structName)
        
        # Add envelope methods if this is an envelope message
        if msg.is_envelope:
            result += MessageCppGen._generate_envelope_methods(msg, structName, use_namespace, package)
        
        result += '};\n'

        return result + '\n'
    
    @staticmethod
    def _generate_variable_methods(msg, structName, packed_structs=True):
        """Generate variable-length encoding methods for C++ structs."""
        result = ''
        
        # Add MIN_SIZE and IS_VARIABLE constants
        result += f'\n    // Variable-length message constants\n'
        result += f'    static constexpr size_t MIN_SIZE = {msg.min_size};\n'
        result += f'    static constexpr bool IS_VARIABLE = true;\n'
        
        # Generate serialized_size method
        result += f'\n    /**\n'
        result += f'     * Calculate the serialized size using variable-length encoding.\n'
        result += f'     * @return The size in bytes when serialized (between MIN_SIZE and MAX_SIZE)\n'
        result += f'     */\n'
        result += f'    size_t serialized_size() const {{\n'
        result += f'        size_t size = 0;\n'
        
        for key, field in msg.fields.items():
            var_name = field.name
            if field.is_array and field.max_size is not None:
                # Variable array: count prefix (1 or 2 bytes) + the elements in use
                prefix = _prefix_bytes(field)
                element_size = _variable_element_size(field)
                result += (f'        size += {prefix} + {_times(_clamped(var_name, "count", field), element_size)};'
                           f'  // {var_name}\n')
            elif field.field_type in ("string", "bytes") and field.max_size is not None:
                # Variable string: length prefix (1 or 2 bytes) + the bytes in use
                prefix = _prefix_bytes(field)
                result += f'        size += {prefix} + {_clamped(var_name, "length", field)};  // {var_name}\n'
            else:
                result += f'        size += {field.size};  // {var_name}\n'
        
        # Oneofs: discriminator + union payload (or length-prefix + variant size for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                result += f'        size += {disc_bytes};  // {oneof_name} discriminator\n'
            if oneof.variable:
                result += f'        size += 2;  // {oneof_name} variable-length prefix\n'
                result += f'        {{\n'
                result += f'            uint16_t _{oneof_name}_vlen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'            if (static_cast<int>({oneof_name}_discriminator) == {disc_val}) _{oneof_name}_vlen = {field_size};  // {field_name}\n'
                if oneof.min_size_override:
                    result += f'            if (_{oneof_name}_vlen < {oneof.min_size_override}) _{oneof_name}_vlen = {oneof.min_size_override};\n'
                result += f'            size += _{oneof_name}_vlen;\n'
                result += f'        }}\n'
            elif oneof.discriminator_type is not None:
                result += f'        {{\n'
                result += f'            uint16_t _{oneof_name}_tlen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'            if (static_cast<int>({oneof_name}_discriminator) == {disc_val}) _{oneof_name}_tlen = {field_size};  // {field_name}\n'
                if oneof.min_size_override:
                    result += f'            if (_{oneof_name}_tlen < {oneof.min_size_override}) _{oneof_name}_tlen = {oneof.min_size_override};\n'
                result += f'            size += _{oneof_name}_tlen;  // {oneof_name} trimmed union payload\n'
                result += f'        }}\n'
            else:
                result += f'        size += {oneof.size};  // {oneof_name} union payload\n'
        
        result += f'        return size;\n'
        result += f'    }}\n'
        
        # Generate serialize method (was pack_variable)
        result += f'\n    /**\n'
        result += f'     * Serialize message using variable-length encoding.\n'
        result += f'     * @param buffer Output buffer (must be at least serialized_size() bytes)\n'
        result += f'     * @return Number of bytes written\n'
        result += f'     */\n'
        result += f'    size_t serialize(uint8_t* buffer) const {{\n'
        result += f'        size_t offset = 0;\n'

        # Coalesce runs of fixed-size fields only when struct packing is enabled.
        # Without packing, padding can appear between fields and run memcpy would
        # no longer match wire layout.
        _run_start = [None]
        _run_size = [0]

        def _flush_fixed_run():
            if _run_start[0] is None:
                return
            nonlocal result
            result += f'        std::memcpy(buffer + offset, &{_run_start[0]}, {_run_size[0]}); offset += {_run_size[0]};  // fixed run\n'
            _run_start[0] = None
            _run_size[0] = 0

        for key, field in msg.fields.items():
            var_name = field.name
            if field.is_array and field.max_size is not None:
                if packed_structs:
                    _flush_fixed_run()
                result += _serialize_prefixed(var_name, 'count', field, _variable_element_size(field))
            elif field.field_type in ("string", "bytes") and field.max_size is not None:
                if packed_structs:
                    _flush_fixed_run()
                result += _serialize_prefixed(var_name, 'length', field, 1)
            else:
                if packed_structs:
                    # Fixed-size field - accumulate into the current contiguous run
                    if _run_start[0] is None:
                        _run_start[0] = var_name
                    _run_size[0] += field.size
                else:
                    # Without packing, serialize each field independently to avoid padding bytes.
                    result += f'        std::memcpy(buffer + offset, &{var_name}, {field.size});\n'
                    result += f'        offset += {field.size};\n'

        # Flush any trailing fixed run before the oneofs
        if packed_structs:
            _flush_fixed_run()

        # Oneofs: write discriminator then union bytes (or length-prefix + variant bytes for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'        std::memcpy(buffer + offset, &{oneof_name}_discriminator, 2);\n'
                    result += f'        offset += 2;\n'
                else:  # field_order (uint8)
                    result += f'        buffer[offset++] = static_cast<uint8_t>({oneof_name}_discriminator);\n'
            if oneof.variable:
                result += f'        // {oneof_name} variable-length union: write uint16 length + variant bytes\n'
                result += f'        {{\n'
                result += f'            uint16_t _{oneof_name}_len = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'            if (static_cast<int>({oneof_name}_discriminator) == {disc_val}) _{oneof_name}_len = {field_size};\n'
                if oneof.min_size_override:
                    result += f'            if (_{oneof_name}_len < {oneof.min_size_override}) _{oneof_name}_len = {oneof.min_size_override};\n'
                result += f'            std::memcpy(buffer + offset, &_{oneof_name}_len, 2);\n'
                result += f'            offset += 2;\n'
                result += f'            if (_{oneof_name}_len > 0) {{\n'
                result += f'                std::memcpy(buffer + offset, &{oneof_name}, _{oneof_name}_len);\n'
                result += f'                offset += _{oneof_name}_len;\n'
                result += f'            }}\n'
                result += f'        }}\n'
            elif oneof.discriminator_type is not None:
                _trim_label = f'trimmed union (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union'
                result += f'        // {oneof_name}: {_trim_label}\n'
                result += f'        {{\n'
                result += f'            uint16_t _{oneof_name}_tlen = 0;\n'
                result += f'            uint16_t _{oneof_name}_vlen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'            if (static_cast<int>({oneof_name}_discriminator) == {disc_val}) {{ _{oneof_name}_tlen = {field_size}; _{oneof_name}_vlen = {field_size}; }}\n'
                if oneof.min_size_override:
                    result += f'            if (_{oneof_name}_tlen < {oneof.min_size_override}) _{oneof_name}_tlen = {oneof.min_size_override};\n'
                result += f'            if (_{oneof_name}_tlen > 0) {{\n'
                result += f'                std::memset(buffer + offset, 0, _{oneof_name}_tlen);\n'
                result += f'                if (_{oneof_name}_vlen > 0) std::memcpy(buffer + offset, &{oneof_name}, _{oneof_name}_vlen);\n'
                result += f'            }}\n'
                result += f'            offset += _{oneof_name}_tlen;\n'
                result += f'        }}\n'
            else:
                result += f'        std::memcpy(buffer + offset, &{oneof_name}, {oneof.size});\n'
                result += f'        offset += {oneof.size};\n'
        
        result += f'        return offset;\n'
        result += f'    }}\n'
        result += f'\n    template <typename Buffer>\n'
        result += f'    size_t serialize(Buffer& buffer) const {{\n'
        result += f'        return serialize(buffer.data());\n'
        result += f'    }}\n'
        
        # Generate _deserialize_variable method (was unpack_variable, now private)
        result += f'\n    /**\n'
        result += f'     * Deserialize message from variable-length encoding (internal method).\n'
        result += f'     * @param buffer Input buffer\n'
        result += f'     * @param buffer_size Size of input buffer\n'
        result += f'     * @return Number of bytes read, or 0 if buffer too small\n'
        result += f'     */\n'
        result += f'    size_t _deserialize_variable(const uint8_t* buffer, size_t buffer_size) {{\n'
        result += f'        size_t offset = 0;\n'
        # `T()` value-initializes: zero-fill the whole object, then apply default member
        # initializers. `T{}` is aggregate init, which only initializes a union's first
        # member, leaving the rest of a oneof's bytes indeterminate (clang does not zero them).
        result += f'        *this = {structName}();  // Reset to schema defaults (or zero) before reading\n'
        
        for key, field in msg.fields.items():
            var_name = field.name
            field_lines = []
            min_prefix = 0
            if field.is_array and field.max_size is not None:
                min_prefix = _prefix_bytes(field)
                field_lines += _deserialize_prefixed(var_name, 'count', field, _variable_element_size(field))
            elif field.field_type in ("string", "bytes") and field.max_size is not None:
                min_prefix = _prefix_bytes(field)
                field_lines += _deserialize_prefixed(var_name, 'length', field, 1)
            else:
                min_prefix = field.size
                field_lines.append(f'if (offset + {field.size} > buffer_size) return 0;')
                field_lines.append(f'std::memcpy(&{var_name}, buffer + offset, {field.size});')
                field_lines.append(f'offset += {field.size};')

            if getattr(field, 'is_extension', False):
                # Extension field: older senders may omit it entirely. Only attempt
                # the read if enough bytes remain; otherwise leave the field at its
                # zero-initialized default (wire evolution, no caller padding needed).
                result += f'        if (offset + {min_prefix} <= buffer_size) {{\n'
                for line in field_lines:
                    result += f'        {line}\n'
                result += f'        }}\n'
            else:
                for line in field_lines:
                    result += f'        {line}\n'
        
        # Oneofs: read discriminator then union bytes (or length-prefix + variant bytes for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'        if (offset + 2 > buffer_size) return 0;\n'
                    result += f'        std::memcpy(&{oneof_name}_discriminator, buffer + offset, 2);\n'
                    result += f'        offset += 2;\n'
                else:  # field_order (uint8)
                    result += f'        if (offset >= buffer_size) return 0;\n'
                    result += f'        {oneof_name}_discriminator = static_cast<decltype({oneof_name}_discriminator)>(buffer[offset++]);\n'
            if oneof.variable:
                result += f'        // {oneof_name} variable-length union: read uint16 length + variant bytes\n'
                result += f'        {{\n'
                result += f'            if (offset + 2 > buffer_size) return 0;\n'
                result += f'            uint16_t _{oneof_name}_len;\n'
                result += f'            std::memcpy(&_{oneof_name}_len, buffer + offset, 2);\n'
                result += f'            offset += 2;\n'
                result += f'            if (offset + _{oneof_name}_len > buffer_size) return 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'            if (static_cast<int>({oneof_name}_discriminator) == {disc_val}) {{\n'
                    result += f'                size_t _copy = _{oneof_name}_len < {field_size} ? _{oneof_name}_len : {field_size};\n'
                    result += f'                std::memcpy(static_cast<void*>(&{oneof_name}), buffer + offset, _copy);\n'
                    result += f'            }}\n'
                result += f'            offset += _{oneof_name}_len;  // Always skip full payload\n'
                result += f'        }}\n'
            elif oneof.discriminator_type is not None:
                _trim_label = f'trimmed union read (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union read'
                result += f'        // {oneof_name}: {_trim_label}\n'
                result += f'        {{\n'
                _trailing = oneof_name == list(msg.oneofs.keys())[-1]
                _unk_min = oneof.min_size_override or 0
                result += f'            size_t _{oneof_name}_avail = buffer_size - offset;\n'
                result += f'            size_t _{oneof_name}_adv = 0;\n'
                for _i, (disc_val, field_name, field_size) in enumerate(oneof.variant_info):
                    _min_w = oneof.variant_min_wire(_i)
                    _max_w = oneof.variant_max_wire(_i)
                    _kw = 'if' if _i == 0 else 'else if'
                    result += f'            {_kw} (static_cast<int>({oneof_name}_discriminator) == {disc_val}) {{\n'
                    if _min_w:
                        result += f'                if (_{oneof_name}_avail < {_min_w}) return 0;\n'
                    # Zero the whole union (never assign to array/class members),
                    # then lay down this variant's schema-default bytes, if any.
                    result += f'                std::memset(static_cast<void*>(&{oneof_name}), 0, sizeof({oneof_name}));\n'
                    _def = oneof.variant_extra[_i][1]
                    if _def:
                        _arr = ', '.join(f'0x{b:02x}' for b in _def)
                        result += f'                static const uint8_t _{oneof_name}_def[{len(_def)}] = {{{_arr}}};\n'
                        result += f'                std::memcpy(static_cast<void*>(&{oneof_name}), _{oneof_name}_def, {len(_def)});  // apply schema defaults\n'
                    result += f'                size_t _copy = _{oneof_name}_avail < {field_size} ? _{oneof_name}_avail : {field_size};\n'
                    result += f'                std::memcpy(static_cast<void*>(&{oneof_name}), buffer + offset, _copy);\n'
                    if _trailing:
                        result += f'                _{oneof_name}_adv = _{oneof_name}_avail;\n'
                    else:
                        result += f'                _{oneof_name}_adv = _{oneof_name}_avail < {_max_w} ? _{oneof_name}_avail : {_max_w};\n'
                    result += f'            }}\n'
                result += f'            {"else " if oneof.variant_info else ""}{{\n'
                if _unk_min:
                    result += f'                if (_{oneof_name}_avail < {_unk_min}) return 0;\n'
                result += f'                _{oneof_name}_adv = {"_" + oneof_name + "_avail" if _trailing else _unk_min};\n'
                result += f'            }}\n'
                result += f'            offset += _{oneof_name}_adv;\n'
                result += f'        }}\n'
            else:
                result += f'        if (offset + {oneof.size} > buffer_size) return 0;\n'
                result += f'        std::memcpy(&{oneof_name}, buffer + offset, {oneof.size});\n'
                result += f'        offset += {oneof.size};\n'
        
        result += f'        return offset;\n'
        result += f'    }}\n'
        
        return result

    @staticmethod
    def _generate_default_helpers(msg, structName):
        """reset() / is_default() / <field>_is_default() (compared by encoding)."""
        T = structName
        r = '\n    /** Reset every field to its schema default. */\n'
        r += f'    void reset() {{ *this = {T}{{}}; }}\n'
        r += '\n    /** True when this message encodes exactly like one at its schema defaults. */\n'
        r += f'    bool is_default() const {{ return same_encoding_(*this, {T}{{}}); }}\n'
        for name in msg.fields:
            r += f'\n    /** True when field {name} holds its schema default. */\n'
            r += f'    bool {name}_is_default() const {{\n'
            r += f'        {T} probe{{}};\n'
            r += f'        std::memcpy(static_cast<void*>(&probe.{name}), &{name}, sizeof(probe.{name}));\n'
            r += f'        return same_encoding_(probe, {T}{{}});\n'
            r += '    }\n'
        r += f'\n    static bool same_encoding_(const {T}& a, const {T}& b) {{\n'
        r += '        uint8_t x[MAX_SIZE + 1], y[MAX_SIZE + 1];\n'
        r += '        size_t nx = a.serialize(x), ny = b.serialize(y);\n'
        r += '        return nx == ny && std::memcmp(x, y, nx) == 0;\n'
        r += '    }\n'
        return r

    @staticmethod
    def _generate_unified_unpack(msg, structName):
        """Generate unified deserialize() method that works for both variable and non-variable messages."""
        result = ''
        
        result += f'\n    /**\n'
        result += f'     * Deserialize message from binary data.\n'
        result += f'     * Works for both variable and non-variable messages.\n'
        result += f'     * Uses compile-time dispatch for zero runtime overhead.\n'
        result += f'     * For variable messages with minimal profiles (buffer_size == MAX_SIZE),\n'
        result += f'     * uses direct copy instead of variable-length deserialization.\n'
        result += f'     * @param buffer Input buffer containing serialized message data\n'
        result += f'     * @param buffer_size Size of input buffer\n'
        result += f'     * @return Number of bytes read, or 0 if buffer too small\n'
        result += f'     */\n'
        result += f'    size_t deserialize(const uint8_t* buffer, size_t buffer_size) {{\n'
        
        if msg.variable:
            has_variable_oneof = any(o.variable for o in msg.oneofs.values())
            if has_variable_oneof:
                # Variable oneof messages: wire format differs from struct layout.
                # The length prefix in the wire format has no counterpart in the struct.
                # Always use variable deserialization to correctly parse the length prefix.
                result += f'        // Variable oneof message - always use variable-length deserialization\n'
                result += f'        return _deserialize_variable(buffer, buffer_size);\n'
            else:
                # Variable message: check if it's minimal profile (buffer_size == MAX_SIZE)
                # If so, use direct copy; otherwise use variable deserialization
                result += f'        // Variable message - check encoding format\n'
                result += f'        if (buffer_size == MAX_SIZE) {{\n'
                result += f'            // Minimal profile format (MAX_SIZE encoding)\n'
                result += f'            std::memcpy(this, buffer, MAX_SIZE);\n'
                result += _cap_counts(msg, '            ')
                result += f'            return MAX_SIZE;\n'
                result += f'        }} else {{\n'
                result += f'            // Variable-length format\n'
                result += f'            return _deserialize_variable(buffer, buffer_size);\n'
                result += f'        }}\n'
        else:
            # Non-variable message: fill any bytes the sender omitted with the
            # schema default (wire evolution). A buffer shorter than MAX_SIZE
            # (older sender, base fields only) leaves the missing extension
            # fields at their schema default (zero if none declared); a buffer
            # longer than MAX_SIZE (newer sender) has its trailing extension
            # bytes ignored. Callers never need to pad or truncate.
            #
            # `*this = T()` (not std::memset) so it respects each field's
            # default member initializer, correctly regardless of whether this
            # package's structs are #pragma pack(1)'d -- an all-variable
            # package skips packing (see `packed_structs` in FileCppGen), so a
            # raw byte-blob memcpy of the struct wouldn't be layout-safe there.
            # Value-init `T()`, not aggregate-init `T{}`: only the former zeroes
            # the bytes of a oneof union beyond its first member.
            result += f'        size_t copy_len = buffer_size < MAX_SIZE ? buffer_size : MAX_SIZE;\n'
            result += f'        *this = {structName}();\n'
            result += f'        if (copy_len > 0) std::memcpy(this, buffer, copy_len);\n'
            result += _cap_counts(msg, '        ')
            result += f'        return copy_len;\n'
        
        result += f'    }}\n'
        
        # Add FrameMsgInfo overload
        result += f'\n    /**\n'
        result += f'     * Deserialize message from FrameMsgInfo (convenience overload).\n'
        result += f'     * @param frame_info Frame information from frame parser\n'
        result += f'     * @return Number of bytes read, or 0 if buffer too small\n'
        result += f'     */\n'
        result += f'    size_t deserialize(const structframe::FrameMsgInfo& frame_info) {{\n'
        result += f'        return deserialize(frame_info.msg_data, frame_info.msg_len);\n'
        result += f'    }}\n'
        result += f'\n    template <typename Buffer>\n'
        result += f'    size_t deserialize(const Buffer& buffer) {{\n'
        result += f'        return deserialize(buffer.data(), buffer.size());\n'
        result += f'    }}\n'
        
        # Add serialize method for non-variable messages (simple case)
        if not msg.variable:
            result += f'\n    /**\n'
            result += f'     * Serialize message to binary data.\n'
            result += f'     * @param buffer Output buffer (must be at least MAX_SIZE bytes)\n'
            result += f'     * @return Number of bytes written\n'
            result += f'     */\n'
            result += f'    size_t serialize(uint8_t* buffer) const {{\n'
            result += f'        std::memcpy(buffer, this, MAX_SIZE);\n'
            result += f'        return MAX_SIZE;\n'
            result += f'    }}\n'
            result += f'\n    template <typename Buffer>\n'
            result += f'    size_t serialize(Buffer& buffer) const {{\n'
            result += f'        return serialize(buffer.data());\n'
            result += f'    }}\n'
        
        return result

    @staticmethod
    def _generate_envelope_methods(msg, structName, use_namespace, package):
        """Generate envelope-specific helper methods for wrapping inner messages."""
        result = ''
        
        # Get the single oneof (validation ensures exactly one exists)
        oneof_name = list(msg.oneofs.keys())[0]
        oneof = msg.oneofs[oneof_name]
        
        result += f'\n    // ========================================\n'
        result += f'    // Envelope message helper methods\n'
        result += f'    // ========================================\n'
        
        # Build list of valid payload types
        payload_types = []
        payload_msg_ids = []
        for field_name, field in oneof.fields.items():
            if use_namespace:
                payload_type = field.field_type
            else:
                type_pkg = field.type_package if field.type_package else field.package
                payload_type = '%s%s' % (pascal_case(type_pkg), field.field_type)
            payload_types.append((field_name, payload_type))
            if oneof.discriminator_type == "msgid":
                payload_msg_ids.append(f'{payload_type}::MSG_ID')
        
        # Generate parameter list for envelope fields (non-oneof fields)
        param_list = []
        init_list = []
        for f_name, f in msg.fields.items():
            if f.field_type in cpp_types:
                cpp_type = cpp_types[f.field_type]
            else:
                if use_namespace:
                    cpp_type = f.field_type
                else:
                    cpp_type = '%s%s' % (pascal_case(f.package), f.field_type)
            
            if f.is_array or f.field_type in ("string", "bytes"):
                pass  # Skip arrays/strings for simplicity
            else:
                param_list.append(f'{cpp_type} {f.name}')
                init_list.append(f'        envelope.{f.name} = {f.name};')
        
        if oneof.discriminator_type == "msgid":
            # Generate a single templated wrap method with compile-time constraint using MSG_ID
            result += f'\n    /**\n'
            result += f'     * Create a {structName} envelope wrapping a payload message.\n'
            result += f'     * Only accepts valid payload types: {", ".join([pt[1] for pt in payload_types])}\n'
            result += f'     * @tparam T The payload message type (must be one of the valid types)\n'
            result += f'     * @param payload The message to wrap\n'
            for f_name, f in msg.fields.items():
                if f.is_array or f.field_type in ("string", "bytes"):
                    continue
                result += f'     * @param {f.name} Envelope field value\n'
            result += f'     * @return A fully initialized {structName} envelope\n'
            result += f'     */\n'
            
            # Template constraint: T::MSG_ID must match one of the valid payload MSG_IDs
            valid_ids_check = ' || '.join([f'T::MSG_ID == {msg_id}' for msg_id in payload_msg_ids])
            all_template_params = param_list + ['const T& payload']
            
            result += f'    template<typename T, typename = std::enable_if_t<{valid_ids_check}>>\n'
            result += f'    static {structName} wrap({", ".join(all_template_params)}) {{\n'
            result += f'        {structName} envelope{{}};\n'
            
            # Initialize envelope fields
            for init_line in init_list:
                result += f'{init_line}\n'
            
            # Set the discriminator
            if oneof.auto_discriminator:
                result += f'        envelope.{oneof_name}_discriminator = T::MSG_ID;\n'
            
            # Copy payload based on which type it is
            result += f'        // Copy payload into the correct union field based on MSG_ID\n'
            for field_name, payload_type in payload_types:
                result += f'        if constexpr (T::MSG_ID == {payload_type}::MSG_ID) {{\n'
                result += f'            std::memcpy(&envelope.{oneof_name}.{field_name}, &payload, sizeof(T));\n'
                result += f'        }}\n'
            
            result += f'        return envelope;\n'
            result += f'    }}\n'
            
            # Generate a helper to get the active payload type
            if oneof.auto_discriminator:
                result += f'\n    /**\n'
                result += f'     * Get the message ID of the wrapped payload.\n'
                result += f'     * @return The message ID of the payload in the {oneof_name} union\n'
                result += f'     */\n'
                result += f'    uint16_t getPayloadMessageId() const {{\n'
                result += f'        return {oneof_name}_discriminator;\n'
                result += f'    }}\n'
        
        else:  # field_order discriminator
            # Get the enum type name
            enum_name = OneOfCppGen.get_discriminator_enum_name(oneof, structName)
            
            # Generate separate wrap methods for each payload type
            for idx, (field_name, payload_type) in enumerate(payload_types):
                enum_value = camel_to_snake_case(field_name).upper()
                all_wrap_params = param_list + [f'const {payload_type}& payload']
                
                result += f'\n    /**\n'
                result += f'     * Create a {structName} envelope wrapping a {payload_type} payload.\n'
                result += f'     * @param payload The {payload_type} message to wrap\n'
                for f_name, f in msg.fields.items():
                    if f.is_array or f.field_type in ("string", "bytes"):
                        continue
                    result += f'     * @param {f.name} Envelope field value\n'
                result += f'     * @return A fully initialized {structName} envelope\n'
                result += f'     */\n'
                result += f'    static {structName} wrap({", ".join(all_wrap_params)}) {{\n'
                result += f'        {structName} envelope{{}};\n'
                
                # Initialize envelope fields
                for init_line in init_list:
                    result += f'{init_line}\n'
                
                # Set the discriminator using enum value
                if oneof.auto_discriminator:
                    result += f'        envelope.{oneof_name}_discriminator = {enum_name}::{enum_value};\n'
                
                # Copy payload
                result += f'        std::memcpy(&envelope.{oneof_name}.{field_name}, &payload, sizeof({payload_type}));\n'
                result += f'        return envelope;\n'
                result += f'    }}\n'
            
            # Generate a helper to get the field order
            if oneof.auto_discriminator:
                result += f'\n    /**\n'
                result += f'     * Get the discriminator value of the wrapped payload.\n'
                result += f'     * @return The {enum_name} enum value for the active payload\n'
                result += f'     */\n'
                result += f'    {enum_name} getPayloadField() const {{\n'
                result += f'        return {oneof_name}_discriminator;\n'
                result += f'    }}\n'
        
        return result


class FileCppGen():
    """C++ output of one package: a header per enum and per message/struct in
    ``<package>/<Type>.hpp``, and the package header ``<package>.structframe.hpp`` that
    includes them all and adds the package-wide declarations (package ID, constants,
    ``WIRE_HASH``, ``get_message_info``).

    A per-type header includes only the headers of the types it uses, so a source file that
    includes just the messages it needs is not rebuilt when other messages change.
    """

    EXT = 'hpp'

    @staticmethod
    def type_header_path(package_name, type_name):
        """Path of a type's header, relative to the output directory ('/'-separated)."""
        return f'{package_name}/{type_name}.{FileCppGen.EXT}'

    @staticmethod
    def _type_header(package, kind, name, includes, body):
        namespace_name = camel_to_snake_case(package.name)
        out = ['/* Automatically generated struct frame header for C++ */\n',
               '/* Generated by struct-frame %s. */\n' % version,
               f'/* {kind} {name} of package {package.name}. {package.name}.structframe.hpp '
               f'includes every type of the package. */\n\n',
               '#pragma once\n']
        out += [f'#include {inc}\n' for inc in includes]
        out += ['\nnamespace structframe {\n', f'namespace {namespace_name} {{\n\n', body,
                f'}}  // namespace {namespace_name}\n', '}  // namespace structframe\n']
        return ''.join(out)

    @staticmethod
    def generate_type_headers(package, equality=False):
        """{path relative to the output directory: content} of the package's per-type headers."""
        files = {}
        for enum in package.enums.values():
            files[FileCppGen.type_header_path(package.name, enum.name)] = FileCppGen._type_header(
                package, 'Enum', enum.name, ['<cstdint>'], EnumCppGen.generate(enum, True) + '\n')

        # Packing is decided for the whole package (a packed struct must not embed an
        # unpacked one): structs are packed unless every message is variable, in which case
        # serialization goes field by field and never relies on the struct layout.
        packed_structs = not all(m.variable for m in package.messages.values())
        for msg in package.messages.values():
            includes = ['<cstdint>', '<cstddef>']
            if equality:
                includes.append('<cstring>')
            # std::enable_if_t in the envelope helpers.
            includes.append('<type_traits>')
            if _lit.message_needs_math(msg):
                includes.append('<cmath>  // INFINITY / NAN')
            # Angle brackets so the -I search path is used: the SDK's copy of frame_base.hpp
            # then satisfies the include when generated headers are compiled with the SDK.
            includes.append('<frame_base.hpp>')
            includes += ['"%s"' % type_header_include(package.name, dep_pkg, dep_name, FileCppGen.EXT)
                         for dep_pkg, dep_name in message_type_dependencies(msg)]
            body = MessageCppGen.generate(msg, True, package, equality, packed_structs)
            if packed_structs:
                body = '#pragma pack(push, 1)\n' + body + '#pragma pack(pop)\n\n'
            kind = 'Message' if msg.id is not None else 'Struct'
            files[FileCppGen.type_header_path(package.name, msg.name)] = FileCppGen._type_header(
                package, kind, msg.name, includes, body)
        return files

    @staticmethod
    def generate(package, imported_packages=None, equality=False):
        """The package header: includes every per-type header (see generate_type_headers)."""
        yield '/* Automatically generated struct frame header for C++ */\n'
        yield '/* Generated by struct-frame %s. */\n\n' % version
        yield format_file_docs(package, '// ')

        yield '#pragma once\n'
        yield '#include <cstdint>\n'
        yield '#include <cstddef>\n'
        if _lit.consts_need_math(package):
            yield '#include <cmath>  // INFINITY / NAN\n'
        # frame_base.hpp: MessageInfo for get_message_info.
        yield '#include <frame_base.hpp>\n'

        # Include generated headers for imported packages (enables language server navigation)
        if imported_packages:
            for pkg_name in imported_packages:
                yield '#include "%s.structframe.hpp"\n' % pkg_name

        types = list(package.enums) + list(package.messages)
        if types:
            yield ('\n// One header per type. A source file that includes only the types it uses,\n'
                   f'//   #include "{FileCppGen.type_header_path(package.name, types[-1])}"\n'
                   '// is not rebuilt when other types of the package change.\n')
            for name in types:
                yield '#include "%s"\n' % FileCppGen.type_header_path(package.name, name)

        yield '\n'

        namespace_name = camel_to_snake_case(package.name)
        yield f'namespace structframe {{\n'
        yield f'namespace {namespace_name} {{\n\n'

        if package.package_id is not None:
            # Add package ID constant
            yield f'/* Package ID for extended message IDs */\n'
            yield f'constexpr uint8_t PACKAGE_ID = {package.package_id};\n\n'

        consts = _lit.package_consts(package)
        if consts:
            yield '/* Constants */\n'
            for const in consts:
                for line in _lit.doc_lines(const.comments):
                    yield f'// {line}\n'.replace('//  \n', '//\n')
                yield _lit.cpp_const(_lit.const_name(const), const.const_type, const.value) + '\n'
            yield '\n'

        # Generate get_message_length / get_message_info in the same namespace
        # as the structs, under structframe::<pkg>.
        if package.messages:
            if package.package_id is not None:
                # When using package ID, message ID is 16-bit (package_id << 8 | msg_id)
                yield 'inline bool get_message_length(uint16_t msg_id, size_t* size) {\n'
                yield '    // Extract package ID and message ID from 16-bit message ID\n'
                yield '    uint8_t pkg_id = static_cast<uint8_t>(msg_id >> 8);\n'
                yield '    uint8_t local_msg_id = static_cast<uint8_t>(msg_id & 0xFF);\n'
                yield '    \n'
                yield f'    // Check if this is our package\n'
                yield f'    if (pkg_id != {namespace_name}::PACKAGE_ID) {{\n'
                yield f'        return false;\n'
                yield f'    }}\n'
                yield '    \n'
                yield '    switch (local_msg_id) {\n'
            else:
                # Flat namespace mode: 8-bit message ID
                yield 'inline bool get_message_length(size_t msg_id, size_t* size) {\n'
                yield '    switch (msg_id) {\n'

            for key, msg in package.sortedMessages().items():
                qualName = '%s::%s' % (namespace_name, msg.name)
                if msg.id is not None:
                    if package.package_id is not None:
                        # When using package ID, compare against local message ID
                        yield '        case %d: *size = %s::MAX_SIZE; return true;\n' % (msg.id, qualName)
                    else:
                        # No package ID, compare against MSG_ID from MessageBase
                        yield '        case %s::MSG_ID: *size = %s::MAX_SIZE; return true;\n' % (qualName, qualName)

            yield '        default: break;\n'
            yield '    }\n'
            yield '    return false;\n'
            yield '}\n\n'

            # Generate unified get_message_info function
            if package.package_id is not None:
                # When using package ID, message ID is 16-bit
                yield 'inline MessageInfo get_message_info(uint16_t msg_id) {\n'
                yield '    // Extract package ID and message ID from 16-bit message ID\n'
                yield '    uint8_t pkg_id = static_cast<uint8_t>(msg_id >> 8);\n'
                yield '    uint8_t local_msg_id = static_cast<uint8_t>(msg_id & 0xFF);\n'
                yield '    \n'
                yield f'    // Check if this is our package\n'
                yield f'    if (pkg_id != {namespace_name}::PACKAGE_ID) {{\n'
                yield f'        return MessageInfo{{}};\n'
                yield f'    }}\n'
                yield '    \n'
                yield '    switch (local_msg_id) {\n'
            else:
                # Flat namespace mode: 8-bit message ID
                yield 'inline MessageInfo get_message_info(uint16_t msg_id) {\n'
                yield '    switch (msg_id) {\n'

            for key, msg in package.sortedMessages().items():
                qualName = '%s::%s' % (namespace_name, msg.name)
                if msg.id is not None:
                    # min_size for the cnt_len_errors range check: MIN_SIZE for variable
                    # messages, BASE_SIZE otherwise (extensions may be truncated) — matches c_gen
                    effective_min = msg.min_size if msg.variable else msg.base_size
                    if package.package_id is not None:
                        # When using package ID, compare against local message ID
                        yield '        case %d: return MessageInfo{%s::MAX_SIZE, %s::MAGIC1, %s::MAGIC2, %s::BASE_SIZE, %d};\n' % (
                            msg.id, qualName, qualName, qualName, qualName, effective_min)
                    else:
                        # No package ID, compare against MSG_ID from MessageBase
                        yield '        case %s::MSG_ID: return MessageInfo{%s::MAX_SIZE, %s::MAGIC1, %s::MAGIC2, %s::BASE_SIZE, %d};\n' % (
                            qualName, qualName, qualName, qualName, qualName, effective_min)

            yield '        default: break;\n'
            yield '    }\n'
            yield '    return MessageInfo{};\n'
            yield '}\n\n'

        yield f'\n}}  // namespace {namespace_name}\n'
        yield f'}}  // namespace structframe\n'


class TestCppGen():
    """Generator for C++ test code with dummy values for round-trip verification."""
    
    @staticmethod
    def _get_dummy_value(field, use_namespace=False, index=0):
        """Generate a dummy value for a field based on its type."""
        type_name = field.field_type
        
        # Basic type dummy values - values are computed as Python integers and formatted into C++ literals
        base_uint64 = 9876543210
        base_int64 = 9876543210
        base_float = 3.14159
        
        type_values = {
            "uint8": f"{(42 + index) % 256}",
            "int8": f"{(42 + index) % 128}",
            "uint16": f"{1000 + index}",
            "int16": f"{500 + index}",
            "uint32": f"{123456 + index}U",
            "int32": f"{123456 + index}",
            "uint64": f"{base_uint64 + index}ULL",
            "int64": f"{base_int64 + index}LL",
            "float": f"{base_float + index}f",
            "double": f"{2.718281828 + index}",
            "bool": "true" if index % 2 == 0 else "false",
        }
        
        if type_name in type_values:
            return type_values[type_name]
        elif type_name in ("string", "bytes"):
            return f'"test_{index}"'
        elif field.is_enum:
            # Return the first enum value - this is a safe default
            if use_namespace:
                type_pkg = field.type_package if field.type_package else field.package
                if type_pkg != field.package:
                    return f"static_cast<{camel_to_snake_case(type_pkg)}::{type_name}>(0)"
                # Nested (message-scoped) enum: qualify with the parent message name.
                if getattr(field, 'type_message', None):
                    return f"static_cast<{field.type_message}::{type_name}>(0)"
                return f"static_cast<{type_name}>(0)"
            else:
                pkg_prefix = field.type_package if field.type_package else field.package
                if getattr(field, 'type_message', None):
                    return f"static_cast<{pascal_case(pkg_prefix)}{field.type_message}::{type_name}>(0)"
                return f"static_cast<{pascal_case(pkg_prefix)}{type_name}>(0)"
        else:
            # Nested struct - return empty braces for aggregate init
            return "{}"
        
    @staticmethod
    def _generate_field_init(field, use_namespace=False, prefix="msg", index=0):
        """Generate initialization code for a field."""
        var_name = field.name
        type_name = field.field_type
        result = ""
        
        # Handle arrays
        if field.is_array:
            if field.size_option is not None:
                # Fixed array
                for i in range(min(field.size_option, 3)):  # Initialize first 3 elements
                    if type_name in ("string", "bytes"):
                        result += c_copy_test_text(f'{prefix}.{var_name}[{i}]', f'test_{i}', field.element_size, 'std::')
                    else:
                        result += f"    {prefix}.{var_name}[{i}] = {TestCppGen._get_dummy_value(field, use_namespace, i)};\n"
            elif field.max_size is not None:
                # Variable array - set count and fill some elements
                num_elements = min(field.max_size, 3)
                result += f"    {prefix}.{var_name}.count = {num_elements};\n"
                for i in range(num_elements):
                    if type_name in ("string", "bytes"):
                        result += c_copy_test_text(f'{prefix}.{var_name}.data[{i}]', f'test_{i}', field.element_size, 'std::')
                    else:
                        result += f"    {prefix}.{var_name}.data[{i}] = {TestCppGen._get_dummy_value(field, use_namespace, i)};\n"
        # Handle regular strings
        elif type_name in ("string", "bytes"):
            if field.size_option is not None:
                # Fixed string
                result += c_copy_test_text(f'{prefix}.{var_name}', 'test_string', field.size_option, 'std::')
            elif field.max_size is not None:
                # Variable string. Clamp the test string to the field's max_size
                # so length stays within capacity (length > max_size is rejected
                # by decoders).
                test_str = "test_string"[:field.max_size]
                result += f'    {prefix}.{var_name}.length = {len(test_str)};\n'
                result += f'    std::memcpy({prefix}.{var_name}.data, "{test_str}", {len(test_str)});\n'
        else:
            # Regular field
            result += f"    {prefix}.{var_name} = {TestCppGen._get_dummy_value(field, use_namespace, index)};\n"
        
        return result
    
    @staticmethod
    def _generate_oneof_init(oneof_name, oneof, use_namespace, prefix):
        """Populate the first variant of *oneof* and select it via the discriminator."""
        if not oneof.fields:
            return ""
        variant_name, variant = next(iter(oneof.fields.items()))
        out = ""
        if oneof.auto_discriminator and oneof.variant_info:
            # decltype: the discriminator is an integer for msgid oneofs and an enum
            # class for field_order oneofs.
            member = f"{prefix}.{oneof_name}_discriminator"
            out += f"    {member} = static_cast<decltype({member})>({oneof.variant_info[0][0]});\n"
        out += TestCppGen._generate_field_init(variant, use_namespace, f"{prefix}.{oneof_name}", 0)
        return out

    @staticmethod
    def generate(package):
        """Generate test code for all messages in a package."""
        yield '/* Automatically generated test code for struct-frame messages */\n'
        yield '/* This file provides round-trip encode/decode verification tests */\n'
        yield '/* Generated by struct-frame %s. */\n\n' % version
        
        yield '#pragma once\n\n'
        yield '#include <cstdio>\n'
        yield '#include <cstring>\n'
        yield '#include <cstdint>\n'
        
        # Always use namespaces (matching main generator)
        use_namespace = True
        namespace_name = camel_to_snake_case(package.name)
        
        # Include the message definitions
        yield f'#include "{package.name}.structframe.hpp"\n'
        yield '#include "frame_profiles.hpp"\n'
        yield '#include "profiling_tests.hpp"\n'
        yield '\n'
        
        yield f'namespace structframe {{\n'
        yield f'namespace {namespace_name} {{\n'
        yield f'namespace Tests {{\n\n'
        
        # Collect messages with IDs (can be used for round-trip testing). Messages with
        # ``oneof`` blocks are included: the first variant of each oneof is populated
        # and its discriminator set.
        testable_messages = [(key, msg) for key, msg in package.sortedMessages().items()
                            if msg.id is not None]
        
        # Generate message creation functions
        for key, msg in testable_messages:
            if use_namespace:
                structName = msg.name
                fullStructName = msg.name
            else:
                structName = '%s%s' % (pascal_case(msg.package), msg.name)
                fullStructName = structName
            
            yield f'/* Create a test instance of {structName} */\n'
            yield f'inline {fullStructName} create_test_{camel_to_snake_case(msg.name)}() {{\n'
            # Value-init (not `msg{}`) so every byte of a oneof union is zero: the
            # round-trip check memcmp()s the whole object.
            yield f'    {fullStructName} msg = {fullStructName}();\n'

            field_index = 0
            for field_key, field in msg.fields.items():
                yield TestCppGen._generate_field_init(field, use_namespace, "msg", field_index)
                field_index += 1
            for oneof_name, oneof in getattr(msg, 'oneofs', {}).items():
                yield TestCppGen._generate_oneof_init(oneof_name, oneof, use_namespace, "msg")
            
            yield '    return msg;\n'
            yield '}\n\n'
        
        # Generate test function for a single message
        yield '/* Test result structure */\n'
        yield 'struct TestResult {\n'
        yield '    bool passed;\n'
        yield '    const char* message_name;\n'
        yield '    const char* error_msg;\n'
        yield '    bool skipped = false;  /* profile-incompatible: not a real pass */\n'
        yield '};\n\n'
        
        # Generate per-message test functions
        for key, msg in testable_messages:
            if use_namespace:
                structName = msg.name
            else:
                structName = '%s%s' % (pascal_case(msg.package), msg.name)
            
            func_name = f'test_{camel_to_snake_case(msg.name)}'
            yield f'/* Test round-trip encode/decode for {structName} */\n'
            yield f'template <typename Config>\n'
            yield f'inline TestResult {func_name}() {{\n'
            yield f'    using MsgT = {structName};\n'
            # Compile-time profile compatibility checks. Skipping is reported as PASS
            # so a profile that legitimately cannot carry a particular message does
            # not fail the round-trip test suite.
            yield f'    if constexpr (!Config::has_pkg_id && (MsgT::MSG_ID > 255)) {{\n'
            yield f'        return TestResult{{true, "{structName}", "skipped: msg_id > 255 requires has_pkg_id profile", true}};\n'
            yield f'    }} else if constexpr (Config::has_length && (MsgT::MAX_SIZE > Config::max_payload)) {{\n'
            yield f'        return TestResult{{true, "{structName}", "skipped: message exceeds profile max_payload", true}};\n'
            yield f'    }} else {{\n'
            yield f'        uint8_t buffer[(MsgT::MAX_SIZE > 4096) ? (MsgT::MAX_SIZE + 128) : 4096];\n'
            yield f'        auto msg = create_test_{camel_to_snake_case(msg.name)}();\n'
            yield f'        bool passed = structframe::ProfilingTests::verify_roundtrip<MsgT, Config>(\n'
            yield f'            msg, buffer, sizeof(buffer), get_message_info);\n'
            yield f'        return TestResult{{passed, "{structName}", passed ? nullptr : "Round-trip verification failed"}};\n'
            yield f'    }}\n'
            yield f'}}\n\n'
        
        # Generate master test function that runs all message tests
        yield '/* Number of test messages */\n'
        yield f'static constexpr size_t TEST_MESSAGE_COUNT = {len(testable_messages)};\n\n'
        
        yield '/* Run all message tests with a specific profile.\n'
        yield ' * Profile-incompatible messages are counted in *out_skipped* (NOT as\n'
        yield ' * passes); ``tested[i]`` is set true when message i round-trips under this\n'
        yield ' * profile so the caller can verify every message is exercised somewhere.\n'
        yield ' * Returns the number of genuine passes. */\n'
        yield 'template <typename Config>\n'
        yield 'inline size_t run_all_tests(bool* tested, size_t& out_skipped, bool verbose = false) {\n'
        yield '    size_t passed = 0;\n'
        yield '    out_skipped = 0;\n'
        if not testable_messages:
            # No message to round-trip: no results array (it would have size zero).
            yield '    (void)tested;\n'
        else:
            yield '    TestResult results[] = {\n'
            for key, msg in testable_messages:
                func_name = f'test_{camel_to_snake_case(msg.name)}'
                yield f'        {func_name}<Config>(),\n'
            yield '    };\n'
            yield '    \n'
            yield '    for (size_t i = 0; i < TEST_MESSAGE_COUNT; i++) {\n'
            yield '        if (results[i].skipped) {\n'
            yield '            out_skipped++;\n'
            yield '            if (verbose) {\n'
            yield '                std::printf("[SKIP] %s: %s\\n", results[i].message_name,\n'
            yield '                           results[i].error_msg ? results[i].error_msg : "");\n'
            yield '            }\n'
            yield '        } else if (results[i].passed) {\n'
            yield '            passed++;\n'
            yield '            tested[i] = true;\n'
            yield '            if (verbose) {\n'
            yield '                std::printf("[PASS] %s\\n", results[i].message_name);\n'
            yield '            }\n'
            yield '        } else {\n'
            yield '            if (verbose) {\n'
            yield '                std::printf("[FAIL] %s: %s\\n", results[i].message_name, \n'
            yield '                           results[i].error_msg ? results[i].error_msg : "Unknown error");\n'
            yield '            }\n'
            yield '        }\n'
            yield '    }\n'
            yield '    \n'
        yield '    if (verbose) {\n'
        yield '        std::printf("\\nTest Results: %zu/%zu passed (%zu skipped)\\n", passed, TEST_MESSAGE_COUNT - out_skipped, out_skipped);\n'
        yield '    }\n'
        yield '    \n'
        yield '    return passed;\n'
        yield '}\n\n'
        
        # Generate profiling test function
        yield '/* Run profiling tests for all messages with a specific profile */\n'
        yield 'template <typename Config>\n'
        yield 'inline void run_profiling_tests(bool verbose = false) {\n'
        if testable_messages:
            yield '    uint8_t buffer[4096];\n'
        yield '    \n'
        yield '    if (verbose) {\n'
        yield '        std::printf("Running profiling tests (%zu iterations each)...\\n", \n'
        yield '                   structframe::ProfilingTests::PROFILE_ITERATIONS);\n'
        yield '    }\n'
        yield '    \n'
        
        for key, msg in testable_messages:
            if use_namespace:
                structName = msg.name
            else:
                structName = '%s%s' % (pascal_case(msg.package), msg.name)
            
            yield f'    {{\n'
            yield f'        auto msg = create_test_{camel_to_snake_case(msg.name)}();\n'
            yield f'        auto result = structframe::ProfilingTests::run_packed_profiling<{structName}, Config>(\n'
            yield f'            msg, buffer, sizeof(buffer), get_message_info);\n'
            yield f'        \n'
            yield f'        if (verbose) {{\n'
            yield f'            std::printf("{structName}:\\n");\n'
            yield f'            std::printf("  Roundtrip: %s\\n", result.roundtrip_verified ? "OK" : "FAIL");\n'
            yield f'            std::printf("  Encode packed:  %zu iterations, %zu bytes\\n", \n'
            yield f'                       result.encode_packed.iterations, result.encode_packed.bytes_total);\n'
            yield f'            std::printf("  Decode packed:  %zu iterations, %zu bytes\\n", \n'
            yield f'                       result.decode_packed.iterations, result.decode_packed.bytes_total);\n'
            yield f'        }}\n'
            yield f'    }}\n'
            yield f'    \n'
        
        yield '}\n\n'

        # Generate a runner that exercises all 5 frame profiles.
        # Returns true only if every (message, profile) pair either round-trips
        # successfully or is correctly skipped due to profile/message incompatibility.
        yield '/* Run round-trip tests across all 5 frame profiles */\n'
        yield 'inline bool run_roundtrip_all_profiles(bool verbose = false) {\n'
        yield '    using namespace structframe;\n'
        yield '    struct ProfileEntry { const char* name; size_t (*runner)(bool*, size_t&, bool); };\n'
        yield '    ProfileEntry profiles[] = {\n'
        yield '        {"ProfileStandard", run_all_tests<ProfileStandardConfig>},\n'
        yield '        {"ProfileSensor",   run_all_tests<ProfileSensorConfig>},\n'
        yield '        {"ProfileIPC",      run_all_tests<ProfileIPCConfig>},\n'
        yield '        {"ProfileBulk",     run_all_tests<ProfileBulkConfig>},\n'
        yield '        {"ProfileNetwork",  run_all_tests<ProfileNetworkConfig>},\n'
        yield '    };\n'
        yield '    bool all_passed = true;\n'
        yield '    /* tested[i] becomes true once message i round-trips under any profile. */\n'
        yield '    bool tested[TEST_MESSAGE_COUNT == 0 ? 1 : TEST_MESSAGE_COUNT] = {false};\n'
        yield '    for (const auto& p : profiles) {\n'
        yield '        if (verbose) std::printf("\\n--- %s ---\\n", p.name);\n'
        yield '        size_t skipped = 0;\n'
        yield '        size_t passed = p.runner(tested, skipped, verbose);\n'
        yield '        size_t expected = TEST_MESSAGE_COUNT - skipped;\n'
        yield '        if (passed != expected) {\n'
        yield '            all_passed = false;\n'
        yield '            std::printf("[FAIL] %s: %zu/%zu passed (%zu skipped)\\n", p.name, passed, expected, skipped);\n'
        yield '        } else if (verbose) {\n'
        yield '            std::printf("[OK] %s: %zu/%zu passed (%zu skipped)\\n", p.name, passed, expected, skipped);\n'
        yield '        }\n'
        yield '    }\n'
        if testable_messages:
            yield '    /* Messages skipped under every profile are not exercised by this\n'
            yield '     * generated suite (e.g. cross-package messages the per-package\n'
            yield '     * registry cannot resolve). Reported loudly but non-fatally -- a\n'
            yield '     * profile that *attempts* a message and fails is caught above. */\n'
            yield '    for (size_t i = 0; i < TEST_MESSAGE_COUNT; i++) {\n'
            yield '        if (!tested[i]) std::printf("[WARN] message index %zu skipped under every profile, not exercised\\n", i);\n'
            yield '    }\n'
        yield '    return all_passed;\n'
        yield '}\n\n'


        yield f'}}  // namespace Tests\n'
        yield f'}}  // namespace {namespace_name}\n'
        yield f'}}  // namespace structframe\n'

    @staticmethod
    def generate_roundtrip_main(package):
        """Generate a self-contained ``test_roundtrip_<pkg>.cpp`` file with a
        ``main()`` that runs round-trip encode/decode tests for every message
        in *package* across all five frame profiles.
        """
        namespace_name = camel_to_snake_case(package.name)
        yield '/* Automatically generated round-trip test for struct-frame messages. */\n'
        yield f'/* Generated by struct-frame {version}. */\n'
        yield '/*\n'
        yield ' * For every message in the package this binary populates the\n'
        yield ' * fields with deterministic dummy values, encodes the message via\n'
        yield ' * BufferWriter / FrameEncoder, decodes it back via the parser used\n'
        yield ' * by AccumulatingReader and verifies that the decoded message\n'
        yield ' * matches the original. Every message is exercised against all\n'
        yield ' * five frame profiles (Standard, Sensor, IPC, Bulk, Network).\n'
        yield ' * Combinations that are intentionally incompatible (e.g. msg_id\n'
        yield ' * > 255 on a profile without pkg_id, or a payload that exceeds\n'
        yield ' * the profile maximum) are reported as skipped, not as failures.\n'
        yield ' */\n\n'
        yield '#include <cstdio>\n'
        yield '#include <cstring>\n'
        yield f'#include "{package.name}.tests.hpp"\n\n'
        yield 'int main(int argc, char** argv) {\n'
        yield '    bool verbose = false;\n'
        yield '    for (int i = 1; i < argc; i++) {\n'
        yield '        if (std::strcmp(argv[i], "-v") == 0 || std::strcmp(argv[i], "--verbose") == 0) {\n'
        yield '            verbose = true;\n'
        yield '        }\n'
        yield '    }\n\n'
        yield f'    std::printf("Running round-trip tests for package \'{package.name}\' across 5 profiles...\\n");\n'
        yield f'    bool ok = structframe::{namespace_name}::Tests::run_roundtrip_all_profiles(verbose);\n'
        yield '    if (ok) {\n'
        yield f'        std::printf("[TEST PASSED] All round-trip tests for \'{package.name}\' succeeded.\\n");\n'
        yield '        return 0;\n'
        yield '    } else {\n'
        yield f'        std::printf("[TEST FAILED] Round-trip tests for \'{package.name}\' had failures.\\n");\n'
        yield '        return 1;\n'
        yield '    }\n'
        yield '}\n'
