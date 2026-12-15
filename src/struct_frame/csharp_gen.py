#!/usr/bin/env python3
# kate: replace-tabs on; indent-width 4;
"""
C# code generator for struct-frame.

This module generates C# code for struct serialization using
classes with manual Pack/Unpack methods for binary compatibility.
"""

from struct_frame import version, NamingStyleC, pascal_case, get_discriminator_enum_name, build_discriminator_enum_values, normalize_bytes_type
from struct_frame.base import format_file_docs, length_clamp_needed
from struct_frame import literals as _lit
from xml.sax.saxutils import escape as xml_escape
import math
import os

_style_c = NamingStyleC()

# Mapping from proto types to C# types
csharp_types = {
    "uint8": "byte",
    "int8": "sbyte",
    "uint16": "ushort",
    "int16": "short",
    "uint32": "uint",
    "int32": "int",
    "bool": "bool",
    "float": "float",
    "double": "double",
    "uint64": "ulong",
    "int64": "long",
    "string": "byte[]",
    "bytes": "byte[]",
}

# Mapping from proto types to byte sizes
csharp_type_sizes = {
    "uint8": 1,
    "int8": 1,
    "uint16": 2,
    "int16": 2,
    "uint32": 4,
    "int32": 4,
    "bool": 1,
    "float": 4,
    "double": 8,
    "uint64": 8,
    "int64": 8,
}


# The .NET analyzers (AnalysisMode=Recommended) report names with underscores (CA1707) and
# names that end in a reserved suffix such as "Enum" (CA1711). Names from the schema keep
# their spelling in every language, so each declaration that carries one suppresses just
# that rule, and only when one of its own names needs it.
_CS_SCHEMA_NAME_RULES = {
    'CA1707': 'CA1707:Identifiers should not contain underscores',
    'CA1711': 'CA1711:Identifiers should not have incorrect suffix',
}
_CS_RESERVED_TYPE_SUFFIXES = (
    'Attribute', 'Collection', 'DataSet', 'DataTable', 'Delegate', 'Dictionary', 'Enum',
    'EventArgs', 'EventHandler', 'Ex', 'Exception', 'Flag', 'Flags', 'Impl', 'New',
    'Permission', 'Queue', 'Stack', 'Stream',
)
_CS_RESERVED_MEMBER_SUFFIXES = ('Ex', 'New')


def cs_schema_name_suppressions(indent, name=None, inner_names=(), member=False,
                                justification='Names from the schema keep their spelling in every language.'):
    """``[SuppressMessage]`` lines for a declaration named after the schema.

    CA1707 when *name* (the declaration's own name) or one of *inner_names* (enum members,
    constants, parameters) has an underscore after its first character; CA1711 when *name*
    ends in a suffix that rule reserves for a type, or for a method when *member* is set.
    """
    rules = []
    if any('_' in n[1:] for n in (*inner_names, *([name] if name else []))):
        rules.append('CA1707')
    suffixes = _CS_RESERVED_MEMBER_SUFFIXES if member else _CS_RESERVED_TYPE_SUFFIXES
    if name and name.endswith(suffixes):
        rules.append('CA1711')
    return ''.join(
        f'{indent}[global::System.Diagnostics.CodeAnalysis.SuppressMessage("Naming", '
        f'"{_CS_SCHEMA_NAME_RULES[rule]}", Justification = "{justification}")]\n'
        for rule in rules)


def _cs_is_type_default(field):
    """Whether a scalar field's schema default is its C# type's default value, so the
    property needs no initializer (CA1805). Not for -0.0, whose bits differ from 0.0."""
    if field.is_enum or field.field_type not in csharp_type_sizes:
        return False
    if field.field_type in ('float', 'double'):
        value = float(field.default)
        return value == 0.0 and math.copysign(1.0, value) > 0
    if field.field_type == 'bool':
        return not field.default
    return int(field.default) == 0


def _csharp_byte_array_literal(data):
    """Render `data` as a C# array-initializer list body, e.g. "0x01, 0x02"."""
    return ', '.join('0x%02x' % b for b in data)


def _csharp_scalar_default_literal(field, base_type):
    """Render field.default as a C# literal for a property initializer."""
    if field.is_enum:
        # Top-level enums use SCREAMING_CASE entries (EnumCSharpGen.generate,
        # via NamingStyleC.enum_entry); nested (message-scoped) enums use
        # PascalCase (EnumCSharpGen.generate_nested) -- see Field.type_message.
        entry = pascal_case(field.default) if field.type_message else _style_c.enum_entry(field.default)
        return f'{base_type}.{entry}'
    return _lit.cs_scalar(field.field_type, field.default)


def _cs_bytes_of(value):
    return value if isinstance(value, (bytes, bytearray)) else value.encode('utf-8')


def _cs_is_struct_field(field):
    return not field.is_default_type and not field.is_enum and field.type_ref is not None


def _cs_struct_has_defaults(msg):
    return msg is not None and getattr(msg, 'default_bytes', b"") not in (b"", b"\x00" * msg.size)


def _cs_base_type(field):
    type_name = normalize_bytes_type(field.field_type)
    return csharp_types.get(type_name, type_name)


def _cs_bytes_expr(data, length):
    return 'new byte[] { ' + _csharp_byte_array_literal(bytes(data).ljust(length, b"\x00")) + ' }'


def _cs_scalar_expr(field, value):
    if field.is_enum:
        entry = pascal_case(value) if field.type_message else _style_c.enum_entry(value)
        return f'{_cs_base_type(field)}.{entry}'
    return _lit.cs_scalar(field.field_type, value)


def _cs_struct_expr(field, value):
    """``new T { Prop = ..., ... }`` for a struct value (unset fields keep T's defaults)."""
    pairs = []
    for name, sub_value in value.items():
        pairs.extend(_cs_property_values(field.type_ref.fields[name], sub_value))
    inits = ', '.join(f'{prop} = {expr}' for prop, expr in pairs)
    return f'new {_cs_base_type(field)} {{ {inits} }}' if inits else f'new {_cs_base_type(field)}()'


def _cs_property_values(field, value):
    """(property name, initializer expression) pairs that give *field* its *value*."""
    prop = pascal_case(field.name)
    type_name = normalize_bytes_type(field.field_type)
    if field.is_array:
        capacity = field.size_option if field.size_option is not None else field.max_size
        if type_name == "string":
            data = b"".join(_cs_bytes_of(v).ljust(field.element_size, b"\x00") for v in value)
            expr = _cs_bytes_expr(data, capacity * field.element_size)
        elif field.is_enum:
            expr = 'new byte[] { ' + ', '.join(
                [str(field.type_ref.data[v][0]) for v in value] + ['0'] * (capacity - len(value))) + ' }'
        elif _cs_is_struct_field(field):
            rest = f'new {_cs_base_type(field)}()' if _cs_struct_has_defaults(field.type_ref) else 'null!'
            items = [_cs_struct_expr(field, v) for v in value] + [rest] * (capacity - len(value))
            expr = f'new {_cs_base_type(field)}[] {{ {", ".join(items)} }}'
        else:
            zero = 'false' if field.field_type == 'bool' else '0'
            items = [_lit.cs_scalar(field.field_type, v) for v in value] + [zero] * (capacity - len(value))
            expr = f'new {_cs_base_type(field)}[] {{ {", ".join(items)} }}'
        if field.size_option is not None:
            return [(prop, expr)]
        return [(f'{prop}Count', str(len(value))), (f'{prop}Data', expr)]
    if type_name == "string":
        data = _cs_bytes_of(value)
        if field.size_option is not None:
            return [(prop, _cs_bytes_expr(data, field.size_option))]
        return [(f'{prop}Length', str(len(data))), (f'{prop}Data', _cs_bytes_expr(data, field.max_size))]
    if _cs_is_struct_field(field):
        return [(prop, _cs_struct_expr(field, value))]
    return [(prop, _cs_scalar_expr(field, value))]


def _cs_struct_array_fill(field, capacity):
    """Initializer filling every slot of a struct array with the struct's defaults."""
    t = _cs_base_type(field)
    return f'Array.ConvertAll(new {t}[{capacity}], _ => new {t}())'


# BinaryPrimitives method suffix and width of each multi-byte primitive.
_CS_BINARY = {"uint16": ("UInt16", 2), "int16": ("Int16", 2), "uint32": ("UInt32", 4),
              "int32": ("Int32", 4), "uint64": ("UInt64", 8), "int64": ("Int64", 8),
              "float": ("Single", 4), "double": ("Double", 8)}


def _cs_variant_kind(field):
    """How a oneof variant is stored: 'message', 'fixed_bytes', 'enum' or 'primitive'.

    Variants are not only messages/structs: the documented form is
    ``oneof value { float temperature; int32 pressure; ... }``. Treating every variant
    as a message (``x.SerializeTo`` / ``T.Deserialize``) did not compile for those and,
    in the fixed layout, silently skipped them on decode.
    """
    t = normalize_bytes_type(field.field_type)
    if t == "string":
        return "fixed_bytes"
    if field.is_enum:
        return "enum"
    if t in csharp_types:
        return "primitive"
    return "message"


def _cs_variant_write(field, var, off):
    """C# statement writing oneof variant property *var* into ``buffer`` at *off*."""
    kind = _cs_variant_kind(field)
    t = normalize_bytes_type(field.field_type)
    if kind == "fixed_bytes":
        n = field.size_option if field.size_option is not None else field.size
        return f'if ({var} != null) Array.Copy({var}, 0, buffer, {off}, Math.Min({var}.Length, {n}));'
    if kind == "enum" or t == "int8":
        return f'buffer[{off}] = (byte){var};'
    if t == "uint8":
        return f'buffer[{off}] = {var};'
    if t == "bool":
        return f'buffer[{off}] = (byte)({var} ? 1 : 0);'
    if kind == "primitive":
        name, width = _CS_BINARY[t]
        return f'BinaryPrimitives.Write{name}LittleEndian(buffer.AsSpan({off}, {width}), {var});'
    return f'if ({var} != null) {var}.SerializeTo(buffer, {off});'


def _cs_variant_read(field, target, span):
    """C# statement setting *target* from a variant's bytes, the C# span expression *span*."""
    kind = _cs_variant_kind(field)
    t = normalize_bytes_type(field.field_type)
    if kind == "fixed_bytes":
        n = field.size_option if field.size_option is not None else field.size
        return (f'{{ var _v = {span}; {target} = new byte[{n}]; '
                f'_v[..Math.Min(_v.Length, {n})].CopyTo({target}.AsSpan()); }}')
    if kind == "enum":
        return f'{target} = ({field.field_type}){span}[0];'
    if t == "uint8":
        return f'{target} = {span}[0];'
    if t == "int8":
        return f'{target} = (sbyte){span}[0];'
    if t == "bool":
        return f'{target} = {span}[0] != 0;'
    if kind == "primitive":
        return f'{target} = BinaryPrimitives.Read{_CS_BINARY[t][0]}LittleEndian({span});'
    return f'{target} = {field.field_type}.Deserialize({span});'


def _cs_variant_span_size(field, size):
    """Bytes a variant reads: a message reads its MaxSize, anything else its own size."""
    return f'{field.field_type}.MaxSize' if _cs_variant_kind(field) == "message" else str(size)


def _oneof_payload_cases(oneof):
    """Return ``(discriminator_value, field_name, field)`` for each union variant.

    Variants repeating a discriminator value already emitted are dropped so the
    generated ``switch`` can never carry duplicate case labels (first wins --
    which is what the old declaration-order chain did for such a schema too).
    """
    cases = []
    seen = set()
    for disc_val, field_name, _field_size in oneof.variant_info:
        if disc_val in seen:
            continue
        seen.add(disc_val)
        cases.append((disc_val, field_name, oneof.fields[field_name]))
    return cases


def _oneof_payload_switch(oneof, oneof_name, indent, target_offset, clear_span=None):
    """Generate the union-payload write as a ``switch`` on the discriminator.

    The discriminator -- not property nullability or declaration order -- decides
    which union member is serialized. Members of the other variants may well be
    non-null (a nested type carrying schema defaults is constructed eagerly, and
    a reused message object keeps whatever was assigned before), so picking the
    first non-null property would happily write variant A's bytes underneath
    variant B's discriminator.

    Args:
        oneof: the oneof model (must have a discriminator).
        oneof_name: the oneof's schema name, source of the property name.
        indent: leading whitespace for the emitted ``switch``.
        target_offset: C# expression for where the payload starts in ``buffer``.
        clear_span: optional C# span expression covering the union bytes. When
            given, that range is zeroed before the ``switch`` runs, so a
            caller-supplied buffer cannot leak stale bytes into the frame when
            the selected member is null or a shorter variant follows a longer
            one.
    """
    oneof_pascal = pascal_case(oneof_name)
    body = ''
    if clear_span:
        body += f'{indent}// Clear the full union span first: the selected member may be null\n'
        body += f'{indent}// or shorter than a variant previously written into this buffer.\n'
        body += f'{indent}{clear_span}.Clear();\n'
    body += f'{indent}switch ((int){oneof_pascal}Discriminator)\n'
    body += indent + '{\n'
    for disc_val, field_name, _field in _oneof_payload_cases(oneof):
        field_var = pascal_case(field_name)
        body += f'{indent}    case {disc_val}:  // {field_name}\n'
        body += f'{indent}        {_cs_variant_write(_field, field_var, target_offset)}\n'
        body += f'{indent}        break;\n'
    body += indent + '}\n'
    return body


def _oneof_payload_declaration_order(oneof, indent, target_offset):
    """Union write for ``discriminator = none`` oneofs.

    Nothing on the wire identifies the active variant, so the first non-null
    member wins -- the application is responsible for keeping exactly one set.
    """
    body = ''
    first = True
    for field_name, _field in oneof.fields.items():
        field_var = pascal_case(field_name)
        # Value types are never null: a non-default value marks them as set.
        is_set = (f'{field_var} != null' if _cs_variant_kind(_field) in ("message", "fixed_bytes")
                  else f'{field_var} != default')
        body += f'{indent}{"if" if first else "else if"} ({is_set})\n'
        first = False
        body += indent + '{\n'
        body += f'{indent}    {_cs_variant_write(_field, field_var, target_offset)}\n'
        body += indent + '}\n'
    return body


def format_xml_summary(comments, indent='    ', fallback=None):
    """
    Format multi-line comments into a single XML summary block.
    
    Args:
        comments: List of comment strings
        indent: Indentation string (default: '    ')
    
    Returns:
        Formatted XML summary string with all comments in a single block
    """
    if not comments:
        if fallback is None:
            return ''
        comments = [fallback]
    
    result = f'{indent}/// <summary>\n'
    for comment in comments:
        # Strip leading/trailing slashes and whitespace. The text is XML: a schema comment
        # such as "(2 << 8) | 1" must be escaped or the compiler reports CS1570.
        clean_comment = xml_escape(comment.strip('/').strip())
        result += f'{indent}/// {clean_comment}\n'
    result += f'{indent}/// </summary>\n'
    return result



def _cs_capped(read, field):
    """`read` (a count/length read from the fixed layout) capped at max_size, as the
    variable decoder does: the layout has room for max_size elements only."""
    if not length_clamp_needed(field.max_size):
        return read
    cast = 'ushort' if field.max_size > 255 else 'byte'
    return f'({cast})Math.Min((int){read}, {field.max_size})'

class EnumCSharpGen():
    @staticmethod
    def generate(field):
        # C# uses XML doc comments with different formatting
        result = ''
        enum_name = field.name
        result += format_xml_summary(
            field.comments,
            indent='    ',
            fallback=f'Generated enum {enum_name}.',
        )
        result += cs_schema_name_suppressions(
            '    ', enum_name, [_style_c.enum_entry(name) for name in field.data])
        result += '    public enum %s : byte\n' % enum_name
        result += '    {\n'

        def csharp_comment_formatter(comments):
            if not comments:
                comments = ['Generated enum value.']
            lines = ['        /// <summary>']
            for c in comments:
                lines.append('        /// %s' % c.strip('/').strip())
            lines.append('        /// </summary>')
            return lines

        enum_values = []
        entries = list(field.data.items())
        for index, (entry_name, (value, comments)) in enumerate(entries):
            enum_values.extend(csharp_comment_formatter(comments or ['Generated enum value.']))
            comma = ',' if index < len(entries) - 1 else ''
            enum_values.append(
                '        %s = %s%s' % (_style_c.enum_entry(entry_name), value, comma)
            )

        result += '\n'.join(enum_values)
        result += '\n    }\n'

        return result

    @staticmethod
    def generate_nested(field, name_override=None):
        """Generate a nested enum inside a C# class body (double-indented)."""
        result = ''
        enum_name = name_override if name_override else field.name
        result += format_xml_summary(
            field.comments,
            indent='        ',
            fallback=f'Generated enum {enum_name}.',
        )
        # A nested enum named like a property of its message gets an "Enum" suffix
        # (MessageCSharpGen.generate), which CA1711 reports too.
        result += cs_schema_name_suppressions(
            '        ', enum_name, [pascal_case(name) for name in field.data])
        result += '        public enum %s : byte\n' % enum_name
        result += '        {\n'
        entries = list(field.data.items())
        for i, (entry_name, (value, comments)) in enumerate(entries):
            result += format_xml_summary(
                comments,
                indent='            ',
                fallback=f'Generated enum value {pascal_case(entry_name)}.',
            )
            comma = ',' if i < len(entries) - 1 else ''
            result += '            %s = %d%s\n' % (pascal_case(entry_name), value, comma)
        result += '        }\n'
        return result

    @staticmethod
    def generate_discriminator_enum(oneof, msg_name):
        """Generate a discriminator enum for field_order oneofs in C#."""
        if not oneof.auto_discriminator or oneof.discriminator_type != "field_order":
            return ''

        enum_name = get_discriminator_enum_name(oneof, msg_name)

        def none_entry():
            return '        None = 0,'

        def field_entry(field_name, field_order, is_last):
            comma = '' if is_last else ','
            return f'        {pascal_case(field_name)} = {field_order}{comma}'

        lines = build_discriminator_enum_values(oneof, none_entry, field_entry)
        result = f'    /// <summary>Discriminator enum for {msg_name}.{oneof.name} oneof</summary>\n'
        result += f'    public enum {enum_name} : byte\n'
        result += f'    {{\n'
        result += '        /// <summary>\n'
        result += '        /// No oneof field is selected.\n'
        result += '        /// </summary>\n'
        result += lines[0] + '\n'
        for index, line in enumerate(lines[1:]):
            field_name = list(oneof.fields)[index]
            result += '        /// <summary>\n'
            result += f'        /// Selects the {field_name} oneof field.\n'
            result += '        /// </summary>\n'
            result += line + '\n'
        result += f'    }}\n'
        return result

    @staticmethod
    def get_discriminator_enum_name(oneof, msg_name):
        """Get the enum type name for a field_order discriminator."""
        return get_discriminator_enum_name(oneof, msg_name)


