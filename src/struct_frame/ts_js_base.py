#!/usr/bin/env python3
# kate: replace-tabs on; indent-width 4;
"""
Shared base module for TypeScript and JavaScript code generators.

Type tables, field layout and literal helpers used by ts_js_gen.py, the generator
behind both the TypeScript and the JavaScript output.
"""

import re

from struct_frame.naming import to_camel_case as _to_camel_case


def to_camel_case(name: str) -> str:
    """Convert snake_case to camelCase for TypeScript/JavaScript identifiers.

    Acronyms in mixed-case names are preserved (``ble_HOST_id`` -> ``bleHOSTId``).
    """
    return _to_camel_case(name)


def field_props_literal(msg) -> str:
    """Object literal mapping each schema field to the accessor properties that hold it
    (bounded strings/arrays keep a length/count next to their data)."""
    entries = []
    for field in msg.fields.values():
        name = to_camel_case(field.name)
        if field.is_array and field.max_size is not None:
            props = [f"{name}Count", f"{name}Data"]
        elif not field.is_array and field.field_type in ("string", "bytes") and field.max_size is not None:
            props = [f"{name}Length", f"{name}Data"]
        else:
            props = [name]
        entries.append(f"{name}: [{', '.join(repr(p) for p in props)}]")
    return "{ " + ", ".join(entries) + " }"


def needs_default_bytes(msg) -> bool:
    """True if this message's wire-format default state (schema
    [default = ...] values, zero elsewhere) differs from all-zero -- i.e.
    whether a `_defaultBytes` static is worth emitting at all. Both TS and JS
    are buffer-backed (field getters/setters just read/write `_buffer` at a
    fixed offset), so this one static array is the entire default-values
    mechanism for these two languages: MessageBase's constructor pre-fills
    `_buffer` from it instead of zero-allocating, and every existing getter/
    setter and wire-evolution decode path works unchanged from there.
    """
    return bool(msg.default_bytes) and msg.default_bytes != b"\x00" * msg.size


def ts_default_bytes_literal(data: bytes) -> str:
    """Render `data` as a `new Uint8Array([...])` literal."""
    return 'new Uint8Array([%s])' % ', '.join('0x%02x' % b for b in data)


# ==============================================================================
# Layout and accessor tables for the generated MessageBase subclasses
# ==============================================================================

# Type sizes for offset calculation
TYPE_SIZES = {
    "int8": 1,
    "uint8": 1,
    "int16": 2,
    "uint16": 2,
    "int32": 4,
    "uint32": 4,
    "int64": 8,
    "uint64": 8,
    "float": 4,
    "double": 8,
    "bool": 1,
}

# TypeScript type annotations for fields
TS_TYPE_ANNOTATIONS = {
    "int8": "number",
    "uint8": "number",
    "int16": "number",
    "uint16": "number",
    "int32": "number",
    "uint32": "number",
    "int64": "bigint",
    "uint64": "bigint",
    "float": "number",
    "double": "number",
    "bool": "boolean",
    "string": "string",
    "bytes": "string",     # bytes treated identically to string
}

# TypeScript type annotations for array elements (element type, used for init interfaces)
TS_ARRAY_TYPE_ANNOTATIONS = {
    "int8": "number",
    "uint8": "number",
    "int16": "number",
    "uint16": "number",
    "int32": "number",
    "uint32": "number",
    "int64": "bigint",
    "uint64": "bigint",
    "float": "number",
    "double": "number",
    "bool": "number",  # Boolean arrays stored as UInt8Array
    "string": "string",
    "bytes": "string",     # bytes treated identically to string
}

# Typed-array class names returned by generated getters (and accepted by setters).
# Using typed arrays avoids per-element boxing (GC pressure) and matches the
# Rust/C# array representation.
TS_TYPED_ARRAY_NAMES = {
    "int8":   "Int8Array",
    "uint8":  "Uint8Array",
    "int16":  "Int16Array",
    "uint16": "Uint16Array",
    "int32":  "Int32Array",
    "uint32": "Uint32Array",
    "int64":  "BigInt64Array",
    "uint64": "BigUint64Array",
    "float":  "Float32Array",
    "double": "Float64Array",
    "bool":   "Uint8Array",   # Boolean arrays stored as Uint8Array
}

# Array read method names
READ_ARRAY_METHODS = {
    "int8": "_readInt8Array",
    "uint8": "_readUInt8Array",
    "int16": "_readInt16Array",
    "uint16": "_readUInt16Array",
    "int32": "_readInt32Array",
    "uint32": "_readUInt32Array",
    "int64": "_readBigInt64Array",
    "uint64": "_readBigUInt64Array",
    "float": "_readFloat32Array",
    "double": "_readFloat64Array",
    "bool": "_readUInt8Array",  # Boolean arrays stored as UInt8Array
}

# Array write method names
WRITE_ARRAY_METHODS = {
    "int8": "_writeInt8Array",
    "uint8": "_writeUInt8Array",
    "int16": "_writeInt16Array",
    "uint16": "_writeUInt16Array",
    "int32": "_writeInt32Array",
    "uint32": "_writeUInt32Array",
    "int64": "_writeBigInt64Array",
    "uint64": "_writeBigUInt64Array",
    "float": "_writeFloat32Array",
    "double": "_writeFloat64Array",
    "bool": "_writeUInt8Array",  # Boolean arrays stored as UInt8Array
}

# Direct Node.js Buffer method names used to inline field reads/writes in generated code,
# eliminating the MessageBase wrapper-method call on the hot path.
# "bool" is intentionally absent — it requires a `!== 0` / ternary transform that
# must be handled explicitly at each call site.
BUFFER_READ_METHODS = {
    "int8":   "readInt8",
    "uint8":  "readUInt8",
    "int16":  "readInt16LE",
    "uint16": "readUInt16LE",
    "int32":  "readInt32LE",
    "uint32": "readUInt32LE",
    "int64":  "readBigInt64LE",
    "uint64": "readBigUInt64LE",
    "float":  "readFloatLE",
    "double": "readDoubleLE",
}

BUFFER_WRITE_METHODS = {
    "int8":   "writeInt8",
    "uint8":  "writeUInt8",
    "int16":  "writeInt16LE",
    "uint16": "writeUInt16LE",
    "int32":  "writeInt32LE",
    "uint32": "writeUInt32LE",
    "int64":  "writeBigInt64LE",
    "uint64": "writeBigUInt64LE",
    "float":  "writeFloatLE",
    "double": "writeDoubleLE",
}


class FieldInfo:
    """Information about a field for class-based code generation."""
    
    def __init__(self, name, offset, size, field_type, is_array=False, 
                 array_length=None, element_size=None, is_enum=False,
                 is_nested=False, nested_type=None, is_variable=False,
                 count_field=None, data_field=None, comments=None):
        self.name = name
        self.offset = offset
        self.size = size
        self.field_type = field_type
        self.is_array = is_array
        self.array_length = array_length
        self.element_size = element_size
        self.is_enum = is_enum
        self.is_nested = is_nested
        self.nested_type = nested_type
        self.is_variable = is_variable  # Variable length array/string
        self.count_field = count_field  # For variable arrays
        self.data_field = data_field    # For variable strings/arrays
        self.comments = comments or []