class FieldCSharpGen():
    @staticmethod
    def generate_field_declaration(field, renamed_enums=None):
        """Generate C# field declaration"""
        result = ''
        var_name = pascal_case(field.name)
        type_name = normalize_bytes_type(field.field_type)

        # Add leading comments
        leading_comment = field.comments
        result += format_xml_summary(
            leading_comment,
            indent='        ',
            fallback=f'Field {field.name}.',
        )

        # Handle basic type resolution
        if type_name in csharp_types:
            base_type = csharp_types[type_name]
        else:
            # Use the type name directly - namespace/using directives handle scoping
            base_type = renamed_enums.get(type_name, type_name) if renamed_enums else type_name

        # Schema default of an array/string/struct field: property initializers.
        inits = dict(_cs_property_values(field, field.default)) if field.default is not None else {}

        def count_init(prop):
            # An empty array default leaves the count at 0, the type default (CA1805).
            return f' = {inits[prop]};' if inits.get(prop, '0') != '0' else ''

        # Handle arrays
        if field.is_array:
            struct_fill = _cs_is_struct_field(field) and _cs_struct_has_defaults(field.type_ref)
            if type_name == "string":
                # String arrays
                if field.size_option is not None:
                    # Fixed string array — pre-allocate so Equals/GetHashCode never throw NRE
                    total_bytes = field.size_option * (field.element_size or 1)
                    init = inits.get(var_name, f'new byte[{total_bytes}]')
                    result += f'        public byte[] {var_name} {{ get; set; }} = {init};  // Fixed string array: {field.size_option} strings, each max {field.element_size} chars\n'
                elif field.max_size is not None:
                    # Variable string array
                    count_type = "ushort" if field.max_size > 255 else "byte"
                    total_bytes = field.max_size * (field.element_size or 1)
                    result += f'        public {count_type} {var_name}Count {{ get; set; }}{count_init(var_name + "Count")}\n'
                    result += f'        /// <summary>Backing data for the {field.name} string array.</summary>\n'
                    init = inits.get(var_name + 'Data', f'new byte[{total_bytes}]')
                    result += f'        public byte[] {var_name}Data {{ get; set; }} = {init};  // Variable string array: up to {field.max_size} strings, each max {field.element_size} chars\n'
            else:
                # Non-string arrays
                if field.size_option is not None:
                    # Fixed array — pre-allocate so Equals/GetHashCode never throw NRE
                    if field.is_enum:
                        init = inits.get(var_name, f'new byte[{field.size_option}]')
                        result += f'        public byte[] {var_name} {{ get; set; }} = {init};  // Fixed array of {base_type}: {field.size_option} elements\n'
                    else:
                        fallback = (_cs_struct_array_fill(field, field.size_option) if struct_fill
                                    else f'new {base_type}[{field.size_option}]')
                        init = inits.get(var_name, fallback)
                        result += f'        public {base_type}[] {var_name} {{ get; set; }} = {init};  // Fixed array: {field.size_option} elements\n'
                elif field.max_size is not None:
                    # Variable array — backing store pre-allocated to max capacity
                    count_type = "ushort" if field.max_size > 255 else "byte"
                    result += f'        public {count_type} {var_name}Count {{ get; set; }}{count_init(var_name + "Count")}\n'
                    result += f'        /// <summary>Backing data for the {field.name} array.</summary>\n'
                    if field.is_enum:
                        init = inits.get(var_name + 'Data', f'new byte[{field.max_size}]')
                        result += f'        public byte[] {var_name}Data {{ get; set; }} = {init};  // Variable array of {base_type}: up to {field.max_size} elements\n'
                    else:
                        fallback = (_cs_struct_array_fill(field, field.max_size) if struct_fill
                                    else f'new {base_type}[{field.max_size}]')
                        init = inits.get(var_name + 'Data', fallback)
                        result += f'        public {base_type}[] {var_name}Data {{ get; set; }} = {init};  // Variable array: up to {field.max_size} elements\n'

        # Handle regular strings
        elif type_name == "string":
            default_text = _cs_bytes_of(field.default) if field.default is not None else b""
            if field.size_option is not None:
                # Fixed string — pre-allocate, filling with the schema default if any
                padded = _csharp_byte_array_literal(default_text.ljust(field.size_option, b"\x00"))
                init = f'new byte[] {{ {padded} }}' if default_text else f'new byte[{field.size_option}]'
                result += f'        public byte[] {var_name} {{ get; set; }} = {init};  // Fixed string: exactly {field.size_option} chars\n'
            elif field.max_size is not None:
                # Variable string
                length_type = "ushort" if field.max_size > 255 else "byte"
                length_init = f' = {len(default_text)};' if default_text else ''
                result += f'        public {length_type} {var_name}Length {{ get; set; }}{length_init}\n'
                padded = _csharp_byte_array_literal(default_text.ljust(field.max_size, b"\x00"))
                data_init = f'new byte[] {{ {padded} }}' if default_text else f'new byte[{field.max_size}]'
                result += f'        /// <summary>Backing data for the {field.name} string.</summary>\n'
                result += f'        public byte[] {var_name}Data {{ get; set; }} = {data_init};  // Variable string: up to {field.max_size} chars\n'

        # Handle regular fields
        else:
            if type_name not in csharp_types and not field.is_enum:
                # Nested struct - reference type. When the nested type has a
                # schema default somewhere in its own fields, construct it (so
                # those defaults apply) instead of leaving it null.
                nested = field.type_ref
                if field.default is not None:
                    result += f'        public {base_type} {var_name} {{ get; set; }} = {inits[var_name]};\n'
                elif nested is not None and getattr(nested, 'default_bytes', b"") != b"\x00" * getattr(nested, 'size', 0):
                    result += f'        public {base_type} {var_name} {{ get; set; }} = new {base_type}();\n'
                else:
                    result += f'        public {base_type} {var_name} {{ get; set; }} = null!;\n'
            elif field.default is not None and not _cs_is_type_default(field):
                result += f'        public {base_type} {var_name} {{ get; set; }} = {_csharp_scalar_default_literal(field, base_type)};\n'
            else:
                # Primitive type or enum without a default, or with the type's own default
                # (an explicit initializer would only repeat it: CA1805)
                result += f'        public {base_type} {var_name} {{ get; set; }}\n'

        return result

    @staticmethod
    def generate_pack_code(field, base_offset, use_offset_param=False):
        """Generate C# code to pack a field into a byte array buffer.
        
        Handles serialization of:
        - Fixed and variable-length strings
        - Fixed and variable-length arrays of primitives, enums, and nested structs
        - Primitive types (using BinaryPrimitives for endian-correct encoding)
        - Nested message types (using their SerializeTo method)
        
        Args:
            field: The field object containing type, size, and array information
            base_offset: The byte offset where this field starts in the buffer
            use_offset_param: If True, generates code using 'offset + N' syntax
                              for the PackTo() method variant. If False, uses
                              literal offset values for Serialize() method.
        
        Returns:
            List of C# code lines for serializing this field
        """
        lines = []
        var_name = pascal_case(field.name)
        type_name = normalize_bytes_type(field.field_type)
        
        # Local helper to format offset expressions
        def fmt_offset(off):
            if use_offset_param:
                return f'offset + {off}' if off > 0 else 'offset'
            return str(off)

        # IMPORTANT: Check is_array FIRST to handle arrays of primitives correctly
        if field.is_array:
            if type_name == "string":
                if field.size_option is not None:
                    # Fixed string array
                    total_size = field.size_option * field.element_size
                    lines.append(f'            if ({var_name} != null) Array.Copy({var_name}, 0, buffer, {fmt_offset(base_offset)}, Math.Min({var_name}.Length, {total_size}));')
                elif field.max_size is not None:
                    # Variable string array — count is 1 or 2 bytes on the wire,
                    # matching the ushort/byte property type and the layout in
                    # generate.py (count_bytes + max_size * element_size).
                    total_size = field.max_size * field.element_size
                    count_size = 2 if field.max_size > 255 else 1
                    if count_size == 2:
                        lines.append(f'            BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 2), {var_name}Count);')
                    else:
                        lines.append(f'            buffer[{fmt_offset(base_offset)}] = {var_name}Count;')
                    lines.append(f'            if ({var_name}Data != null) Array.Copy({var_name}Data, 0, buffer, {fmt_offset(base_offset + count_size)}, Math.Min({var_name}Data.Length, {total_size}));')
            else:
                element_size = field.element_size if field.element_size else csharp_type_sizes.get(field.field_type, 1)
                array_size = field.size_option if field.size_option else field.max_size
                # Subtract the count prefix (2 bytes when max_size > 255, else 1)
                # to get the bytes actually available for element data.
                if field.max_size is not None:
                    total_data_size = field.size - (2 if field.max_size > 255 else 1)
                else:
                    total_data_size = field.size
                if not field.is_enum and field.field_type not in csharp_type_sizes:
                    # Nested struct elements: the stride is the element struct's wire size.
                    element_size = total_data_size // array_size
                if field.size_option is not None:
                    # Fixed array
                    if field.is_enum:
                        lines.append(f'            if ({var_name} != null) Array.Copy({var_name}, 0, buffer, {fmt_offset(base_offset)}, Math.Min({var_name}.Length, {field.size_option}));')
                    elif field.field_type in csharp_type_sizes:
                        # Primitive array - use Buffer.BlockCopy
                        lines.append(f'            if ({var_name} != null)')
                        lines.append(f'                WireArray.Write({var_name}, buffer, {fmt_offset(base_offset)}, {total_data_size});')
                    else:
                        # Nested struct array - serialize each element using SerializeTo
                        lines.append(f'            if ({var_name} != null)')
                        lines.append(f'                for (int i = 0; i < Math.Min({var_name}.Length, {field.size_option}); i++)')
                        if use_offset_param:
                            lines.append(f'                    if ({var_name}[i] != null) {var_name}[i].SerializeTo(buffer, {fmt_offset(base_offset)} + i * {element_size});')
                        else:
                            lines.append(f'                    if ({var_name}[i] != null) {var_name}[i].SerializeTo(buffer, {base_offset} + i * {element_size});')
                elif field.max_size is not None:
                    # Variable array
                    count_size = 2 if field.max_size > 255 else 1
                    if field.max_size > 255:
                        lines.append(f'            BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 2), {var_name}Count);')
                    else:
                        lines.append(f'            buffer[{fmt_offset(base_offset)}] = {var_name}Count;')
                    if field.is_enum:
                        lines.append(f'            if ({var_name}Data != null) Array.Copy({var_name}Data, 0, buffer, {fmt_offset(base_offset + count_size)}, Math.Min({var_name}Data.Length, {field.max_size}));')
                    elif field.field_type in csharp_type_sizes:
                        # Primitive array
                        lines.append(f'            if ({var_name}Data != null)')
                        lines.append(f'                WireArray.Write({var_name}Data, buffer, {fmt_offset(base_offset + count_size)}, {total_data_size});')
                    else:
                        # Nested struct array - serialize each element using SerializeTo
                        lines.append(f'            if ({var_name}Data != null)')
                        lines.append(f'                for (int i = 0; i < Math.Min({var_name}Data.Length, {field.max_size}); i++)')
                        if use_offset_param:
                            lines.append(f'                    if ({var_name}Data[i] != null) {var_name}Data[i].SerializeTo(buffer, {fmt_offset(base_offset + count_size)} + i * {element_size});')
                        else:
                            lines.append(f'                    if ({var_name}Data[i] != null) {var_name}Data[i].SerializeTo(buffer, {base_offset + count_size} + i * {element_size});')
        elif type_name in csharp_type_sizes:
            # Single primitive field (not array)
            if type_name == "uint8":
                lines.append(f'            buffer[{fmt_offset(base_offset)}] = {var_name};')
            elif type_name == "int8":
                lines.append(f'            buffer[{fmt_offset(base_offset)}] = (byte){var_name};')
            elif type_name == "uint16":
                lines.append(f'            BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 2), {var_name});')
            elif type_name == "int16":
                lines.append(f'            BinaryPrimitives.WriteInt16LittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 2), {var_name});')
            elif type_name == "uint32":
                lines.append(f'            BinaryPrimitives.WriteUInt32LittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 4), {var_name});')
            elif type_name == "int32":
                lines.append(f'            BinaryPrimitives.WriteInt32LittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 4), {var_name});')
            elif type_name == "uint64":
                lines.append(f'            BinaryPrimitives.WriteUInt64LittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 8), {var_name});')
            elif type_name == "int64":
                lines.append(f'            BinaryPrimitives.WriteInt64LittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 8), {var_name});')
            elif type_name == "float":
                lines.append(f'            BinaryPrimitives.WriteSingleLittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 4), {var_name});')
            elif type_name == "double":
                lines.append(f'            BinaryPrimitives.WriteDoubleLittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 8), {var_name});')
            elif type_name == "bool":
                lines.append(f'            buffer[{fmt_offset(base_offset)}] = (byte)({var_name} ? 1 : 0);')
        elif type_name == "string":
            if field.size_option is not None:
                # Fixed string
                lines.append(f'            if ({var_name} != null) Array.Copy({var_name}, 0, buffer, {fmt_offset(base_offset)}, Math.Min({var_name}.Length, {field.size_option}));')
            elif field.max_size is not None:
                # Variable string
                length_size = 2 if field.max_size > 255 else 1
                if field.max_size > 255:
                    lines.append(f'            BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan({fmt_offset(base_offset)}, 2), {var_name}Length);')
                else:
                    lines.append(f'            buffer[{fmt_offset(base_offset)}] = {var_name}Length;')
                lines.append(f'            if ({var_name}Data != null) Array.Copy({var_name}Data, 0, buffer, {fmt_offset(base_offset + length_size)}, Math.Min({var_name}Data.Length, {field.max_size}));')
        elif field.is_enum:
            # Single enum field - enums are byte values
            lines.append(f'            buffer[{fmt_offset(base_offset)}] = (byte){var_name};')
        else:
            # Nested struct - use SerializeTo for efficiency
            if use_offset_param:
                lines.append(f'            if ({var_name} != null) {var_name}.SerializeTo(buffer, {fmt_offset(base_offset)});')
            else:
                lines.append(f'            if ({var_name} != null) {var_name}.SerializeTo(buffer, {base_offset});')

        return lines

    @staticmethod
    def generate_unpack_code(field, offset, renamed_enums=None):
        """Generate code to unpack this field from a ReadOnlySpan<byte>."""
        lines = []
        var_name = pascal_case(field.name)
        type_name = normalize_bytes_type(field.field_type)

        # IMPORTANT: Check is_array FIRST to handle arrays of primitives correctly
        if field.is_array:
            if normalize_bytes_type(field.field_type) == "string":
                if field.size_option is not None:
                    # Fixed string array
                    total_size = field.size_option * field.element_size
                    lines.append(f'            msg.{var_name} = new byte[{total_size}];')
                    lines.append(f'            data.Slice({offset}, {total_size}).CopyTo(msg.{var_name}.AsSpan());')
                elif field.max_size is not None:
                    # Variable string array — count prefix width must match the writer
                    total_size = field.max_size * field.element_size
                    count_size = 2 if field.max_size > 255 else 1
                    if count_size == 2:
                        lines.append(f'            msg.{var_name}Count = {_cs_capped(f"BinaryPrimitives.ReadUInt16LittleEndian(data.Slice({offset}, 2))", field)};')
                    else:
                        lines.append(f'            msg.{var_name}Count = {_cs_capped(f"data[{offset}]", field)};')
                    lines.append(f'            msg.{var_name}Data = new byte[{total_size}];')
                    lines.append(f'            data.Slice({offset + count_size}, {total_size}).CopyTo(msg.{var_name}Data.AsSpan());')
            else:
                element_size = field.element_size if field.element_size else csharp_type_sizes.get(field.field_type, 1)
                if field.size_option is not None:
                    # Fixed array
                    if field.is_enum:
                        lines.append(f'            msg.{var_name} = new byte[{field.size_option}];')
                        lines.append(f'            data.Slice({offset}, {field.size_option}).CopyTo(msg.{var_name}.AsSpan());')
                    elif field.field_type in csharp_type_sizes:
                        base_type = csharp_types.get(field.field_type, field.field_type)
                        total_data_size = field.size
                        lines.append(f'            msg.{var_name} = new {base_type}[{field.size_option}];')
                        lines.append(f'            WireArray.Read<{base_type}>(data.Slice({offset}, {total_data_size}), msg.{var_name}.AsSpan());')
                    else:
                        # Nested struct array
                        nested_type = field.field_type
                        element_size = field.element_size if field.element_size else (field.size // field.size_option)
                        lines.append(f'            msg.{var_name} = new {nested_type}[{field.size_option}];')
                        lines.append(f'            for (int i = 0; i < {field.size_option}; i++)')
                        lines.append(f'            {{')
                        lines.append(f'                int elemOffset = {offset} + i * {element_size};')
                        lines.append(f'                msg.{var_name}[i] = {nested_type}.Deserialize(data[elemOffset..(elemOffset + {element_size})]);')
                        lines.append(f'            }}')
                elif field.max_size is not None:
                    # Variable array
                    count_size = 2 if field.max_size > 255 else 1
                    if field.max_size > 255:
                        lines.append(f'            msg.{var_name}Count = {_cs_capped(f"BinaryPrimitives.ReadUInt16LittleEndian(data.Slice({offset}, 2))", field)};')
                    else:
                        lines.append(f'            msg.{var_name}Count = {_cs_capped(f"data[{offset}]", field)};')
                    if field.is_enum:
                        lines.append(f'            msg.{var_name}Data = new byte[{field.max_size}];')
                        lines.append(f'            data.Slice({offset + count_size}, {field.max_size}).CopyTo(msg.{var_name}Data.AsSpan());')
                    elif field.field_type in csharp_type_sizes:
                        base_type = csharp_types.get(field.field_type, field.field_type)
                        total_data_size = field.size - count_size  # subtract count bytes
                        lines.append(f'            msg.{var_name}Data = new {base_type}[{field.max_size}];')
                        lines.append(f'            WireArray.Read<{base_type}>(data.Slice({offset + count_size}, {total_data_size}), msg.{var_name}Data.AsSpan());')
                    else:
                        # Nested struct array
                        nested_type = field.field_type
                        element_size = field.element_size if field.element_size else ((field.size - count_size) // field.max_size)
                        lines.append(f'            msg.{var_name}Data = new {nested_type}[{field.max_size}];')
                        lines.append(f'            for (int i = 0; i < {field.max_size}; i++)')
                        lines.append(f'            {{')
                        lines.append(f'                int elemOffset = {offset + count_size} + i * {element_size};')
                        lines.append(f'                msg.{var_name}Data[i] = {nested_type}.Deserialize(data[elemOffset..(elemOffset + {element_size})]);')
                        lines.append(f'            }}')
        elif type_name in csharp_type_sizes:
            # Single primitive field (not array)
            if type_name == "uint8":
                lines.append(f'            msg.{var_name} = data[{offset}];')
            elif type_name == "int8":
                lines.append(f'            msg.{var_name} = (sbyte)data[{offset}];')
            elif type_name == "uint16":
                lines.append(f'            msg.{var_name} = BinaryPrimitives.ReadUInt16LittleEndian(data.Slice({offset}, 2));')
            elif type_name == "int16":
                lines.append(f'            msg.{var_name} = BinaryPrimitives.ReadInt16LittleEndian(data.Slice({offset}, 2));')
            elif type_name == "uint32":
                lines.append(f'            msg.{var_name} = BinaryPrimitives.ReadUInt32LittleEndian(data.Slice({offset}, 4));')
            elif type_name == "int32":
                lines.append(f'            msg.{var_name} = BinaryPrimitives.ReadInt32LittleEndian(data.Slice({offset}, 4));')
            elif type_name == "uint64":
                lines.append(f'            msg.{var_name} = BinaryPrimitives.ReadUInt64LittleEndian(data.Slice({offset}, 8));')
            elif type_name == "int64":
                lines.append(f'            msg.{var_name} = BinaryPrimitives.ReadInt64LittleEndian(data.Slice({offset}, 8));')
            elif type_name == "float":
                lines.append(f'            msg.{var_name} = BinaryPrimitives.ReadSingleLittleEndian(data.Slice({offset}, 4));')
            elif type_name == "double":
                lines.append(f'            msg.{var_name} = BinaryPrimitives.ReadDoubleLittleEndian(data.Slice({offset}, 8));')
            elif type_name == "bool":
                lines.append(f'            msg.{var_name} = data[{offset}] != 0;')
        elif normalize_bytes_type(field.field_type) == "string":
            if field.size_option is not None:
                # Fixed string
                lines.append(f'            msg.{var_name} = new byte[{field.size_option}];')
                lines.append(f'            data.Slice({offset}, {field.size_option}).CopyTo(msg.{var_name}.AsSpan());')
            elif field.max_size is not None:
                # Variable string
                length_size = 2 if field.max_size > 255 else 1
                if field.max_size > 255:
                    lines.append(f'            msg.{var_name}Length = {_cs_capped(f"BinaryPrimitives.ReadUInt16LittleEndian(data.Slice({offset}, 2))", field)};')
                else:
                    lines.append(f'            msg.{var_name}Length = {_cs_capped(f"data[{offset}]", field)};')
                lines.append(f'            msg.{var_name}Data = new byte[{field.max_size}];')
                lines.append(f'            data.Slice({offset + length_size}, {field.max_size}).CopyTo(msg.{var_name}Data.AsSpan());')
        elif field.is_enum:
            # Single enum field - enums are byte values, cast to enum type
            enum_type = renamed_enums.get(type_name, type_name) if renamed_enums else type_name
            lines.append(f'            msg.{var_name} = ({enum_type})data[{offset}];')
        else:
            # Nested struct
            nested_type = type_name
            struct_size = field.size
            lines.append(f'            msg.{var_name} = {nested_type}.Deserialize(data[{offset}..({offset} + {struct_size})]);')

        return lines


class MessageCSharpGen():
    @staticmethod
    def generate(msg, package=None, equality=False):
        leading_comment = msg.comments

        result = ''
        structName = msg.name
        result += format_xml_summary(
            leading_comment,
            indent='    ',
            fallback=f'Generated message {structName}.',
        )

        result += cs_schema_name_suppressions('    ', structName)
        # Add IEquatable<T> interface if equality is requested
        if equality:
            result += '    public class %s : IStructFrameMessage<%s>, IEquatable<%s>\n' % (structName, structName, structName)
        else:
            result += '    public class %s : IStructFrameMessage<%s>\n' % (structName, structName)
        result += '    {\n'

        result += '        /// <summary>Maximum serialized size in bytes.</summary>\n'
        result += '        public const int MaxSize = %d;\n' % msg.size

        # Wire-format bytes with schema [default=...] values applied to unset
        # fields (zero elsewhere). Used by Deserialize() to pad a short buffer
        # so missing trailing bytes resolve to the schema default instead of
        # always zero (wire evolution) -- see _DeserializeMaxSize below.
        has_defaults = msg.default_bytes and msg.default_bytes != b"\x00" * msg.size
        if has_defaults:
            result += f'        private static readonly byte[] DefaultBytes = new byte[] {{ {_csharp_byte_array_literal(msg.default_bytes)} }};\n'

        # Build rename map: nested enum names that collide with a property name get an 'Enum' suffix
        field_property_names = {pascal_case(f.name) for f in msg.fields.values()}
        renamed_enums = {name: f'{name}Enum' for name in msg.enums if name in field_property_names}

        # Emit nested enum definitions inside the class body
        for enum_name, enum in msg.enums.items():
            result += EnumCSharpGen.generate_nested(enum, name_override=renamed_enums.get(enum_name))
            result += '\n'

        if msg.id is not None:
            result += '        /// <summary>Message identifier.</summary>\n'
            if package and package.package_id is not None:
                combined_msg_id = (package.package_id << 8) | msg.id
                result += '        public const ushort MsgId = %d;\n' % combined_msg_id
            else:
                result += '        public const ushort MsgId = %d;\n' % msg.id
        
        # Add magic numbers for checksum
        if msg.id is not None and msg.magic_bytes:
            result += '        /// <summary>First checksum magic byte.</summary>\n'
            result += f'        public const byte Magic1 = {msg.magic_bytes[0]}; // Checksum magic (based on field types and positions)\n'
            result += '        /// <summary>Second checksum magic byte.</summary>\n'
            result += f'        public const byte Magic2 = {msg.magic_bytes[1]}; // Checksum magic (based on field types and positions)\n'
            result += '        /// <summary>Serialized size of the non-extension fields.</summary>\n'
            result += f'        public const int BaseSize = {msg.base_size}; // Non-extension portion size (== MaxSize when no extensions)\n'
        
        # Add variable message constants
        if msg.variable:
            result += '        /// <summary>Minimum serialized size in bytes.</summary>\n'
            result += f'        public const int MinSize = {msg.min_size}; // Minimum size when all variable fields are empty\n'
            result += '        /// <summary>Indicates that this message uses variable-length encoding.</summary>\n'
            result += f'        public const bool IsVariable = true; // This message uses variable-length encoding\n'
        
        result += '\n'

        # Generate field declarations
        for key, f in msg.fields.items():
            result += FieldCSharpGen.generate_field_declaration(f, renamed_enums=renamed_enums)

        # Generate oneofs - declarations for discriminator and union members
        for key, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                result += f'        /// <summary>Active field discriminator for the {oneof.name} oneof.</summary>\n'
                if oneof.discriminator_type == "msgid":
                    result += f'        public ushort {pascal_case(oneof.name)}Discriminator {{ get; set; }}\n'
                else:  # field_order
                    enum_base_name = structName
                    enum_name = EnumCSharpGen.get_discriminator_enum_name(oneof, enum_base_name)
                    result += f'        public {enum_name} {pascal_case(oneof.name)}Discriminator {{ get; set; }}\n'
            for field_name, field in oneof.fields.items():
                result += f'        // Union member: {field_name}\n'
                result += FieldCSharpGen.generate_field_declaration(field)

        # Generate Serialize() method
        result += '\n'
        result += '        /// <summary>\n'
        result += '        /// Serialize this message into a byte array\n'
        if msg.variable:
            result += '        /// For variable messages: returns variable-length encoding by default\n'
            result += '        /// Use SerializeMaxSize() for MAX_SIZE encoding (needed for minimal profiles)\n'
        result += '        /// </summary>\n'
        result += '        public byte[] Serialize()\n'
        result += '        {\n'
        # A message without fields encodes to nothing: no need to allocate (CA1825).
        new_buffer = 'Array.Empty<byte>()' if msg.size == 0 else 'new byte[MaxSize]'
        if msg.variable:
            # Variable messages return variable-length encoding by default
            result += '            return _SerializeVariable();\n'
        else:
            result += f'            byte[] buffer = {new_buffer};\n'
            result += '            SerializeTo(buffer, 0);\n'
            result += '            return buffer;\n'
        result += '        }\n'
        
        # For variable messages, add SerializeMaxSize() method
        if msg.variable:
            result += '\n'
            result += '        /// <summary>\n'
            result += '        /// Serialize this message to MAX_SIZE (for minimal profiles without length field)\n'
            result += '        /// </summary>\n'
            result += '        public byte[] SerializeMaxSize()\n'
            result += '        {\n'
            result += '            byte[] buffer = new byte[MaxSize];\n'
            result += '            SerializeTo(buffer, 0);\n'
            result += '            return buffer;\n'
            result += '        }\n'
        
        # Generate SerializeTo() method for zero-allocation serialization
        result += '\n'
        result += '        /// <summary>\n'
        result += '        /// Serialize this message into an existing buffer (zero allocation).\n'
        result += '        /// Returns the number of bytes written.\n'
        result += '        /// </summary>\n'
        if not msg.fields and not msg.oneofs:
            result += ('        [global::System.Diagnostics.CodeAnalysis.SuppressMessage("Performance", '
                       '"CA1822:Mark members as static", Justification = "Every message has an '
                       'instance SerializeTo; this one has no fields to write.")]\n')
        result += '        public int SerializeTo(byte[] buffer, int offset)\n'
        result += '        {\n'

        offset = 0
        for key, f in msg.fields.items():
            pack_lines = FieldCSharpGen.generate_pack_code(f, offset, use_offset_param=True)
            for line in pack_lines:
                result += line + '\n'
            offset += f.size

        # Generate oneof packing code
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                result += f'            // Oneof {oneof_name} discriminator\n'
                if oneof.discriminator_type == "msgid":
                    result += f'            BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan(offset + {offset}), {pascal_case(oneof_name)}Discriminator);\n'
                    offset += 2
                else:  # field_order
                    result += f'            buffer[offset + {offset}] = (byte){pascal_case(oneof_name)}Discriminator;\n'
                    offset += 1
            
            result += f'            // Oneof {oneof_name} payload (union size: {oneof.size})\n'
            if oneof.discriminator_type is not None:
                # SerializeTo writes into a caller-owned buffer, so the union
                # bytes are zeroed when no payload is written -- otherwise a
                # reused buffer would keep a previous message's variant bytes.
                result += _oneof_payload_switch(
                    oneof, oneof_name, '            ', f'offset + {offset}',
                    clear_span=f'buffer.AsSpan(offset + {offset}, {oneof.size})')
            else:
                result += _oneof_payload_declaration_order(
                    oneof, '            ', f'offset + {offset}')
            offset += oneof.size

        result += f'            return MaxSize;\n'
        result += '        }\n'

        # A variable-length oneof puts a uint16 length prefix in front of the
        # union payload that the MAX_SIZE layout does not have, so once the
        # largest variant is active the two encodings are different byte
        # layouts of the same length. The layout cannot be derived from the
        # schema or from the payload length alone -- the profile that framed
        # the payload decides it: length-bearing profiles always carry the
        # wire form, while minimal profiles (HasLength == false) carry the
        # fixed form produced by SerializeMaxSize().
        #
        # Deserialize() therefore keeps the length heuristic: a MaxSize
        # payload is read with the fixed-layout decoder, anything else with
        # the wire decoder. That is correct in the only ambiguous case
        # (MaxSize bytes) whenever the sender was a minimal profile, and it
        # keeps SerializeMaxSize() -> Deserialize() round-trips working for
        # ProfileSensor/ProfileIPC. A caller holding a length-bearing
        # profile's wire frame that happens to be exactly MaxSize bytes must
        # pass an explicit layout -- DeserializeFixed()/DeserializeVariable()
        # below -- just like the generated C struct reader does.
        #
        # Exception: a discriminator-less oneof (discriminator = none) has
        # nothing on the fixed layout telling the reader which union member
        # is active, so its MAX_SIZE read cannot populate the variant. Such
        # a message is always read with the wire decoder, matching C, C++
        # and Rust.
        wire_only_variable_oneof = any(
            o.variable and o.discriminator_type is None for o in msg.oneofs.values())

        # Generate Deserialize() static method
        result += '\n'
        result += '        /// <summary>\n'
        result += '        /// Deserialize a <c>ReadOnlySpan&lt;byte&gt;</c> into this message type.\n'
        result += '        /// This is the primary implementation - the <c>byte[]</c> and\n'
        result += '        /// <see cref="FrameMsgInfo"/> overloads delegate here.\n'
        if msg.variable and wire_only_variable_oneof:
            result += '        /// This message carries a variable-length oneof without a\n'
            result += '        /// discriminator, which only the wire encoding records - so it\n'
            result += '        /// is always read with the variable decoder, never the MAX_SIZE one.\n'
        elif msg.variable and any(o.variable for o in msg.oneofs.values()):
            result += '        /// For variable messages: auto-detects MAX_SIZE vs variable encoding.\n'
            result += '        /// This message carries a variable-length oneof, whose wire form is\n'
            result += '        /// exactly MaxSize bytes when the largest variant is active; a minimal\n'
            result += '        /// profile (no length field) sends the fixed layout at that length, so\n'
            result += '        /// the length check resolves it. A length-bearing profile frame of\n'
            result += '        /// exactly MaxSize bytes needs an explicit layout: use\n'
            result += '        /// <see cref="DeserializeVariable"/>.\n'
        elif msg.variable:
            result += '        /// For variable messages: auto-detects MAX_SIZE vs variable encoding.\n'
        result += '        /// </summary>\n'
        result += f'        public static {structName} Deserialize(ReadOnlySpan<byte> data)\n'
        result += '        {\n'

        # For variable messages, detect format based on size
        if msg.variable:
            if wire_only_variable_oneof:
                result += f'            // Discriminator-less variable oneof - only the wire encoding\n'
                result += f'            // records the active variant, so the fixed layout cannot be read.\n'
                result += f'            return _DeserializeVariable(data);\n'
            else:
                result += f'            // Variable message - detect encoding format\n'
                result += f'            if (data.Length == MaxSize)\n'
                result += '            {\n'
                result += f'                // MAX_SIZE encoding (minimal profiles)\n'
                result += f'                return _DeserializeMaxSize(data);\n'
                result += '            }\n'
                result += '            else\n'
                result += '            {\n'
                result += f'                // Variable-length encoding\n'
                result += f'                return _DeserializeVariable(data);\n'
                result += '            }\n'
            result += '        }\n'

            # Public explicit-layout decode entry points. The length heuristic
            # in Deserialize() resolves the ambiguous MaxSize case as the fixed
            # (minimal profile) layout; a caller holding a length-bearing
            # profile's wire frame of exactly MaxSize bytes uses
            # DeserializeVariable() instead.
            result += '\n'
            result += '        /// <summary>\n'
            result += '        /// Deserialize a fixed-layout (MAX_SIZE) payload, as produced by\n'
            result += '        /// <see cref="SerializeMaxSize"/> for minimal profiles (no length field).\n'
            result += '        /// </summary>\n'
            result += f'        public static {structName} DeserializeFixed(ReadOnlySpan<byte> data) => _DeserializeMaxSize(data);\n'
            result += '\n'
            result += '        /// <summary>\n'
            result += '        /// Deserialize a variable-length (wire) payload, as produced by\n'
            result += '        /// <see cref="Serialize"/> on length-bearing profiles.\n'
            result += '        /// </summary>\n'
            result += f'        public static {structName} DeserializeVariable(ReadOnlySpan<byte> data) => _DeserializeVariable(data);\n'
            
            # Add _DeserializeMaxSize for variable messages
            result += '\n'
            result += '        /// <summary>\n'
            result += '        /// Deserialize from MAX_SIZE buffer (for minimal profiles)\n'
            result += '        /// </summary>\n'
            result += f'        private static {structName} _DeserializeMaxSize(ReadOnlySpan<byte> data)\n'
            result += '        {\n'
        else:
            # Non-variable message: fill any bytes the sender omitted with the
            # schema default (wire evolution). A buffer shorter than MaxSize
            # (older sender, base fields only) leaves the missing extension
            # fields at their schema default (zero if none declared); a buffer
            # longer than MaxSize (newer sender) has its trailing extension
            # bytes ignored. Callers never need to pad or truncate the buffer
            # themselves.
            result += '            if (data.Length != MaxSize)\n'
            result += '            {\n'
            if has_defaults:
                result += '                byte[] _padded = (byte[])DefaultBytes.Clone();\n'
            else:
                result += f'                byte[] _padded = {new_buffer};\n'
            result += '                int _n = Math.Min(data.Length, MaxSize);\n'
            result += '                data.Slice(0, _n).CopyTo(_padded);\n'
            result += '                data = _padded;\n'
            result += '            }\n'

        result += f'            var msg = new {structName}();\n'

        offset = 0
        for key, f in msg.fields.items():
            unpack_lines = FieldCSharpGen.generate_unpack_code(f, offset, renamed_enums=renamed_enums)
            for line in unpack_lines:
                result += line + '\n'
            offset += f.size

        # Generate oneof unpacking code
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                result += f'            // Oneof {oneof_name} discriminator\n'
                if oneof.discriminator_type == "msgid":
                    result += f'            msg.{pascal_case(oneof_name)}Discriminator = BinaryPrimitives.ReadUInt16LittleEndian(data.Slice({offset}));\n'
                    result += f'            var {oneof_name}_discriminator = msg.{pascal_case(oneof_name)}Discriminator;\n'
                    offset += 2
                else:  # field_order
                    enum_base_name = structName
                    enum_name = EnumCSharpGen.get_discriminator_enum_name(oneof, enum_base_name)
                    result += f'            msg.{pascal_case(oneof_name)}Discriminator = ({enum_name})data[{offset}];\n'
                    result += f'            var {oneof_name}_discriminator = msg.{pascal_case(oneof_name)}Discriminator;\n'
                    offset += 1
            
            result += f'            // Oneof {oneof_name} payload (union size: {oneof.size})\n'
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    first = True
                    for field_name, field in oneof.fields.items():
                        type_name = field.field_type
                        field_var = pascal_case(field_name)
                        if first:
                            result += f'            if ({oneof_name}_discriminator == {type_name}.MsgId)\n'
                            first = False
                        else:
                            result += f'            else if ({oneof_name}_discriminator == {type_name}.MsgId)\n'
                        result += '            {\n'
                        result += f'                msg.{field_var} = {type_name}.Deserialize(data[{offset}..({offset} + {type_name}.MaxSize)]);\n'
                        result += '            }\n'
                else:  # field_order
                    enum_base_name = structName
                    enum_name = EnumCSharpGen.get_discriminator_enum_name(oneof, enum_base_name)
                    first = True
                    for idx, field_name in enumerate(oneof.field_order):
                        field = oneof.fields[field_name]
                        enum_entry = pascal_case(field_name)
                        field_var = pascal_case(field_name)
                        if first:
                            result += f'            if ({oneof_name}_discriminator == {enum_name}.{enum_entry})\n'
                            first = False
                        else:
                            result += f'            else if ({oneof_name}_discriminator == {enum_name}.{enum_entry})\n'
                        span_end = _cs_variant_span_size(field, field.size)
                        result += '            {\n'
                        result += f'                {_cs_variant_read(field, "msg." + field_var, f"data[{offset}..({offset} + {span_end})]")}\n'
                        result += '            }\n'
            offset += oneof.size

        result += '            return msg;\n'
        result += '        }\n'

        # byte[] overload - delegates to the span overload (keeps API compatibility)
        result += '\n'
        result += '        /// <summary>\n'
        result += '        /// Deserialize a byte array. Delegates to <c>Deserialize(ReadOnlySpan&lt;byte&gt;)</c>.\n'
        result += '        /// </summary>\n'
        result += f'        public static {structName} Deserialize(byte[] data) => Deserialize(data.AsSpan());\n'

        # Add FrameMsgInfo overload
        result += '\n'
        result += '        /// <summary>\n'
        result += '        /// Deserialize message from FrameMsgInfo without allocating.\n'
        result += '        /// Uses <see cref="FrameMsgInfo.GetPayloadSpan"/> to avoid the\n'
        result += '        /// heap allocation that <see cref="FrameMsgInfo.ExtractPayload"/> incurs.\n'
        result += '        /// </summary>\n'
        result += '        /// <param name="frame">Frame information from frame parser</param>\n'
        result += '        /// <returns>Deserialized message</returns>\n'
        result += f'        public static {structName} Deserialize(FrameMsgInfo frame)\n'
        result += '        {\n'
        result += '            if (frame.MsgData == null)\n'
        result += '            {\n'
        result += '                return new ' + structName + '();\n'
        result += '            }\n'
        if (msg.variable and not wire_only_variable_oneof
                and any(o.variable for o in msg.oneofs.values())):
            # Only a variable oneof makes the wire form differ from the fixed layout at
            # MaxSize bytes; without one, both layouts are identical there and a raw
            # fixed-layout payload on a length profile must keep decoding.
            # The reader records which layout the frame carries, which settles the
            # case where both layouts have the same length (wire form == MaxSize).
            result += '            if (frame.VariableEncoding == true)\n'
            result += '            {\n'
            result += '                return DeserializeVariable(frame.GetPayloadSpan());\n'
            result += '            }\n'
            result += '            if (frame.VariableEncoding == false)\n'
            result += '            {\n'
            result += '                return DeserializeFixed(frame.GetPayloadSpan());\n'
            result += '            }\n'
        result += '            return Deserialize(frame.GetPayloadSpan());\n'
        result += '        }\n'

        # Generate interface implementation methods
        result += '\n'
        if msg.id is not None:
            result += '        /// <summary>\n'
            result += '        /// Get the message ID (IStructFrameMessage)\n'
            result += '        /// </summary>\n'
            result += '        public ushort GetMsgId() => MsgId;\n'
        else:
            # Escape the struct name for use in a C# string literal
            escaped_name = structName.replace('\\', '\\\\').replace('"', '\\"')
            result += '        /// <summary>\n'
            result += '        /// Get the message ID (IStructFrameMessage)\n'
            result += '        /// Note: This message does not have a message ID defined.\n'
            result += '        /// </summary>\n'
            result += '        /// <exception cref="System.NotSupportedException">This message type does not have a message ID</exception>\n'
            result += f'        public ushort GetMsgId() => throw new global::System.NotSupportedException("{escaped_name} does not have a message ID defined");\n'
        result += '\n'
        result += '        /// <summary>\n'
        result += '        /// Get the message size (IStructFrameMessage)\n'
        result += '        /// </summary>\n'
        result += '        public int GetSize() => MaxSize;\n'
        result += '\n'
        result += '        /// <summary>\n'
        result += '        /// Get the magic numbers for checksum (IStructFrameMessage)\n'
        result += '        /// </summary>\n'
        if msg.id is not None and msg.magic_bytes:
            result += f'        public (byte Magic1, byte Magic2) GetMagicNumbers() => (Magic1, Magic2);\n'
            result += '        /// <summary>Get the serialized size of the non-extension fields.</summary>\n'
            result += f'        public int GetBaseSize() => BaseSize;\n'
        else:
            result += '        public (byte Magic1, byte Magic2) GetMagicNumbers() => (0, 0);\n'

        # Generate variable message methods if this is a variable message
        if msg.variable:
            result += MessageCSharpGen._generate_variable_methods(msg, structName, renamed_enums=renamed_enums)

        # Generate equality members if requested
        if equality:
            result += MessageCSharpGen._generate_equality_members(msg, structName)
        
        # Generate envelope methods if this is an envelope message
        if msg.is_envelope:
            result += MessageCSharpGen._generate_envelope_methods(msg, structName, package)

        if msg.id is not None:
            result += MessageCSharpGen._generate_default_helpers(msg, structName)

        result += '    }\n'

        # Generate NonExtension companion class for messages with extension fields
        if msg.id is not None and msg.base_size < msg.size:
            result += '\n'
            result += MessageCSharpGen._generate_non_extension_class(msg, structName, package)

        return result + '\n'
    
    @staticmethod
    def _generate_default_helpers(msg, structName):
        """Defaults() / Reset() / IsDefault() / Is<Field>Default() (compared by encoding)."""
        T = structName
        r = '\n        /// <summary>A new message with every field at its schema default.</summary>\n'
        r += f'        public static {T} Defaults() => new {T}();\n'
        r += '\n        /// <summary>Set every field back to its schema default.</summary>\n'
        r += '        public void Reset()\n        {\n'
        r += f'            var fresh = new {T}();\n'
        r += f'            foreach (var p in typeof({T}).GetProperties())\n'
        r += '                if (p.CanRead && p.CanWrite && p.GetIndexParameters().Length == 0)\n'
        r += '                    p.SetValue(this, p.GetValue(fresh));\n'
        r += '        }\n'
        r += '\n        /// <summary>True when the message encodes exactly like one at its schema defaults.</summary>\n'
        r += f'        public bool IsDefault() => Serialize().AsSpan().SequenceEqual(new {T}().Serialize());\n'
        for field in msg.fields.values():
            prop = pascal_case(field.name)
            if field.is_array and field.max_size is not None:
                props = [f'{prop}Count', f'{prop}Data']
            elif (not field.is_array and normalize_bytes_type(field.field_type) == 'string'
                  and field.max_size is not None):
                props = [f'{prop}Length', f'{prop}Data']
            else:
                props = [prop]
            r += f'\n        /// <summary>True when field {field.name} holds its schema default.</summary>\n'
            r += f'        public bool Is{prop}Default()\n        {{\n'
            r += f'            var probe = new {T}();\n'
            for p in props:
                r += f'            probe.{p} = {p};\n'
            r += f'            return probe.Serialize().AsSpan().SequenceEqual(new {T}().Serialize());\n'
            r += '        }\n'
        return r

    @staticmethod
    def _generate_variable_methods(msg, structName, renamed_enums=None):
        """Generate SerializedSize, _SerializeVariable, and _DeserializeVariable methods for variable messages."""
        result = '\n'
        
        # Generate SerializedSize method
        result += '        /// <summary>\n'
        result += '        /// Calculate the serialized size using variable-length encoding\n'
        result += '        /// </summary>\n'
        result += '        public int SerializedSize()\n'
        result += '        {\n'
        result += '            int size = 0;\n'
        
        for key, f in msg.fields.items():
            var_name = pascal_case(f.name)
            if f.is_array and f.max_size is not None:
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                count_bytes = 2 if f.max_size > 255 else 1
                if normalize_bytes_type(f.field_type) == "string":
                    element_size = f.element_size if f.element_size else 1
                else:
                    element_size = type_sizes.get(f.field_type, (f.size - count_bytes) // f.max_size)
                # Clamp to max_size so this stays in lockstep with _SerializeVariable,
                # which writes at most max_size elements no matter what the caller set.
                result += f'            size += {count_bytes} + (Math.Min((int){var_name}Count, {f.max_size}) * {element_size}); // {f.name}\n'
            elif normalize_bytes_type(f.field_type) == "string" and f.max_size is not None:
                length_bytes = 2 if f.max_size > 255 else 1
                result += f'            size += {length_bytes} + Math.Min((int){var_name}Length, {f.max_size}); // {f.name}\n'
            else:
                result += f'            size += {f.size}; // {f.name}\n'
        
        # Oneofs: discriminator + union payload (or length-prefix + variant size for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            oneof_pascal = pascal_case(oneof_name)
            if oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                result += f'            size += {disc_bytes}; // {oneof_name} discriminator\n'
            if oneof.variable:
                result += f'            size += 2; // {oneof_name} variable-length prefix\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    field_var = pascal_case(field_name)
                    effective_size = max(field_size, oneof.min_size_override) if oneof.min_size_override else field_size
                    result += f'            if ((int){oneof_pascal}Discriminator == {disc_val}) size += {effective_size}; // {field_name}\n'
            elif oneof.discriminator_type is not None:
                result += f'            {{\n'
                result += f'                int _{oneof_name}_tlen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'                if ((int){oneof_pascal}Discriminator == {disc_val}) _{oneof_name}_tlen = {field_size};\n'
                if oneof.min_size_override:
                    result += f'                if (_{oneof_name}_tlen < {oneof.min_size_override}) _{oneof_name}_tlen = {oneof.min_size_override};\n'
                result += f'                size += _{oneof_name}_tlen; // {oneof_name} trimmed union payload\n'
                result += f'            }}\n'
            else:
                result += f'            size += {oneof.size}; // {oneof_name} union payload\n'
        
        result += '            return size;\n'
        result += '        }\n'
        
        # Generate _SerializeVariable method (internal method)
        result += '\n'
        result += '        /// <summary>\n'
        result += '        /// Serialize message using variable-length encoding (only serializes used bytes)\n'
        result += '        /// </summary>\n'
        result += '        private byte[] _SerializeVariable()\n'
        result += '        {\n'
        result += '            int size = SerializedSize();\n'
        result += '            byte[] buffer = new byte[size];\n'
        result += '            int offset = 0;\n'
        
        for key, f in msg.fields.items():
            var_name = pascal_case(f.name)
            type_name = f.field_type
            if f.is_array and f.max_size is not None:
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                count_bytes = 2 if f.max_size > 255 else 1
                if normalize_bytes_type(type_name) == "string":
                    element_size = f.element_size if f.element_size else 1
                else:
                    element_size = type_sizes.get(type_name, (f.size - count_bytes) // f.max_size)
                # Never trust Count blindly: clamp to max_size (matching SerializedSize,
                # which sizes the buffer) and cap each copy at the backing array's own
                # length so an inconsistent object serializes short instead of throwing.
                n_var = f'_{f.name}_n'
                result += f'            // {f.name}: variable array\n'
                result += f'            int {n_var} = Math.Min((int){var_name}Count, {f.max_size});\n'
                if count_bytes == 2:
                    result += f'            BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan(offset, 2), (ushort){n_var}); offset += 2;\n'
                else:
                    result += f'            buffer[offset++] = (byte){n_var};\n'
                if normalize_bytes_type(type_name) == "string":
                    # Variable string array: flat byte[] holding element_size bytes per element
                    result += f'            if ({var_name}Data != null)\n'
                    result += f'                Array.Copy({var_name}Data, 0, buffer, offset, Math.Min({var_name}Data.Length, {n_var} * {element_size}));\n'
                    result += f'            offset += {n_var} * {element_size};\n'
                elif type_name in type_sizes:
                    result += f'            if ({var_name}Data != null)\n'
                    result += f'                WireArray.Write({var_name}Data, buffer, offset, {n_var} * {element_size});\n'
                    result += f'            offset += {n_var} * {element_size};\n'
                elif f.is_enum:
                    result += f'            if ({var_name}Data != null)\n'
                    result += f'                Array.Copy({var_name}Data, 0, buffer, offset, Math.Min({var_name}Data.Length, {n_var}));\n'
                    result += f'            offset += {n_var};\n'
                else:
                    result += f'            if ({var_name}Data != null)\n'
                    result += f'                for (int i = 0; i < Math.Min({var_name}Data.Length, {n_var}); i++)\n'
                    result += f'                    if ({var_name}Data[i] != null) {var_name}Data[i].SerializeTo(buffer, offset + i * {element_size});\n'
                    result += f'            offset += {n_var} * {element_size};\n'
            elif normalize_bytes_type(type_name) == "string" and f.max_size is not None:
                length_bytes = 2 if f.max_size > 255 else 1
                n_var = f'_{f.name}_n'
                result += f'            // {f.name}: variable string\n'
                result += f'            int {n_var} = Math.Min((int){var_name}Length, {f.max_size});\n'
                if length_bytes == 2:
                    result += f'            BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan(offset, 2), (ushort){n_var}); offset += 2;\n'
                else:
                    result += f'            buffer[offset++] = (byte){n_var};\n'
                result += f'            if ({var_name}Data != null)\n'
                result += f'                Array.Copy({var_name}Data, 0, buffer, offset, Math.Min({var_name}Data.Length, {n_var}));\n'
                result += f'            offset += {n_var};\n'
            else:
                # Fixed field - generate pack code inline
                if type_name in csharp_type_sizes:
                    if type_name == "uint8":
                        result += f'            buffer[offset++] = {var_name};\n'
                    elif type_name == "int8":
                        result += f'            buffer[offset++] = (byte){var_name};\n'
                    elif type_name == "uint16":
                        result += f'            BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan(offset, 2), {var_name}); offset += 2;\n'
                    elif type_name == "int16":
                        result += f'            BinaryPrimitives.WriteInt16LittleEndian(buffer.AsSpan(offset, 2), {var_name}); offset += 2;\n'
                    elif type_name == "uint32":
                        result += f'            BinaryPrimitives.WriteUInt32LittleEndian(buffer.AsSpan(offset, 4), {var_name}); offset += 4;\n'
                    elif type_name == "int32":
                        result += f'            BinaryPrimitives.WriteInt32LittleEndian(buffer.AsSpan(offset, 4), {var_name}); offset += 4;\n'
                    elif type_name == "uint64":
                        result += f'            BinaryPrimitives.WriteUInt64LittleEndian(buffer.AsSpan(offset, 8), {var_name}); offset += 8;\n'
                    elif type_name == "int64":
                        result += f'            BinaryPrimitives.WriteInt64LittleEndian(buffer.AsSpan(offset, 8), {var_name}); offset += 8;\n'
                    elif type_name == "float":
                        result += f'            BinaryPrimitives.WriteSingleLittleEndian(buffer.AsSpan(offset, 4), {var_name}); offset += 4;\n'
                    elif type_name == "double":
                        result += f'            BinaryPrimitives.WriteDoubleLittleEndian(buffer.AsSpan(offset, 8), {var_name}); offset += 8;\n'
                    elif type_name == "bool":
                        result += f'            buffer[offset++] = (byte)({var_name} ? 1 : 0);\n'
                elif normalize_bytes_type(type_name) == "string" and f.size_option is not None:
                    # Fixed string - copy from byte array
                    result += f'            if ({var_name} != null)\n'
                    result += f'                Array.Copy({var_name}, 0, buffer, offset, Math.Min({var_name}.Length, {f.size}));\n'
                    result += f'            offset += {f.size};\n'
                elif f.is_enum:
                    result += f'            buffer[offset++] = (byte){var_name};\n'
                else:
                    # Nested struct
                    result += f'            if ({var_name} != null) {var_name}.SerializeTo(buffer, offset);\n'
                    result += f'            offset += {f.size};\n'
        
        # Oneofs: write discriminator then union payload (or length-prefix + variant bytes for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            oneof_pascal = pascal_case(oneof_name)
            if oneof.auto_discriminator:
                result += f'            // Oneof {oneof_name} discriminator\n'
                if oneof.discriminator_type == "msgid":
                    result += f'            BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan(offset, 2), {oneof_pascal}Discriminator);\n'
                    result += f'            offset += 2;\n'
                else:  # field_order
                    result += f'            buffer[offset++] = (byte){oneof_pascal}Discriminator;\n'
            if oneof.variable:
                # The discriminator picks the variant; the length prefix and the
                # offset advance must match SerializedSize() for every value it
                # can hold, including one whose union member was left null.
                result += f'            // Oneof {oneof_name} variable-length union payload\n'
                result += f'            switch ((int){oneof_pascal}Discriminator)\n'
                result += '            {\n'
                for disc_val, field_name, field in _oneof_payload_cases(oneof):
                    field_var = pascal_case(field_name)
                    effective_size = max(field.size, oneof.min_size_override) if oneof.min_size_override else field.size
                    result += f'                case {disc_val}:  // {field_name}\n'
                    result += f'                    BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan(offset, 2), (ushort){effective_size});\n'
                    result += f'                    offset += 2;\n'
                    result += f'                    {_cs_variant_write(field, field_var, "offset")}\n'
                    result += f'                    offset += {effective_size};\n'
                    result += f'                    break;\n'
                result += '                default:\n'
                result += '                    // Unknown or NONE discriminator: write 0-length payload\n'
                result += '                    BinaryPrimitives.WriteUInt16LittleEndian(buffer.AsSpan(offset, 2), 0); offset += 2;\n'
                result += '                    break;\n'
                result += '            }\n'
            elif oneof.discriminator_type is not None:
                _trim_label = f'trimmed union (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union'
                result += f'            // Oneof {oneof_name} {_trim_label}\n'
                result += f'            {{\n'
                result += f'                int _{oneof_name}_tlen = 0;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    result += f'                if ((int){oneof_pascal}Discriminator == {disc_val}) _{oneof_name}_tlen = {field_size};\n'
                if oneof.min_size_override:
                    result += f'                if (_{oneof_name}_tlen < {oneof.min_size_override}) _{oneof_name}_tlen = {oneof.min_size_override};\n'
                # The buffer is freshly allocated (and therefore zeroed) here, so
                # an unset variant needs no explicit clear.
                result += _oneof_payload_switch(oneof, oneof_name, '                ', 'offset')
                result += f'                offset += _{oneof_name}_tlen;\n'
                result += f'            }}\n'
            else:
                result += f'            // Oneof {oneof_name} union payload\n'
                result += _oneof_payload_declaration_order(oneof, '            ', 'offset')
                result += f'            offset += {oneof.size};\n'
        
        result += '            return buffer;\n'
        result += '        }\n'
        
        # Generate _DeserializeVariable static method (internal method)
        # Keeps byte[] parameter - variable messages receive a freshly-allocated slice
        # from the span dispatch path (data.ToArray()), so no additional allocation occurs.
        result += '\n'
        result += '        /// <summary>\n'
        result += '        /// Deserialize message from variable-length encoded buffer\n'
        result += '        /// </summary>\n'
        result += f'        private static {structName} _DeserializeVariable(ReadOnlySpan<byte> data)\n'
        result += '        {\n'
        result += f'            var msg = new {structName}();\n'
        result += '            int offset = 0;\n'
        
        for key, f in msg.fields.items():
            var_name = pascal_case(f.name)
            type_name = f.field_type
            field_lines = []
            min_prefix = 0
            fixed_field = False
            if f.is_array and f.max_size is not None:
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                if normalize_bytes_type(type_name) == "string":
                    element_size = f.element_size if f.element_size else 1
                else:
                    count_size = 2 if f.max_size > 255 else 1
                    element_size = type_sizes.get(type_name, (f.size - count_size) // f.max_size)
                min_prefix = 2 if f.max_size > 255 else 1
                field_lines.append(f'// {f.name}: variable array')
                if f.max_size > 255:
                    field_lines.append(f'if (offset + 2 > data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name} count");')
                    field_lines.append(f'int _{var_name}Wire = BinaryPrimitives.ReadUInt16LittleEndian(data.Slice(offset, 2));')
                    field_lines.append(f'offset += 2;')
                    field_lines.append(f'msg.{var_name}Count = (ushort)Math.Min(_{var_name}Wire, {f.max_size});')
                else:
                    field_lines.append(f'if (offset >= data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name} count");')
                    field_lines.append(f'int _{var_name}Wire = data[offset++];')
                    field_lines.append(f'msg.{var_name}Count = (byte)Math.Min(_{var_name}Wire, {f.max_size});')
                # A count above max_size (from a sender whose schema allows more): keep the
                # first max_size elements and skip the rest, so later fields still line up.
                field_lines.append(f'int _{var_name}End = offset + _{var_name}Wire * {element_size};')
                field_lines.append(f'if (_{var_name}End > data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name} array");')
                if normalize_bytes_type(type_name) == "string":
                    # Variable string array: a flat byte[] of max_size * element_size,
                    # carrying Count elements of element_size bytes each.
                    total_size = f.max_size * element_size
                    field_lines.append(f'msg.{var_name}Data = new byte[{total_size}];')
                    field_lines.append(f'if (offset + msg.{var_name}Count * {element_size} > data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name} array");')
                    field_lines.append(f'data.Slice(offset, msg.{var_name}Count * {element_size}).CopyTo(msg.{var_name}Data.AsSpan());')
                elif type_name in type_sizes:
                    base_type = csharp_types.get(type_name, type_name)
                    field_lines.append(f'msg.{var_name}Data = new {base_type}[{f.max_size}];')
                    field_lines.append(f'if (offset + msg.{var_name}Count * {element_size} > data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name} array");')
                    field_lines.append(f'WireArray.Read<{base_type}>(data.Slice(offset, msg.{var_name}Count * {element_size}), msg.{var_name}Data.AsSpan());')
                elif f.is_enum:
                    field_lines.append(f'msg.{var_name}Data = new byte[{f.max_size}];')
                    field_lines.append(f'if (offset + msg.{var_name}Count > data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name} array");')
                    field_lines.append(f'data.Slice(offset, msg.{var_name}Count).CopyTo(msg.{var_name}Data.AsSpan());')
                else:
                    nested_type = type_name
                    field_lines.append(f'msg.{var_name}Data = new {nested_type}[{f.max_size}];')
                    field_lines.append(f'if (offset + msg.{var_name}Count * {element_size} > data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name} array");')
                    field_lines.append(f'for (int i = 0; i < msg.{var_name}Count; i++)')
                    field_lines.append(f'    msg.{var_name}Data[i] = {nested_type}.Deserialize(data[(offset + i * {element_size})..(offset + (i + 1) * {element_size})]);')
                field_lines.append(f'offset = _{var_name}End;')
            elif normalize_bytes_type(type_name) == "string" and f.max_size is not None:
                min_prefix = 2 if f.max_size > 255 else 1
                field_lines.append(f'// {f.name}: variable string')
                if f.max_size > 255:
                    field_lines.append(f'if (offset + 2 > data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name} length");')
                    field_lines.append(f'int _{var_name}Wire = BinaryPrimitives.ReadUInt16LittleEndian(data.Slice(offset, 2));')
                    field_lines.append(f'offset += 2;')
                    field_lines.append(f'msg.{var_name}Length = (ushort)Math.Min(_{var_name}Wire, {f.max_size});')
                else:
                    field_lines.append(f'if (offset >= data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name} length");')
                    field_lines.append(f'int _{var_name}Wire = data[offset++];')
                    field_lines.append(f'msg.{var_name}Length = (byte)Math.Min(_{var_name}Wire, {f.max_size});')
                # A length above max_size: keep max_size bytes and skip the rest.
                field_lines.append(f'msg.{var_name}Data = new byte[{f.max_size}];')
                field_lines.append(f'if (offset + _{var_name}Wire > data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name}");')
                field_lines.append(f'data.Slice(offset, msg.{var_name}Length).CopyTo(msg.{var_name}Data.AsSpan());')
                field_lines.append(f'offset += _{var_name}Wire;')
            else:
                # Fixed field. Every branch below reads exactly min_prefix bytes, so a
                # single guard in front of them covers the whole branch (added after the
                # chain, once min_prefix is known).
                fixed_field = True
                if type_name in csharp_type_sizes:
                    min_prefix = csharp_type_sizes[type_name]
                    if type_name == "uint8":
                        field_lines.append(f'msg.{var_name} = data[offset++];')
                    elif type_name == "int8":
                        field_lines.append(f'msg.{var_name} = (sbyte)data[offset++];')
                    elif type_name == "uint16":
                        field_lines.append(f'msg.{var_name} = BinaryPrimitives.ReadUInt16LittleEndian(data.Slice(offset, 2)); offset += 2;')
                    elif type_name == "int16":
                        field_lines.append(f'msg.{var_name} = BinaryPrimitives.ReadInt16LittleEndian(data.Slice(offset, 2)); offset += 2;')
                    elif type_name == "uint32":
                        field_lines.append(f'msg.{var_name} = BinaryPrimitives.ReadUInt32LittleEndian(data.Slice(offset, 4)); offset += 4;')
                    elif type_name == "int32":
                        field_lines.append(f'msg.{var_name} = BinaryPrimitives.ReadInt32LittleEndian(data.Slice(offset, 4)); offset += 4;')
                    elif type_name == "uint64":
                        field_lines.append(f'msg.{var_name} = BinaryPrimitives.ReadUInt64LittleEndian(data.Slice(offset, 8)); offset += 8;')
                    elif type_name == "int64":
                        field_lines.append(f'msg.{var_name} = BinaryPrimitives.ReadInt64LittleEndian(data.Slice(offset, 8)); offset += 8;')
                    elif type_name == "float":
                        field_lines.append(f'msg.{var_name} = BinaryPrimitives.ReadSingleLittleEndian(data.Slice(offset, 4)); offset += 4;')
                    elif type_name == "double":
                        field_lines.append(f'msg.{var_name} = BinaryPrimitives.ReadDoubleLittleEndian(data.Slice(offset, 8)); offset += 8;')
                    elif type_name == "bool":
                        field_lines.append(f'msg.{var_name} = data[offset++] != 0;')
                elif normalize_bytes_type(type_name) == "string" and f.size_option is not None:
                    # Fixed string - copy into byte array
                    min_prefix = f.size
                    field_lines.append(f'msg.{var_name} = new byte[{f.size}];')
                    field_lines.append(f'data.Slice(offset, {f.size}).CopyTo(msg.{var_name}.AsSpan());')
                    field_lines.append(f'offset += {f.size};')
                elif f.is_enum:
                    min_prefix = 1
                    enum_type = renamed_enums.get(type_name, type_name) if renamed_enums else type_name
                    field_lines.append(f'msg.{var_name} = ({enum_type})data[offset++];')
                else:
                    nested_type = type_name
                    min_prefix = f.size
                    field_lines.append(f'msg.{var_name} = {nested_type}.Deserialize(data[offset..(offset + {nested_type}.MaxSize)]); offset += {nested_type}.MaxSize;')

            if fixed_field and min_prefix and not getattr(f, 'is_extension', False):
                # Non-extension fixed field: a short buffer is malformed input, not wire
                # evolution, so fail with the same typed error the variable branches use
                # instead of an ArgumentOutOfRangeException from Slice.
                field_lines.insert(0, f'if (offset + {min_prefix} > data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {f.name}");')

            if getattr(f, 'is_extension', False):
                # Extension field: older senders may omit it entirely. Only attempt
                # the read if enough bytes remain; otherwise leave it at its default
                # (wire evolution, no caller padding needed).
                result += f'            // {f.name}: extension field, tolerate a short buffer\n'
                result += f'            if (offset + {min_prefix} <= data.Length)\n'
                result += '            {\n'
                for line in field_lines:
                    result += f'                {line}\n'
                result += '            }\n'
            else:
                for line in field_lines:
                    result += f'            {line}\n'
        
        # Oneofs: read discriminator then union payload (or length-prefix + variant bytes for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            oneof_pascal = pascal_case(oneof_name)
            if oneof.auto_discriminator:
                result += f'            // Oneof {oneof_name} discriminator\n'
                if oneof.discriminator_type == "msgid":
                    result += f'            if (offset + 2 > data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {oneof_name} discriminator");\n'
                    result += f'            msg.{oneof_pascal}Discriminator = BinaryPrimitives.ReadUInt16LittleEndian(data.Slice(offset, 2));\n'
                    result += f'            var {oneof_name}_discriminator = msg.{oneof_pascal}Discriminator;\n'
                    result += f'            offset += 2;\n'
                else:  # field_order
                    enum_name = EnumCSharpGen.get_discriminator_enum_name(oneof, structName)
                    result += f'            if (offset >= data.Length) throw new global::System.IO.InvalidDataException("Truncated data reading {oneof_name} discriminator");\n'
                    result += f'            msg.{oneof_pascal}Discriminator = ({enum_name})data[offset++];\n'
                    result += f'            var {oneof_name}_discriminator = msg.{oneof_pascal}Discriminator;\n'
            if oneof.variable:
                result += f'            // Oneof {oneof_name} variable-length union payload\n'
                result += f'            if (offset + 2 > data.Length) return msg;\n'
                result += f'            int _{oneof_name}_len = BinaryPrimitives.ReadUInt16LittleEndian(data.Slice(offset, 2));\n'
                result += f'            offset += 2;\n'
                result += f'            if (offset + _{oneof_name}_len > data.Length) return msg;\n'
                for disc_val, field_name, field_size in oneof.variant_info:
                    field = oneof.fields[field_name]
                    field_var = pascal_case(field_name)
                    result += f'            if ((int){oneof_name}_discriminator == {disc_val} && _{oneof_name}_len >= {field_size})\n'
                    result += f'                {_cs_variant_read(field, "msg." + field_var, f"data[offset..(offset + {field_size})]")}\n'
                result += f'            offset += _{oneof_name}_len;  // Always skip full payload\n'
            elif oneof.discriminator_type is not None:
                _min_sz = oneof.min_size_override or 0
                _trim_label = f'trimmed union read (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union read'
                result += f'            // Oneof {oneof_name} {_trim_label}\n'
                result += f'            {{\n'
                _trailing = oneof_name == list(msg.oneofs.keys())[-1]
                result += f'                int _{oneof_name}_avail = data.Length - offset;\n'
                for _i, (disc_val, field_name, field_size) in enumerate(oneof.variant_info):
                    field = oneof.fields[field_name]
                    field_var = pascal_case(field_name)
                    _kw = 'if' if _i == 0 else 'else if'
                    result += f'                {_kw} ((int)msg.{oneof_pascal}Discriminator == {disc_val})\n'
                    result += '                {\n'
                    result += f'                    if (_{oneof_name}_avail < {oneof.variant_min_wire(_i)}) throw new global::System.IO.InvalidDataException("Truncated data reading {oneof_name} payload");\n'
                    _span = f'data.Slice(offset, Math.Min(_{oneof_name}_avail, {_cs_variant_span_size(field, field_size)}))'
                    result += f'                    {_cs_variant_read(field, "msg." + field_var, _span)}\n'
                    if _trailing:
                        result += f'                    offset += _{oneof_name}_avail;\n'
                    else:
                        result += f'                    offset += Math.Min(_{oneof_name}_avail, {oneof.variant_max_wire(_i)});\n'
                    result += '                }\n'
                result += '                else\n'
                result += '                {\n'
                if _min_sz:
                    result += f'                    if (_{oneof_name}_avail < {_min_sz}) throw new global::System.IO.InvalidDataException("Truncated data reading {oneof_name} payload");\n'
                result += f'                    offset += {"_" + oneof_name + "_avail" if _trailing else _min_sz};\n'
                result += '                }\n'
                result += f'            }}\n'
            else:
                result += f'            // Oneof {oneof_name} union payload ({oneof.size} bytes)\n'
                if oneof.auto_discriminator:
                    if oneof.discriminator_type == "msgid":
                        first = True
                        for field_name, field in oneof.fields.items():
                            type_name = field.field_type
                            field_var = pascal_case(field_name)
                            if first:
                                result += f'            if ({oneof_name}_discriminator == {type_name}.MsgId)\n'
                                first = False
                            else:
                                result += f'            else if ({oneof_name}_discriminator == {type_name}.MsgId)\n'
                            result += '            {\n'
                            result += f'                msg.{field_var} = {type_name}.Deserialize(data[offset..(offset + {type_name}.MaxSize)]);\n'
                            result += '            }\n'
                    else:  # field_order
                        enum_name = EnumCSharpGen.get_discriminator_enum_name(oneof, structName)
                        first = True
                        for idx, field_name in enumerate(oneof.field_order):
                            field = oneof.fields[field_name]
                            type_name = field.field_type
                            enum_entry = pascal_case(field_name)
                            field_var = pascal_case(field_name)
                            if first:
                                result += f'            if ({oneof_name}_discriminator == {enum_name}.{enum_entry})\n'
                                first = False
                            else:
                                result += f'            else if ({oneof_name}_discriminator == {enum_name}.{enum_entry})\n'
                            span_end = _cs_variant_span_size(field, field.size)
                            result += '            {\n'
                            result += f'                {_cs_variant_read(field, "msg." + field_var, f"data[offset..(offset + {span_end})]")}\n'
                            result += '            }\n'
                result += f'            offset += {oneof.size};\n'
        
        result += '            return msg;\n'
        result += '        }\n'
        
        return result
    
    @staticmethod
    def _generate_non_extension_class(msg, structName, package):
        """Generate a NonExtension companion class for messages with extension fields.

        The companion class serializes only the base (non-extension) portion of
        the message wire format.  It is marked [Obsolete] because it exists only
        to communicate with older firmware that does not understand extensions;
        once all devices are upgraded this class should be removed.
        """
        non_ext_name = f'{structName}NonExtension'
        base_size = msg.base_size

        r = ''
        r += '    /// <summary>\n'
        r += f'    /// Deprecated companion of <see cref="{structName}"/> that omits extension fields.\n'
        r += '    /// Use this only when communicating with older firmware that does not understand\n'
        r += '    /// the extension fields.  Once all devices have been upgraded, switch back to\n'
        r += f'    /// <see cref="{structName}"/> and remove usages of this class.\n'
        r += '    /// </summary>\n'
        r += '    [Obsolete("Use ' + structName + ' for extension-aware devices. ' + non_ext_name + ' is a transitional helper for legacy firmware only.")]\n'
        r += f'    public class {non_ext_name} : IStructFrameMessage\n'
        r += '    {\n'
        r += '        /// <summary>Maximum serialized size of the base fields.</summary>\n'
        r += f'        public const int MaxSize = {structName}.BaseSize;\n'
        r += '        /// <summary>Message identifier.</summary>\n'
        r += f'        public const ushort MsgId = {structName}.MsgId;\n'
        r += '        /// <summary>First checksum magic byte.</summary>\n'
        r += f'        public const byte Magic1 = {structName}.Magic1;\n'
        r += '        /// <summary>Second checksum magic byte.</summary>\n'
        r += f'        public const byte Magic2 = {structName}.Magic2;\n'
        r += '\n'
        r += f'        private readonly {structName} _inner;\n'
        r += '\n'
        r += f'        /// <summary>Wrap a full {structName} for base-field serialization.</summary>\n'
        r += f'        /// <param name="inner">The full {structName} whose base fields will be sent.</param>\n'
        r += f'        public {non_ext_name}({structName} inner)\n'
        r += '        {\n'
        r += '            _inner = inner ?? throw new ArgumentNullException(nameof(inner));\n'
        r += '        }\n'
        r += '\n'
        r += '        /// <summary>Serialize only the base (non-extension) fields.</summary>\n'
        r += '        public byte[] Serialize()\n'
        r += '        {\n'
        r += f'            byte[] full = new byte[{structName}.MaxSize];\n'
        r += '            _inner.SerializeTo(full, 0);\n'
        r += f'            byte[] baseOnly = new byte[{base_size}];\n'
        r += f'            Array.Copy(full, baseOnly, {base_size});\n'
        r += '            return baseOnly;\n'
        r += '        }\n'
        r += '\n'
        r += '        /// <summary>Get the message ID.</summary>\n'
        r += '        public ushort GetMsgId() => MsgId;\n'
        r += '        /// <summary>Get the serialized size.</summary>\n'
        r += '        public int GetSize() => MaxSize;\n'
        r += '        /// <summary>Get the checksum magic numbers.</summary>\n'
        r += '        public (byte Magic1, byte Magic2) GetMagicNumbers() => (Magic1, Magic2);\n'
        r += '    }\n'
        return r

    @staticmethod
    def _generate_equality_members(msg, structName):
        """Generate Equals, GetHashCode, and equality operators."""
        result = '\n'
        
        # Generate Equals method
        result += '        /// <summary>\n'
        result += '        /// Compare this message with another for equality\n'
        result += '        /// </summary>\n'
        result += f'        public bool Equals({structName}? other)\n'
        result += '        {\n'
        result += '            if (other is null) return false;\n'
        result += '            if (ReferenceEquals(this, other)) return true;\n'
        
        comparisons = []
        for key, f in msg.fields.items():
            field_name = pascal_case(f.name)
            
            # Handle arrays
            if f.is_array:
                if f.size_option is not None:
                    # Fixed array - use SequenceEqual
                    comparisons.append(f'{field_name}.SequenceEqual(other.{field_name})')
                elif f.max_size is not None:
                    # Variable array: compare only the live elements (not the full backing array)
                    comparisons.append(f'{field_name}Count == other.{field_name}Count')
                    comparisons.append(f'{field_name}Data.AsSpan(0, {field_name}Count).SequenceEqual(other.{field_name}Data.AsSpan(0, other.{field_name}Count))')

            # Handle strings and bytes (same storage: fixed byte[] or Length + Data)
            elif normalize_bytes_type(f.field_type) == "string":
                if f.size_option is not None:
                    # Fixed string - use SequenceEqual
                    comparisons.append(f'{field_name}.SequenceEqual(other.{field_name})')
                elif f.max_size is not None:
                    # Variable string: compare only the live bytes
                    comparisons.append(f'{field_name}Length == other.{field_name}Length')
                    comparisons.append(f'{field_name}Data.AsSpan(0, {field_name}Length).SequenceEqual(other.{field_name}Data.AsSpan(0, other.{field_name}Length))')
            
            # Handle enums (value types)
            elif f.is_enum:
                comparisons.append(f'{field_name} == other.{field_name}')
            
            # Handle nested messages
            elif f.field_type not in csharp_types:
                comparisons.append(f'({field_name}?.Equals(other.{field_name}) ?? other.{field_name} is null)')
            
            # Handle primitives
            else:
                comparisons.append(f'{field_name} == other.{field_name}')
        
        # Add oneof fields
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                comparisons.append(f'{pascal_case(oneof_name)}Discriminator == other.{pascal_case(oneof_name)}Discriminator')
            for field_name, field in oneof.fields.items():
                field_var = pascal_case(field_name)
                kind = _cs_variant_kind(field)
                if kind == "message":
                    comparisons.append(f'({field_var}?.Equals(other.{field_var}) ?? other.{field_var} is null)')
                elif kind == "fixed_bytes":
                    comparisons.append(f'{field_var}.AsSpan().SequenceEqual(other.{field_var}.AsSpan())')
                else:
                    comparisons.append(f'{field_var} == other.{field_var}')
        
        if comparisons:
            result += '            return ' + ' &&\n                   '.join(comparisons) + ';\n'
        else:
            result += '            return true;\n'
        
        result += '        }\n\n'
        
        # Generate override Equals(object)
        result += '        /// <summary>\n'
        result += '        /// Compare this message with an object for equality\n'
        result += '        /// </summary>\n'
        result += '        public override bool Equals(object? obj)\n'
        result += '        {\n'
        result += f'            return obj is {structName} other && Equals(other);\n'
        result += '        }\n\n'
        
        # Generate GetHashCode
        result += '        /// <summary>\n'
        result += '        /// Get hash code for this message\n'
        result += '        /// </summary>\n'
        result += '        public override int GetHashCode()\n'
        result += '        {\n'
        result += '            var hash = new HashCode();\n'
        for key, f in msg.fields.items():
            field_name = pascal_case(f.name)
            if f.is_array:
                if f.size_option is not None:
                    # Fixed array
                    result += f'            foreach (var b in {field_name}) hash.Add(b);\n'
                elif f.max_size is not None:
                    # Variable array: hash only the live elements
                    result += f'            hash.Add({field_name}Count);\n'
                    result += f'            foreach (var b in {field_name}Data.AsSpan(0, {field_name}Count)) hash.Add(b);\n'
            elif normalize_bytes_type(f.field_type) == "string":
                if f.size_option is not None:
                    # Fixed string
                    result += f'            foreach (var b in {field_name}) hash.Add(b);\n'
                elif f.max_size is not None:
                    # Variable string: hash only the live bytes
                    result += f'            hash.Add({field_name}Length);\n'
                    result += f'            foreach (var b in {field_name}Data.AsSpan(0, {field_name}Length)) hash.Add(b);\n'
            else:
                result += f'            hash.Add({field_name});\n'
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                result += f'            hash.Add({pascal_case(oneof_name)}Discriminator);\n'
            for field_name, field in oneof.fields.items():
                if _cs_variant_kind(field) == "fixed_bytes":
                    result += f'            foreach (var b in {pascal_case(field_name)}.AsSpan()) hash.Add(b);\n'
                else:
                    result += f'            hash.Add({pascal_case(field_name)});\n'
        result += '            return hash.ToHashCode();\n'
        result += '        }\n\n'
        
        # Generate equality operators
        result += '        /// <summary>\n'
        result += '        /// Equality operator\n'
        result += '        /// </summary>\n'
        result += f'        public static bool operator ==({structName}? left, {structName}? right)\n'
        result += '        {\n'
        result += '            if (left is null) return right is null;\n'
        result += '            return left.Equals(right);\n'
        result += '        }\n\n'
        
        result += '        /// <summary>\n'
        result += '        /// Inequality operator\n'
        result += '        /// </summary>\n'
        result += f'        public static bool operator !=({structName}? left, {structName}? right)\n'
        result += '        {\n'
        result += '            return !(left == right);\n'
        result += '        }\n'
        
        return result
    
    @staticmethod
    def _generate_envelope_methods(msg, structName, package):
        """Generate envelope-specific helper methods for wrapping inner messages."""
        result = '\n'
        
        # Get the single oneof (validation ensures exactly one exists)
        oneof_name = list(msg.oneofs.keys())[0]
        oneof = msg.oneofs[oneof_name]
        
        # Get enum name for field_order discriminators
        enum_name = None
        if oneof.auto_discriminator and oneof.discriminator_type == "field_order":
            enum_base_name = structName
            enum_name = EnumCSharpGen.get_discriminator_enum_name(oneof, enum_base_name)
        
        result += '        // ========================================\n'
        result += '        // Envelope message helper methods\n'
        result += '        // ========================================\n'
        
        # Generate Wrap static method for each payload type
        for idx, (field_name, field) in enumerate(oneof.fields.items()):
            # Get the payload type name
            payload_type = field.field_type
            
            # Generate parameter list for envelope fields (non-oneof fields)
            field_params = []
            for f_name, f in msg.fields.items():
                csharp_type = csharp_types.get(f.field_type)
                if csharp_type is None:
                    csharp_type = f.field_type
                if f.is_array or normalize_bytes_type(f.field_type) == "string":
                    # Arrays and strings are complex types
                    continue  # Skip for simplicity, user can set these after wrap
                field_params.append(f'{csharp_type} {f.name}')
            
            # Build parameter list: payload first, then envelope fields
            all_params_list = [f'{payload_type} payload'] + field_params
            
            result += '\n'
            result += '        /// <summary>\n'
            result += f'        /// Create a {structName} envelope wrapping a {payload_type} payload.\n'
            result += '        /// </summary>\n'
            result += f'        /// <param name="payload">The {payload_type} message to wrap</param>\n'
            for f_name, f in msg.fields.items():
                if f.is_array or normalize_bytes_type(f.field_type) == "string":
                    continue
                result += f'        /// <param name="{f.name}">Envelope field value</param>\n'
            result += f'        /// <returns>A fully initialized {structName} envelope</returns>\n'
            # The envelope fields' parameters are named as the schema names the fields.
            result += cs_schema_name_suppressions(
                '        ', inner_names=[p.split()[-1] for p in field_params])
            result += f'        public static {structName} Wrap({", ".join(all_params_list)})\n'
            result += '        {\n'
            result += f'            var envelope = new {structName}();\n'
            
            # Initialize envelope fields
            for f_name, f in msg.fields.items():
                if f.is_array or normalize_bytes_type(f.field_type) == "string":
                    continue
                result += f'            envelope.{pascal_case(f.name)} = {f.name};\n'
            
            # Set the discriminator to the payload's message ID or field order
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'            envelope.{pascal_case(oneof_name)}Discriminator = {payload_type}.MsgId;\n'
                else:  # field_order
                    enum_entry = pascal_case(field_name)
                    result += f'            envelope.{pascal_case(oneof_name)}Discriminator = {enum_name}.{enum_entry};\n'
            
            # Serialize payload and copy to the oneof field
            result += f'            envelope.{pascal_case(field_name)} = payload;\n'
            result += '            return envelope;\n'
            result += '        }\n'
        
        # Generate helper to get the active payload type
        if oneof.auto_discriminator:
            result += '\n'
            result += '        /// <summary>\n'
            result += f'        /// Get the discriminator value of the wrapped payload.\n'
            result += '        /// </summary>\n'
            if oneof.discriminator_type == "msgid":
                result += f'        /// <returns>The message ID of the payload in the {oneof_name} union</returns>\n'
                result += '        public ushort GetPayloadMessageId()\n'
            else:  # field_order
                result += f'        /// <returns>The field discriminator of the payload in the {oneof_name} union</returns>\n'
                result += f'        public {enum_name} GetPayloadFieldDiscriminator()\n'
            result += '        {\n'
            result += f'            return {pascal_case(oneof_name)}Discriminator;\n'
            result += '        }\n'
        
        return result


class FileCSharpGen():
    @staticmethod
    def _file_header(package, equality=False, needs_collections=False, include_timestamp=False, file_docs=False):
        """Generate the standard file header (auto-gen comment, usings, namespace open).

        ``file_docs`` adds the package's file-level docs (comments before the
        ``package`` statement); only the aggregation file carries them.
        """
        result = '// Automatically generated struct frame code for C#\n'
        result += '// Generated by struct-frame %s.\n\n' % version
        if file_docs:
            result += format_file_docs(package, '// ')
        result += '#nullable enable\n\n'
        result += 'using System;\n'
        if needs_collections:
            result += 'using System.Collections.Generic;\n'
        if equality:
            result += 'using System.Linq;\n'
        result += 'using System.Buffers.Binary;\n'
        result += 'using System.Runtime.InteropServices;\n'
        result += 'using StructFrame;\n'

        # Collect referenced packages for using directives
        referenced_packages = set()
        for key, msg in package.messages.items():
            for field_name, field in msg.fields.items():
                if field.type_package and field.type_package != package.name:
                    referenced_packages.add(field.type_package)

        if referenced_packages:
            for ref_pkg in sorted(referenced_packages):
                result += f'using StructFrame.{pascal_case(ref_pkg)};\n'

        result += '\n'
        namespace_name = pascal_case(package.name)
        result += 'namespace StructFrame.%s\n' % namespace_name
        result += '{\n'
        return result

    @staticmethod
    def _file_footer():
        return '}\n'

    @staticmethod
    def generate_per_file(package, equality=False):
        """Generate one file per enum/message/utility class.
        
        Returns a dict of {relative_filename: content_string} where
        filenames are relative to the package folder (e.g. 'BasicTypesMessage.cs').
        """
        files = {}

        def header(needs_collections=False):
            return FileCSharpGen._file_header(package, equality=equality, needs_collections=needs_collections)

        footer = FileCSharpGen._file_footer()

        # PackageInfo (if package_id is set)
        if package.package_id is not None:
            content = header()
            content += f'    // Package ID for extended message IDs\n'
            content += '    /// <summary>Package metadata for extended message IDs.</summary>\n'
            content += f'    public static class PackageInfo\n'
            content += f'    {{\n'
            content += '        /// <summary>Package identifier.</summary>\n'
            content += f'        public const byte PackageId = {package.package_id};\n'
            content += f'    }}\n'
            content += footer
            files['PackageInfo.cs'] = content

        consts = _lit.package_consts(package)
        if consts:
            content = header()
            content += '    /// <summary>Constants declared in the schema.</summary>\n'
            content += cs_schema_name_suppressions(
                '    ', inner_names=[_lit.const_name(c) for c in consts])
            content += '    public static class Constants\n'
            content += '    {\n'
            for const in consts:
                lines = _lit.doc_lines(const.comments) or [const.name]
                content += '        /// <summary>' + ' '.join(lines).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;') + '</summary>\n'
                ctype = _lit.cs_type(const.const_type)
                value = _lit.cs_scalar(const.const_type, const.value, const=True)
                content += f'        public const {ctype} {_lit.const_name(const)} = {value};\n'
            content += '    }\n'
            content += footer
            files['Constants.cs'] = content

        # One file per enum (in Enums/ subfolder)
        if package.enums:
            for key, enum in package.enums.items():
                content = header()
                content += EnumCSharpGen.generate(enum)
                content += footer
                files[os.path.join('Enums', f'{enum.name}.cs')] = content

        # One file per discriminator enum
        for key, msg in package.messages.items():
            struct_name = msg.name
            enum_base_name = struct_name
            for oneof_name, oneof in msg.oneofs.items():
                if oneof.auto_discriminator and oneof.discriminator_type == 'field_order':
                    enum_name = EnumCSharpGen.get_discriminator_enum_name(oneof, enum_base_name)
                    content = header()
                    content += EnumCSharpGen.generate_discriminator_enum(oneof, enum_base_name)
                    content += footer
                    files[os.path.join('Enums', f'{enum_name}.cs')] = content

        # One file per message (in Messages/ subfolder)
        if package.messages:
            for key, msg in package.sortedMessages().items():
                content = header()
                content += MessageCSharpGen.generate(msg, package, equality)
                content += footer
                # Strip the package prefix from the class name for the filename
                files[os.path.join('Messages', f'{msg.name}.cs')] = content

        # MessageDefinitions in its own file (includes timestamp since it's the single aggregation file)
        if package.messages or format_file_docs(package):
            content = FileCSharpGen._file_header(package, equality=equality, needs_collections=True, include_timestamp=True, file_docs=True)
            content += FileCSharpGen._generate_message_definitions(package)
            content += footer
            files['MessageDefinitions.cs'] = content

        return files

    @staticmethod
    def _generate_message_definitions(package):
        """Generate the MessageDefinitions static class content."""
        result = ''
        result += '    /// <summary>\n'
        result += '    /// Message registry and utilities for automatic message lookup and deserialization.\n'
        result += '    /// </summary>\n'
        result += '    public static class MessageDefinitions\n'
        result += '    {\n'

        # Zero-copy span deserializer delegate (ReadOnlySpan cannot be a Func<> type argument).
        result += '        /// <summary>\n'
        result += '        /// Zero-copy deserializer over a payload span (avoids the byte[] allocation\n'
        result += '        /// that the byte[]-based <see cref="MessageEntry.Deserializer"/> incurs).\n'
        result += '        /// </summary>\n'
        result += '        public delegate IStructFrameMessage? SpanDeserializerFn(ReadOnlySpan<byte> payload);\n\n'

        # Generate MessageEntry record for the registry
        result += '        /// <summary>\n'
        result += '        /// Information about a registered message type.\n'
        result += '        /// </summary>\n'
        result += '        public record MessageEntry(\n'
        result += '            ushort Id,\n'
        result += '            string Name,\n'
        result += '            Type PayloadType,\n'
        result += '            Func<byte[], IStructFrameMessage?> Deserializer,\n'
        result += '            SpanDeserializerFn SpanDeserializer,\n'
        result += '            int MaxSize,\n'
        result += '            byte Magic1,\n'
        result += '            byte Magic2\n'
        result += '        );\n\n'

        # Generate the static registry
        result += '        /// <summary>\n'
        result += '        /// Static registry of all message types.\n'
        result += '        /// </summary>\n'
        result += '        private static readonly Dictionary<ushort, MessageEntry> _registryById = new()\n'
        result += '        {\n'

        for key, msg in package.sortedMessages().items():
            if msg.id is not None:
                structName = msg.name
                magic1 = '0'
                magic2 = '0'
                if msg.magic_bytes:
                    magic1 = f'{structName}.Magic1'
                    magic2 = f'{structName}.Magic2'
                if package.package_id is not None:
                    combined_msg_id = (package.package_id << 8) | msg.id
                    result += f'            {{ {combined_msg_id}, new MessageEntry({combined_msg_id}, "{msg.name}", typeof({structName}), data => {structName}.Deserialize(data), (ReadOnlySpan<byte> p) => {structName}.Deserialize(p), {structName}.MaxSize, {magic1}, {magic2}) }},\n'
                else:
                    result += f'            {{ {structName}.MsgId, new MessageEntry({structName}.MsgId, "{msg.name}", typeof({structName}), data => {structName}.Deserialize(data), (ReadOnlySpan<byte> p) => {structName}.Deserialize(p), {structName}.MaxSize, {magic1}, {magic2}) }},\n'

        result += '        };\n\n'

        # Generate name lookup dictionary
        result += '        /// <summary>\n'
        result += '        /// Static registry for name-based lookup.\n'
        result += '        /// </summary>\n'
        result += '        private static readonly Dictionary<string, MessageEntry> _registryByName = new(StringComparer.OrdinalIgnoreCase)\n'
        result += '        {\n'

        for key, msg in package.sortedMessages().items():
            if msg.id is not None:
                structName = msg.name
                if package.package_id is not None:
                    combined_msg_id = (package.package_id << 8) | msg.id
                    result += f'            {{ "{msg.name}", _registryById[{combined_msg_id}] }},\n'
                else:
                    result += f'            {{ "{msg.name}", _registryById[{structName}.MsgId] }},\n'

        result += '        };\n\n'

        # Generate type lookup dictionary
        result += '        /// <summary>\n'
        result += '        /// Static registry for type-based lookup (O(1) generic deserialization).\n'
        result += '        /// </summary>\n'
        result += '        private static readonly Dictionary<Type, MessageEntry> _registryByType = new()\n'
        result += '        {\n'

        for key, msg in package.sortedMessages().items():
            if msg.id is not None:
                structName = msg.name
                if package.package_id is not None:
                    combined_msg_id = (package.package_id << 8) | msg.id
                    result += f'            {{ typeof({structName}), _registryById[{combined_msg_id}] }},\n'
                else:
                    result += f'            {{ typeof({structName}), _registryById[{structName}.MsgId] }},\n'

        result += '        };\n\n'

        # GetMessageInfo by ID
        result += '        /// <summary>\n'
        result += '        /// Get message info (size and magic numbers) for a given message ID.\n'
        result += '        /// </summary>\n'
        result += '        /// <param name="msgId">The message ID</param>\n'
        result += '        /// <returns>MessageInfo if found, null otherwise</returns>\n'

        if package.package_id is not None:
            result += '        public static MessageInfo? GetMessageInfo(int msgId)\n'
            result += '        {\n'
            result += '            byte pkgId = (byte)((msgId >> 8) & 0xFF);\n'
            result += '            byte localMsgId = (byte)(msgId & 0xFF);\n'
            result += '            \n'
            result += f'            if (pkgId != PackageInfo.PackageId)\n'
            result += '            {\n'
            result += '                return null;\n'
            result += '            }\n'
            result += '            \n'
            result += '            switch (localMsgId)\n'
            result += '            {\n'
        else:
            result += '        public static MessageInfo? GetMessageInfo(int msgId)\n'
            result += '        {\n'
            result += '            switch (msgId)\n'
            result += '            {\n'

        for key, msg in package.sortedMessages().items():
            if msg.id is not None:
                structName = msg.name
                magic1 = '0'
                magic2 = '0'
                if msg.magic_bytes:
                    magic1 = f'{structName}.Magic1'
                    magic2 = f'{structName}.Magic2'
                # MinSize for the CntLenErrors range check: MIN_SIZE for variable
                # messages, BASE_SIZE otherwise (extensions may be truncated) — matches c_gen
                effective_min = msg.min_size if msg.variable else msg.base_size
                if package.package_id is not None:
                    result += '                case %d: return new MessageInfo(%s.MaxSize, %s, %s, %s.BaseSize, %d);\n' % (msg.id, structName, magic1, magic2, structName, effective_min)
                else:
                    result += '                case %s.MsgId: return new MessageInfo(%s.MaxSize, %s, %s, %s.BaseSize, %d);\n' % (structName, structName, magic1, magic2, structName, effective_min)
        result += '                default: return null;\n'
        result += '            }\n'
        result += '        }\n\n'

        # GetMessageEntry by ID
        result += '        /// <summary>\n'
        result += '        /// Get full message entry (including deserializer) for a given message ID.\n'
        result += '        /// </summary>\n'
        result += '        /// <param name="msgId">The message ID</param>\n'
        result += '        /// <returns>MessageEntry if found, null otherwise</returns>\n'
        result += '        public static MessageEntry? GetMessageEntry(ushort msgId)\n'
        result += '        {\n'
        result += '            return _registryById.TryGetValue(msgId, out var entry) ? entry : null;\n'
        result += '        }\n\n'

        # GetMessageEntry by name
        result += '        /// <summary>\n'
        result += '        /// Get message entry by name (case-insensitive).\n'
        result += '        /// </summary>\n'
        result += '        /// <param name="name">The message name</param>\n'
        result += '        /// <returns>MessageEntry if found, null otherwise</returns>\n'
        result += '        public static MessageEntry? GetMessageEntry(string name)\n'
        result += '        {\n'
        result += '            return _registryByName.TryGetValue(name, out var entry) ? entry : null;\n'
        result += '        }\n\n'

        # GetAllMessages
        result += '        /// <summary>\n'
        result += '        /// Get all registered message entries.\n'
        result += '        /// </summary>\n'
        result += '        /// <returns>Collection of all message entries</returns>\n'
        result += '        public static IEnumerable<MessageEntry> GetAllMessages()\n'
        result += '        {\n'
        result += '            return _registryById.Values;\n'
        result += '        }\n\n'

        # Deserialize method
        result += '        /// <summary>\n'
        result += '        /// Deserialize a message payload by message ID.\n'
        result += '        /// Automatically dispatches to the correct deserializer based on msgId.\n'
        result += '        /// </summary>\n'
        result += '        /// <param name="msgId">The message ID</param>\n'
        result += '        /// <param name="payload">The serialized payload bytes</param>\n'
        result += '        /// <returns>Deserialized message object, or null if unknown message ID</returns>\n'
        result += '        public static IStructFrameMessage? Deserialize(ushort msgId, byte[] payload)\n'
        result += '        {\n'
        result += '            if (_registryById.TryGetValue(msgId, out var entry))\n'
        result += '            {\n'
        result += '                return entry.Deserializer(payload);\n'
        result += '            }\n'
        result += '            return null;\n'
        result += '        }\n\n'

        # Deserialize from FrameMsgInfo
        result += '        /// <summary>\n'
        result += '        /// Deserialize a message from FrameMsgInfo.\n'
        result += '        /// Automatically dispatches to the correct deserializer based on msgId.\n'
        result += '        /// </summary>\n'
        result += '        /// <param name="frame">Frame info from parser</param>\n'
        result += '        /// <returns>Deserialized message object, or null if unknown message ID</returns>\n'
        result += '        public static IStructFrameMessage? Deserialize(FrameMsgInfo frame)\n'
        result += '        {\n'
        result += '            if (!frame.Valid || frame.MsgData == null)\n'
        result += '            {\n'
        result += '                return null;\n'
        result += '            }\n'
        result += '            // Zero-copy: deserialize straight from the payload span (no ExtractPayload alloc).\n'
        result += '            if (_registryById.TryGetValue(frame.MsgId, out var entry))\n'
        result += '            {\n'
        result += '                return entry.SpanDeserializer(frame.GetPayloadSpan());\n'
        result += '            }\n'
        result += '            return null;\n'
        result += '        }\n\n'

        # Generic Deserialize<T>
        result += '        /// <summary>\n'
        result += '        /// Deserialize a message payload to a specific type.\n'
        result += '        /// </summary>\n'
        result += '        /// <typeparam name="T">The expected message type</typeparam>\n'
        result += '        /// <param name="payload">The serialized payload bytes</param>\n'
        result += '        /// <returns>Deserialized message, or null if type mismatch or invalid</returns>\n'
        result += '        public static T? Deserialize<T>(byte[] payload) where T : class, IStructFrameMessage\n'
        result += '        {\n'
        result += '            if (_registryByType.TryGetValue(typeof(T), out var entry))\n'
        result += '            {\n'
        result += '                return entry.Deserializer(payload) as T;\n'
        result += '            }\n'
        result += '            return null;\n'
        result += '        }\n'

        result += '    }\n'
        return result

    @staticmethod
    def generate(package, equality=False):
        yield '// Automatically generated struct frame code for C#\n'
        yield '// Generated by struct-frame %s.\n\n' % version
        yield format_file_docs(package, '// ')

        yield '#nullable enable\n\n'
        yield 'using System;\n'
        yield 'using System.Collections.Generic;\n'
        
        # Add LINQ for SequenceEqual when equality is enabled
        if equality:
            yield 'using System.Linq;\n'
        yield 'using System.Buffers.Binary;\n'
        yield 'using System.Runtime.InteropServices;\n'
        yield 'using StructFrame;\n'
        
        # Collect referenced packages for using directives
        referenced_packages = set()
        for key, msg in package.messages.items():
            for field_name, field in msg.fields.items():
                if field.type_package and field.type_package != package.name:
                    referenced_packages.add(field.type_package)
        
        # Add using directives for referenced packages
        if referenced_packages:
            for ref_pkg in sorted(referenced_packages):
                yield f'using StructFrame.{pascal_case(ref_pkg)};\n'
        
        yield '\n'

        namespace_name = pascal_case(package.name)
        yield 'namespace StructFrame.%s\n' % namespace_name
        yield '{\n'

        # Add package ID constant if present
        if package.package_id is not None:
            yield f'    // Package ID for extended message IDs\n'
            yield '    /// <summary>Package metadata for extended message IDs.</summary>\n'
            yield f'    public static class PackageInfo\n'
            yield f'    {{\n'
            yield '        /// <summary>Package identifier.</summary>\n'
            yield f'        public const byte PackageId = {package.package_id};\n'
            yield f'    }}\n\n'

        if package.enums:
            yield '    // Enum definitions\n'
            for key, enum in package.enums.items():
                yield EnumCSharpGen.generate(enum) + '\n'

        # Generate discriminator enums for field_order oneofs
        discriminator_enums_generated = False
        for key, msg in package.messages.items():
            struct_name = msg.name
            enum_base_name = struct_name
            for oneof_name, oneof in msg.oneofs.items():
                if oneof.auto_discriminator and oneof.discriminator_type == 'field_order':
                    if not discriminator_enums_generated:
                        yield '    // Discriminator enums\n'
                        discriminator_enums_generated = True
                    enum_code = EnumCSharpGen.generate_discriminator_enum(oneof, enum_base_name)
                    yield enum_code + '\n'

        if package.messages:
            yield '    // Message definitions\n'
            for key, msg in package.sortedMessages().items():
                yield MessageCSharpGen.generate(msg, package, equality)
            yield '\n'

        # Generate helper class with message definitions
        if package.messages:
            yield FileCSharpGen._generate_message_definitions(package)

        yield '}\n'


class TestCSharpGen():
    """Generator for C# round-trip test code with deterministic dummy values.

    Emits a single ``test_roundtrip_<pkg>.cs`` file inside the package folder
    containing a ``Program`` class with ``Main()`` that exercises every message
    across all 5 frame profiles.
    """

    @staticmethod
    def _dummy_value(field, index=0):
        """Return a C# literal for *field*'s scalar type, or None for nested
        struct (caller must instantiate via ``new``)."""
        type_name = field.field_type
        type_values = {
            "uint8":  f"(byte){(42 + index) % 256}",
            "int8":   f"(sbyte){(42 + index) % 128}",
            "uint16": f"(ushort){1000 + index}",
            "int16":  f"(short){500 + index}",
            "uint32": f"{123456 + index}u",
            "int32":  f"{123456 + index}",
            "uint64": f"{9876543210 + index}UL",
            "int64":  f"{9876543210 + index}L",
            "float":  f"{3.14159 + index}f",
            "double": f"{2.718281828 + index}",
            "bool":   "true" if index % 2 == 0 else "false",
        }
        if type_name in type_values:
            return type_values[type_name]
        if field.is_enum:
            # Enum properties default to 0 (the first value). Avoid emitting an
            # explicit cast because nested enums may be renamed to *Enum when
            # they collide with property names, and they live inside the
            # parent class (e.g. ``MyMsg.MyEnumEnum``). Returning ``None``
            # tells the caller to skip the assignment.
            return None
        return None  # nested struct

    @staticmethod
    def _bytes_literal(s, fixed_size=None):
        """Return a C# expression yielding a byte[] containing *s* (UTF-8),
        optionally padded/truncated to *fixed_size* bytes."""
        data = s.encode('utf-8')
        if fixed_size is not None:
            data = data[:fixed_size].ljust(fixed_size, b'\x00')
        return 'new byte[] { ' + ', '.join(str(b) for b in data) + ' }'

    @staticmethod
    def _generate_oneof_init(oneof_name, oneof, prefix, msg_name):
        """Populate the first variant of *oneof* and select it via the discriminator."""
        if not oneof.fields:
            return ""
        variant_name, variant = next(iter(oneof.fields.items()))
        out = ""
        if oneof.auto_discriminator and oneof.variant_info:
            member = f"{pascal_case(oneof_name)}Discriminator"
            # msgid oneofs use a ushort discriminator, field_order oneofs an enum.
            cast = "ushort" if oneof.discriminator_type == "msgid" else get_discriminator_enum_name(oneof, msg_name)
            out += f'            {prefix}.{member} = ({cast}){oneof.variant_info[0][0]};\n'
        out += TestCSharpGen._generate_field_init(variant, prefix, 0)
        return out

    @staticmethod
    def _generate_field_init(field, prefix="msg", index=0):
        """Generate C# field init lines for a deterministic test value."""
        var_name = pascal_case(field.name)
        type_name = field.field_type
        out = ""

        if field.is_array:
            if normalize_bytes_type(type_name) == "string":
                if field.size_option is not None:
                    # Fixed string array: byte[] flattened, size_option strings * element_size bytes
                    elem_bytes = b''.join(
                        f"test_{i}".encode('utf-8')[:field.element_size].ljust(field.element_size, b'\x00')
                        for i in range(field.size_option)
                    )
                    out += f'        {prefix}.{var_name} = new byte[] {{ ' + ', '.join(str(b) for b in elem_bytes) + ' };\n'
                elif field.max_size is not None:
                    count = min(field.max_size, 3)
                    elem_bytes = b''.join(
                        f"test_{i}".encode('utf-8')[:field.element_size].ljust(field.element_size, b'\x00')
                        for i in range(count)
                    )
                    out += f'        {prefix}.{var_name}Count = {count};\n'
                    out += f'        {prefix}.{var_name}Data = new byte[] {{ ' + ', '.join(str(b) for b in elem_bytes) + ' };\n'
            else:
                # Determine element type name in C#
                if type_name in csharp_types:
                    elem_type = csharp_types[type_name]
                else:
                    elem_type = type_name
                if field.size_option is not None:
                    count = field.size_option
                    if field.is_enum:
                        out += f'        {prefix}.{var_name} = new byte[{count}];\n'
                    elif type_name not in csharp_types:
                        out += f'        {prefix}.{var_name} = new {elem_type}[{count}];\n'
                        out += f'        for (int _i = 0; _i < {count}; _i++) {prefix}.{var_name}[_i] = new {elem_type}();\n'
                    else:
                        n = min(count, 3)
                        out += f'        {prefix}.{var_name} = new {elem_type}[{count}];\n'
                        for i in range(n):
                            out += f'        {prefix}.{var_name}[{i}] = {TestCSharpGen._dummy_value(field, i)};\n'
                elif field.max_size is not None:
                    count = min(field.max_size, 3)
                    out += f'        {prefix}.{var_name}Count = {count};\n'
                    if field.is_enum:
                        bytes_ = ', '.join(str(i) for i in range(count))
                        out += f'        {prefix}.{var_name}Data = new byte[] {{ {bytes_} }};\n'
                    elif type_name not in csharp_types:
                        out += f'        {prefix}.{var_name}Data = new {elem_type}[{count}];\n'
                        out += f'        for (int _i = 0; _i < {count}; _i++) {prefix}.{var_name}Data[_i] = new {elem_type}();\n'
                    else:
                        out += f'        {prefix}.{var_name}Data = new {elem_type}[] {{ '
                        out += ', '.join(TestCSharpGen._dummy_value(field, i) for i in range(count))
                        out += ' };\n'
        elif normalize_bytes_type(type_name) == "string":
            if field.size_option is not None:
                out += f'        {prefix}.{var_name} = {TestCSharpGen._bytes_literal("test_string", field.size_option)};\n'
            elif field.max_size is not None:
                # Clamp the test string to the field's max_size so length stays
                # within capacity (length > max_size is rejected by decoders).
                test_str = "test_string"[:field.max_size]
                out += f'        {prefix}.{var_name}Length = {len(test_str)};\n'
                out += f'        {prefix}.{var_name}Data = {TestCSharpGen._bytes_literal(test_str)};\n'
        else:
            dummy = TestCSharpGen._dummy_value(field, index)
            if dummy is not None:
                out += f'        {prefix}.{var_name} = {dummy};\n'
            elif field.is_enum:
                pass  # enum left at default 0 value
            else:
                # Nested message - default-construct
                out += f'        {prefix}.{var_name} = new {type_name}();\n'
        return out

    @staticmethod
    def generate(package, namespace='StructFrame.Generated'):
        """Generate the ``test_roundtrip_<pkg>.cs`` file content."""
        pkg_pascal = pascal_case(package.name)
        # Every message with an id is round-tripped, including messages with a ``oneof``:
        # the first variant of each oneof is populated and its discriminator set.
        testable_messages = [(key, msg) for key, msg in package.sortedMessages().items()
                             if msg.id is not None]

        # Collect referenced packages for using directives (for nested-message field types)
        referenced_packages = set()
        for key, msg in testable_messages:
            for fkey, field in msg.fields.items():
                if field.type_package and field.type_package != package.name:
                    referenced_packages.add(field.type_package)

        yield '// Automatically generated round-trip test runner for struct-frame messages.\n'
        yield f'// Generated by struct-frame {version}.\n\n'
        yield '#nullable enable\n\n'
        yield 'using System;\n'
        yield 'using System.Collections.Generic;\n'
        yield 'using System.Linq;\n'
        yield 'using StructFrame;\n'
        yield 'using StructFrame.Framing;\n'
        yield 'using StructFrame.Profiles;\n'
        yield f'using StructFrame.{pkg_pascal};\n'
        for ref_pkg in sorted(referenced_packages):
            yield f'using StructFrame.{pascal_case(ref_pkg)};\n'
        yield '\n'
        yield f'namespace StructFrame.{pkg_pascal}\n'
        yield '{\n'
        yield f'    /// <summary>Generated round-trip tests for the {package.name} package.</summary>\n'
        yield f'    public static class TestRoundtrip{pkg_pascal}\n'
        yield '    {\n'

        # Profile descriptor
        yield '        private class ProfileEntry\n'
        yield '        {\n'
        yield '            public string Name = "";\n'
        yield '            public Func<BufferWriter> CreateWriter = () => null!;\n'
        yield '            public Func<Func<int, MessageInfo?>, AccumulatingReader> CreateReader = (_) => null!;\n'
        yield '            public bool HasPkgId;\n'
        yield '            public bool HasLength;\n'
        yield '            public int MaxPayload; // -1 == unlimited\n'
        yield '        }\n\n'

        yield '        private static readonly ProfileEntry[] Profiles = new[]\n'
        yield '        {\n'
        yield '            new ProfileEntry { Name = "ProfileStandard", CreateWriter = () => new BufferWriter<StandardProfile>(),\n'
        yield '                CreateReader = (g) => new AccumulatingReader<StandardProfile>(2048, g), HasPkgId = false, HasLength = true,  MaxPayload = 255 },\n'
        yield '            new ProfileEntry { Name = "ProfileSensor",   CreateWriter = () => new BufferWriter<SensorProfile>(),\n'
        yield '                CreateReader = (g) => new AccumulatingReader<SensorProfile>(2048, g), HasPkgId = false, HasLength = false, MaxPayload = -1 },\n'
        yield '            new ProfileEntry { Name = "ProfileIPC",      CreateWriter = () => new BufferWriter<IPCProfile>(),\n'
        yield '                CreateReader = (g) => new AccumulatingReader<IPCProfile>(2048, g),    HasPkgId = false, HasLength = false, MaxPayload = -1 },\n'
        yield '            new ProfileEntry { Name = "ProfileBulk",     CreateWriter = () => new BufferWriter<BulkProfile>(),\n'
        yield '                CreateReader = (g) => new AccumulatingReader<BulkProfile>(8192, g),   HasPkgId = true,  HasLength = true,  MaxPayload = 65535 },\n'
        yield '            new ProfileEntry { Name = "ProfileNetwork",  CreateWriter = () => new BufferWriter<NetworkProfile>(),\n'
        yield '                CreateReader = (g) => new AccumulatingReader<NetworkProfile>(8192, g),HasPkgId = true,  HasLength = true,  MaxPayload = 65535 },\n'
        yield '        };\n\n'

        # Per-message create + roundtrip method
        for key, msg in testable_messages:
            structName = msg.name
            yield f'        private static {structName} Create{structName}()\n'
            yield '        {\n'
            yield f'            var msg = new {structName}();\n'
            field_index = 0
            for fkey, field in msg.fields.items():
                yield TestCSharpGen._generate_field_init(field, "msg", field_index)
                field_index += 1
            for oneof_name, oneof in getattr(msg, 'oneofs', {}).items():
                yield TestCSharpGen._generate_oneof_init(oneof_name, oneof, "msg", msg.name)
            yield '            return msg;\n'
            yield '        }\n\n'

            yield f'        // Returns RtPass / RtFail / RtSkip so the runner can tell a\n'
            yield f'        // profile-incompatible SKIP apart from a genuine PASS.\n'
            yield f'        private static int Roundtrip{structName}(ProfileEntry p, bool verbose)\n'
            yield '        {\n'
            yield f'            if (!p.HasPkgId && {structName}.MsgId > 255)\n'
            yield '            {\n'
            yield f'                if (verbose) Console.WriteLine($"[SKIP] {structName} ({{p.Name}}): msg_id > 255 needs HasPkgId");\n'
            yield '                return RtSkip;\n'
            yield '            }\n'
            yield f'            if (p.MaxPayload >= 0 && {structName}.MaxSize > p.MaxPayload)\n'
            yield '            {\n'
            yield f'                if (verbose) Console.WriteLine($"[SKIP] {structName} ({{p.Name}}): exceeds MaxPayload");\n'
            yield '                return RtSkip;\n'
            yield '            }\n'
            yield '            try\n'
            yield '            {\n'
            yield f'                var orig = Create{structName}();\n'
            yield '                var writer = p.CreateWriter();\n'
            yield f'                writer.SetBuffer(new byte[{structName}.MaxSize + 256]);\n'
            yield '                writer.Write(orig);\n'
            yield '                var data = writer.GetData();\n\n'
            yield f'                var reader = p.CreateReader((id) => MessageDefinitions.GetMessageInfo(id));\n'
            yield '                reader.AddData(data);\n'
            yield '                var info = reader.Next();\n'
            yield '                if (!info.Valid)\n'
            yield '                {\n'
            yield f'                    Console.WriteLine($"[FAIL] {structName} ({{p.Name}}): parse failed");\n'
            yield '                    return RtFail;\n'
            yield '                }\n'
            yield f'                if (info.MsgId != {structName}.MsgId)\n'
            yield '                {\n'
            yield f'                    Console.WriteLine($"[FAIL] {structName} ({{p.Name}}): msg_id mismatch (expected {{(int){structName}.MsgId}}, got {{(int)info.MsgId}})");\n'
            yield '                    return RtFail;\n'
            yield '                }\n'
            yield f'                var decoded = {structName}.Deserialize(info);\n'
            yield '                var origBytes = orig.Serialize();\n'
            yield '                var decBytes = decoded.Serialize();\n'
            yield '                if (!origBytes.SequenceEqual(decBytes))\n'
            yield '                {\n'
            yield f'                    Console.WriteLine($"[FAIL] {structName} ({{p.Name}}): decoded data differs from original");\n'
            yield '                    return RtFail;\n'
            yield '                }\n'
            yield f'                if (verbose) Console.WriteLine($"[PASS] {structName} ({{p.Name}})");\n'
            yield '                return RtPass;\n'
            yield '            }\n'
            yield '            catch (Exception ex)\n'
            yield '            {\n'
            yield f'                Console.WriteLine($"[FAIL] {structName} ({{p.Name}}): exception: {{ex.Message}}");\n'
            yield '                return RtFail;\n'
            yield '            }\n'
            yield '        }\n\n'

        # Master runner
        yield f'        private const int MessageCount = {len(testable_messages)};\n'
        yield '        private const int RtFail = 0;\n'
        yield '        private const int RtPass = 1;\n'
        yield '        private const int RtSkip = 2;\n\n'
        yield '        /// <summary>Run all generated round-trip tests.</summary>\n'
        yield '        public static bool RunAll(bool verbose)\n'
        yield '        {\n'
        yield '            bool allOk = true;\n'
        yield '            // tested[i] becomes true once message i round-trips under any profile.\n'
        yield '            var tested = new bool[MessageCount];\n'
        yield '            foreach (var p in Profiles)\n'
        yield '            {\n'
        yield '                if (verbose) Console.WriteLine($"\\n--- {p.Name} ---");\n'
        yield '                int passed = 0;\n'
        yield '                int skipped = 0;\n'
        yield '                int rt;\n'
        for idx, (key, msg) in enumerate(testable_messages):
            yield f'                rt = Roundtrip{msg.name}(p, verbose);\n'
            yield f'                if (rt == RtSkip) skipped++; else if (rt == RtPass) {{ passed++; tested[{idx}] = true; }}\n'
        yield '                int expected = MessageCount - skipped;\n'
        yield '                if (verbose) Console.WriteLine($"  -> {passed}/{expected} passed ({skipped} skipped)");\n'
        yield '                if (passed != expected)\n'
        yield '                {\n'
        yield '                    allOk = false;\n'
        yield '                    Console.WriteLine($"[FAIL] {p.Name}: {passed}/{expected} passed ({skipped} skipped)");\n'
        yield '                }\n'
        yield '                else if (verbose)\n'
        yield '                {\n'
        yield '                    Console.WriteLine($"[OK] {p.Name}: {passed}/{expected} passed ({skipped} skipped)");\n'
        yield '                }\n'
        yield '            }\n'
        yield '            // Messages skipped under every profile are not exercised by this\n'
        yield '            // generated suite (e.g. cross-package messages the per-package registry\n'
        yield '            // cannot resolve). Reported loudly but non-fatally -- a profile that\n'
        yield '            // *attempts* a message and fails is already caught above.\n'
        yield '            var neverTested = Enumerable.Range(0, MessageCount).Where(i => !tested[i]).ToList();\n'
        yield '            if (neverTested.Count > 0)\n'
        yield '            {\n'
        yield '                Console.WriteLine($"[WARN] {neverTested.Count} message(s) skipped under every profile, not exercised by this suite (indices [{string.Join(\", \", neverTested)}])");\n'
        yield '            }\n'
        yield '            return allOk;\n'
        yield '        }\n\n'

        yield '        /// <summary>Run the generated round-trip test executable.</summary>\n'
        yield '        public static int Main(string[] args)\n'
        yield '        {\n'
        yield '            bool verbose = args.Any(a => a == "-v" || a == "--verbose");\n'
        yield f'            Console.WriteLine("Running round-trip tests for package \'{package.name}\' across 5 profiles...");\n'
        yield '            bool ok = RunAll(verbose);\n'
        yield '            if (ok)\n'
        yield '            {\n'
        yield f'                Console.WriteLine("[TEST PASSED] All round-trip tests for \'{package.name}\' succeeded.");\n'
        yield '                return 0;\n'
        yield '            }\n'
        yield f'            Console.WriteLine("[TEST FAILED] Round-trip tests for \'{package.name}\' had failures.");\n'
        yield '            return 1;\n'
        yield '        }\n'
        yield '    }\n'
        yield '}\n'