def calculate_field_layout(msg, package, packages):
    """
    Calculate the byte offset for each field in a message.
    
    Args:
        msg: Message object
        package: Current package
        packages: All packages for resolving nested types
        
    Returns:
        List of FieldInfo objects with calculated offsets
    """
    fields = []
    offset = 0
    
    # Process regular fields
    for key, field in msg.fields.items():
        var_name = to_camel_case(field.name)
        field_type = field.field_type
        is_enum = field.is_enum
        comments = field.comments
        
        if field.is_array:
            # Array field
            if field_type in ("string", "bytes"):
                # String array
                if field.size_option is not None:
                    # Fixed string array
                    elem_size = field.element_size
                    array_len = field.size_option
                    total_size = elem_size * array_len
                    fields.append(FieldInfo(
                        name=var_name,
                        offset=offset,
                        size=total_size,
                        field_type="string",
                        is_array=True,
                        array_length=array_len,
                        element_size=elem_size,
                        comments=comments
                    ))
                    offset += total_size
                else:
                    # Variable string array - has count + data
                    elem_size = field.element_size
                    max_count = field.max_size
                    # Count field
                    count_name = f"{var_name}Count"
                    data_name = f"{var_name}Data"
                    count_type = "uint16" if max_count > 255 else "uint8"
                    count_size = 2 if max_count > 255 else 1
                    fields.append(FieldInfo(
                        name=count_name,
                        offset=offset,
                        size=count_size,
                        field_type=count_type,
                        comments=comments
                    ))
                    offset += count_size
                    # Data field
                    total_data_size = elem_size * max_count
                    fields.append(FieldInfo(
                        name=data_name,
                        offset=offset,
                        size=total_data_size,
                        field_type="string",
                        is_array=True,
                        array_length=max_count,
                        element_size=elem_size,
                        is_variable=True
                    ))
                    offset += total_data_size
            else:
                # Non-string array
                if is_enum:
                    elem_size = 1
                elif field_type in TYPE_SIZES:
                    elem_size = TYPE_SIZES[field_type]
                else:
                    # Nested message type
                    nested_msg = _find_message_type(field_type, package, packages)
                    if nested_msg is None:
                        raise ValueError(f"Unknown nested message type '{field_type}' for array field '{field.name}'")
                    elem_size = nested_msg.size
                
                if field.size_option is not None:
                    # Fixed array
                    array_len = field.size_option
                    total_size = elem_size * array_len
                    fields.append(FieldInfo(
                        name=var_name,
                        offset=offset,
                        size=total_size,
                        field_type=field_type,
                        is_array=True,
                        array_length=array_len,
                        element_size=elem_size,
                        is_enum=is_enum,
                        is_nested=field_type not in TYPE_SIZES and not is_enum,
                        nested_type=_get_nested_type_name(field, package),
                        comments=comments
                    ))
                    offset += total_size
                else:
                    # Variable array
                    max_count = field.max_size
                    count_name = f"{var_name}Count"
                    data_name = f"{var_name}Data"
                    count_type = "uint16" if max_count > 255 else "uint8"
                    count_size = 2 if max_count > 255 else 1
                    # Count field
                    fields.append(FieldInfo(
                        name=count_name,
                        offset=offset,
                        size=count_size,
                        field_type=count_type,
                        comments=comments
                    ))
                    offset += count_size
                    # Data field
                    total_data_size = elem_size * max_count
                    fields.append(FieldInfo(
                        name=data_name,
                        offset=offset,
                        size=total_data_size,
                        field_type=field_type,
                        is_array=True,
                        array_length=max_count,
                        element_size=elem_size,
                        is_enum=is_enum,
                        is_nested=field_type not in TYPE_SIZES and not is_enum,
                        nested_type=_get_nested_type_name(field, package),
                        is_variable=True
                    ))
                    offset += total_data_size
        elif field_type in ("string", "bytes"):
            # Non-array string
            if field.size_option is not None:
                # Fixed string
                str_size = field.size_option
                fields.append(FieldInfo(
                    name=var_name,
                    offset=offset,
                    size=str_size,
                    field_type="string",
                    element_size=str_size,
                    comments=comments
                ))
                offset += str_size
            elif field.max_size is not None:
                # Variable string - has length + data
                max_len = field.max_size
                length_name = f"{var_name}Length"
                data_name = f"{var_name}Data"
                length_type = "uint16" if max_len > 255 else "uint8"
                length_size = 2 if max_len > 255 else 1
                # Length field
                fields.append(FieldInfo(
                    name=length_name,
                    offset=offset,
                    size=length_size,
                    field_type=length_type,
                    comments=comments
                ))
                offset += length_size
                # Data field
                fields.append(FieldInfo(
                    name=data_name,
                    offset=offset,
                    size=max_len,
                    field_type="string",
                    element_size=max_len,
                    is_variable=True
                ))
                offset += max_len
        else:
            # Primitive or nested message type
            if is_enum:
                fields.append(FieldInfo(
                    name=var_name,
                    offset=offset,
                    size=1,
                    field_type="uint8",
                    is_enum=True,
                    comments=comments
                ))
                offset += 1
            elif field_type in TYPE_SIZES:
                # Primitive type
                type_size = TYPE_SIZES[field_type]
                fields.append(FieldInfo(
                    name=var_name,
                    offset=offset,
                    size=type_size,
                    field_type=field_type,
                    comments=comments
                ))
                offset += type_size
            else:
                # Nested message type: a single message, exposed as a view into the parent
                nested_msg = _find_message_type(field_type, package, packages)
                if nested_msg is None:
                    raise ValueError(f"Unknown nested message type '{field_type}' for field '{field.name}'")
                nested_size = nested_msg.size
                fields.append(FieldInfo(
                    name=var_name,
                    offset=offset,
                    size=nested_size,
                    field_type=field_type,
                    element_size=nested_size,
                    is_nested=True,
                    nested_type=_get_nested_type_name(field, package),
                    comments=comments
                ))
                offset += nested_size
    
    # Process oneofs
    for key, oneof in msg.oneofs.items():
        oneof_name = oneof.name
        if oneof.auto_discriminator:
            # Discriminator field
            discrim_name = f"{to_camel_case(oneof_name)}Discriminator"
            if oneof.discriminator_type == "msgid":
                # UInt16LE for message ID discriminator
                fields.append(FieldInfo(
                    name=discrim_name,
                    offset=offset,
                    size=2,
                    field_type="uint16"
                ))
                offset += 2
            else:  # field_order
                # UInt8 for field order discriminator
                fields.append(FieldInfo(
                    name=discrim_name,
                    offset=offset,
                    size=1,
                    field_type="uint8"
                ))
                offset += 1
        # Union data (byte array)
        data_name = f"{to_camel_case(oneof_name)}Data"
        fields.append(FieldInfo(
            name=data_name,
            offset=offset,
            size=oneof.size,
            field_type="uint8",
            is_array=True,
            array_length=oneof.size,
            element_size=1
        ))
        offset += oneof.size
    
    return fields


def _find_message_type(type_name, package, packages):
    """Find a message type by name in packages."""
    # First check current package
    msg = package.find_field_type(type_name)
    if msg:
        return msg
    # Then check all packages
    for pkg_name, pkg in packages.items():
        msg = pkg.find_field_type(type_name)
        if msg:
            return msg
    return None


def _get_nested_type_name(field, package):
    """Get the nested type name (short form, without package prefix)."""
    return field.field_type


_SF_IMPORT_RE = re.compile(
    r"^(?:import \{ (?P<ts>[^}]*) \} from|const \{ (?P<js>[^}]*) \} = require\()"
    r"(?P<rest>\s*\(?'\./[a-z0-9-]+\.structframe'\)?;)\n", re.M)


def prune_package_imports(text):
    """Drop cross-package names (``import { A, B } from './pkg.structframe'`` /
    ``const { A } = require(...)``) that the module never references; enum-typed fields
    are stored as numbers, so their enum is often imported but unused."""
    def keep(m):
        names = [n.strip() for n in (m.group('ts') or m.group('js')).split(',') if n.strip()]
        body = text[:m.start()] + text[m.end():]
        used = [n for n in names if re.search(r'(?<![\w$.])%s(?![\w$])' % re.escape(n), body)]
        if not used:
            return ''
        if m.group('ts') is not None:
            return 'import { %s } from%s\n' % (', '.join(used), m.group('rest'))
        return 'const { %s } = require(%s\n' % (', '.join(used), m.group('rest').lstrip('('))
    return _SF_IMPORT_RE.sub(keep, text)
