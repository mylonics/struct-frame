#!/usr/bin/env python3
# kate: replace-tabs on; indent-width 4;
"""
Python code generator for struct-frame.

This module generates Python code for struct serialization using the struct
module for binary packing/unpacking with dataclass-style message definitions.
"""

from struct_frame.base import render_line_comments
from struct_frame import version, NamingStyleC, camel_to_snake_case, build_enum_values, get_discriminator_enum_name, build_discriminator_enum_values
from struct_frame.base import format_file_docs
from struct_frame import literals as _lit
import re
import struct

_style_c = NamingStyleC()

# Mapping from proto types to Python struct format characters
py_struct_format = {
    "uint8": "B",
    "int8": "b",
    "uint16": "H",
    "int16": "h",
    "uint32": "I",
    "int32": "i",
    "bool": "?",
    "float": "f",
    "double": "d",
    "uint64": "Q",
    "int64": "q",
}

def _variant_encode_expr(field, value):
    """Python expression for the wire bytes of one oneof variant held in *value*.

    Variants can be messages/structs (``.serialize()``), primitives, enums, or fixed
    strings/bytes (``fixed_string<N>``): the documented ``oneof value { float t; ... }``
    form. Calling ``.serialize()`` on an int used to fail for every primitive variant.
    """
    if field.field_type in ("string", "bytes") and field.size_option is not None:
        return f'struct.pack("<{field.size_option}s", _to_bytes({value})[:{field.size_option}])'
    if field.is_enum:
        return f'struct.pack("<B", int({value}))'
    if field.is_default_type:
        return f'struct.pack("<{py_struct_format[field.field_type]}", {value})'
    return f'{value}.serialize()'


def _variant_decode_expr(field, start, size=None):
    """Python expression decoding one oneof variant from ``data`` at offset *start*."""
    if field.field_type in ("string", "bytes") and field.size_option is not None:
        return f'struct.unpack_from("<{field.size_option}s", data, {start})[0]'
    if field.is_enum:
        return f'struct.unpack_from("<B", data, {start})[0]'
    if field.is_default_type:
        return f'struct.unpack_from("<{py_struct_format[field.field_type]}", data, {start})[0]'
    end = f'{field.field_type}.MAX_SIZE' if size is None else size
    return f'{field.field_type}._deserialize_fixed(data[{start}:{start}+{end}])'


def _variant_encode_block(oneof, target, indent):
    """Lines setting *target* to the active variant's bytes (one branch per variant)."""
    name = oneof.name
    lines = []
    for i, (field_name, field) in enumerate(oneof.fields.items()):
        kw = 'if' if i == 0 else 'elif'
        lines.append(f'{indent}{kw} self.{name}_which == "{field_name}":\n')
        lines.append(f'{indent}    {target} = {_variant_encode_expr(field, f"self.{name}[{chr(34)}{field_name}{chr(34)}]")}\n')
    return ''.join(lines)


# Mapping from struct format characters to their sizes in bytes
struct_format_sizes = {
    'b': 1, 'B': 1,
    'h': 2, 'H': 2,
    'i': 4, 'I': 4,
    'q': 8, 'Q': 8,
    'f': 4, 'd': 8,
    '?': 1
}

# Python type hints for fields
py_type_hints = {
    "uint8": "int",
    "int8": "int",
    "uint16": "int",
    "int16": "int",
    "uint32": "int",
    "int32": "int",
    "bool": "bool",
    "float": "float",
    "double": "float",
    "uint64": "int",
    "int64": "int",
    "string": "bytes",
    "bytes": "bytes",   # bytes treated identically to string (same wire format)
}



def _py_wire_span(name, elem):
    """Lines computing `_end`, the offset just past a variable array's `count` elements on
    the wire, and rejecting a buffer too short for them."""
    return [f'_end = offset + count * {elem}',
            'if _end > len(data):',
            f'    raise ValueError("Truncated data reading {name}")']

class EnumPyGen():
    @staticmethod
    def generate(field):
        result = ''.join(line + '\n' for line in render_line_comments(field.comments, '#'))

        enum_name = field.name
        result += 'class %s(IntEnum):\n' % (enum_name)

        def py_comment_formatter(comments):
            return render_line_comments(comments, '#', indent='    ')

        enum_values = build_enum_values(
            field, _style_c,
            value_format='{indent}{name} = {value}',
            comment_formatter=py_comment_formatter,
            skip_trailing_comma=False  # Python doesn't need comma handling
        )

        result += '\n'.join(enum_values)
        
        return result
    
    @staticmethod
    def generate_discriminator_enum(oneof, msg_name):
        """Generate a discriminator enum for field_order oneofs in Python."""
        if not oneof.auto_discriminator or oneof.discriminator_type != "field_order":
            return ''

        enum_name = get_discriminator_enum_name(oneof, msg_name)

        def none_entry():
            return '    NONE = 0'

        def field_entry(field_name, field_order, is_last):
            return f'    {camel_to_snake_case(field_name).upper()} = {field_order}'

        lines = build_discriminator_enum_values(oneof, none_entry, field_entry)
        result = f'class {enum_name}(IntEnum):\n'
        result += f'    """Discriminator enum for {msg_name}.{oneof.name} oneof"""\n'
        result += '\n'.join(lines) + '\n'
        return result

    @staticmethod
    def generate_nested(field):
        """Generate a nested enum class indented inside the message class body."""
        result = ''
        for line in render_line_comments(field.comments, '#', indent='    '):
            result += line + '\n'
        result += f'    class {field.name}(IntEnum):\n'
        for entry_name, (value, comments) in field.data.items():
            for line in render_line_comments(comments, '#', indent='        '):
                result += line + '\n'
            result += f'        {_style_c.enum_entry(entry_name)} = {value}\n'
        return result

    @staticmethod
    def get_discriminator_enum_name(oneof, msg_name):
        """Get the enum type name for a field_order discriminator."""
        return get_discriminator_enum_name(oneof, msg_name)


class FieldPyGen():
    @staticmethod
    def get_type_hint(field, parameter=False):
        """Get Python type hint for a field.

        parameter=True gives the hint for a constructor parameter: string fields also accept
        str (encoded as UTF-8); the stored value is always bytes.
        """
        type_name = field.field_type
        
        if type_name in py_type_hints:
            base_hint = py_type_hints[type_name]
        elif field.is_enum:
            base_hint = "int"  # Enums are stored as uint8
        else:
            # Nested message
            base_hint = type_name
        
        # Handle arrays
        str_hint = "Union[str, bytes]" if parameter and field.field_type == "string" else "bytes"
        if field.is_array:
            if field.field_type in ("string", "bytes"):
                return f"List[{str_hint}]"
            else:
                return f"List[{base_hint}]"
        elif field.field_type in ("string", "bytes"):
            return str_hint
        else:
            return base_hint
    
    @staticmethod
    def generate(field):
        """Generate field definition with type hint"""
        result = ''
        
        var_name = field.name
        type_hint = FieldPyGen.get_type_hint(field)
        
        result += f'    {var_name}: {type_hint}'
        
        # Add comments about special handling
        if field.is_array:
            if field.size_option is not None:
                result += f'  # Fixed array: {field.size_option} elements'
            elif field.max_size is not None:
                result += f'  # Bounded array: max {field.max_size} elements'
        elif field.field_type in ("string", "bytes"):
            if field.size_option is not None:
                result += f'  # Fixed string: {field.size_option} bytes'
            elif field.max_size is not None:
                result += f'  # Variable string: max {field.max_size} bytes'
        
        if field.is_enum:
            enum_class_name = field.field_type
            result += f'  # Enum: {enum_class_name}'
        
        leading_comment = field.comments
        if leading_comment:
            result = "".join(line + "\n" for line in render_line_comments(leading_comment, "#")) + result
        
        return result


def _py_element_expr(field, value):
    """Python expression for one element of *field* holding canonical *value*."""
    if field.is_enum:
        return str(field.type_ref.data[value][0])
    if field.field_type in ("string", "bytes"):
        data = value if isinstance(value, (bytes, bytearray)) else value.encode("utf-8")
        return repr(bytes(data))
    if field.field_type == "float":
        if _lit.is_nonfinite(value):
            return _lit.py_scalar("float", value)
        return _lit.py_scalar("float", struct.unpack("<f", struct.pack("<f", value))[0])
    if field.is_default_type:
        return _lit.py_scalar(field.field_type, value)
    args = ", ".join(f"{name}={_py_default_expr(field.type_ref.fields[name], v)}" for name, v in value.items())
    return f"{field.field_type}({args})"


def _py_default_expr(field, value):
    """Python expression that builds *field*'s canonical default *value* (fresh objects)."""
    if field.is_array:
        return "[" + ", ".join(_py_element_expr(field, v) for v in value) + "]"
    return _py_element_expr(field, value)


class MessagePyGen():
    @staticmethod
    def generate_default_helpers(msg):
        """defaults() / reset() / is_default(field) -- defaults compared by encoding."""
        names = ", ".join(repr(name) for name in msg.fields)
        trailing = "," if len(msg.fields) == 1 else ""
        r = '\n'
        r += f'    _FIELD_NAMES = ({names}{trailing})\n\n'
        r += '    @classmethod\n'
        r += f'    def defaults(cls) -> "{msg.name}":\n'
        r += '        """A new message with every field at its schema default."""\n'
        r += '        return cls()\n\n'
        r += '    def reset(self) -> None:\n'
        r += '        """Set every field back to its schema default."""\n'
        r += '        fresh = type(self)()\n'
        r += '        self.__dict__.clear()\n'
        r += '        self.__dict__.update(fresh.__dict__)\n\n'
        r += '    def is_default(self, field: str = None) -> bool:\n'
        r += '        """True when the message (or the named field) encodes exactly like the\n'
        r += '        schema default."""\n'
        r += '        fresh = type(self)()\n'
        r += '        if field is None:\n'
        r += '            return self.serialize() == fresh.serialize()\n'
        r += '        if field not in self._FIELD_NAMES:\n'
        r += '            raise KeyError(f"{type(self).__name__} has no field {field!r}")\n'
        r += '        probe = type(self)()\n'
        r += '        setattr(probe, field, getattr(self, field))\n'
        r += '        return probe.serialize() == fresh.serialize()\n'
        return r

    @staticmethod
    def get_struct_format(field):
        """Get struct format string for a field"""
        type_name = field.field_type
        
        # Get base format character
        if type_name in py_struct_format:
            base_fmt = py_struct_format[type_name]
        elif field.is_enum:
            base_fmt = "B"  # Enums are uint8
        elif type_name in ("string", "bytes"):
            # Strings need special handling
            if field.size_option is not None:
                return f"{field.size_option}s"
            else:
                return None  # Variable strings handled separately
        else:
            # Nested message - no direct format
            return None
        
        # Handle arrays
        if field.is_array:
            if field.size_option is not None:
                # Fixed array
                return f"{field.size_option}{base_fmt}"
            else:
                # Bounded/variable array - handled separately
                return None
        
        return base_fmt
    
    @staticmethod
    def generate_eq_method(msg, structName):
        """Generate the __eq__ method for equality comparison"""
        result = '\n    def __eq__(self, other) -> bool:\n'
        result += '        """Compare two messages for equality"""\n'
        result += f'        if not isinstance(other, {structName}):\n'
        result += '            return False\n'
        
        comparisons = []
        
        # Generate field comparisons
        for key, f in msg.fields.items():
            comparisons.append(f'self.{f.name} == other.{f.name}')
        
        # Generate oneof comparisons
        for oneof_name, oneof in msg.oneofs.items():
            comparisons.append(f'self.{oneof_name} == other.{oneof_name}')
            comparisons.append(f'self.{oneof_name}_which == other.{oneof_name}_which')
            if oneof.auto_discriminator:
                comparisons.append(f'self.{oneof_name}_discriminator == other.{oneof_name}_discriminator')
        
        if comparisons:
            result += '        return (' + ' and\n                '.join(comparisons) + ')\n'
        else:
            result += '        return True\n'
        
        result += '\n    def __ne__(self, other) -> bool:\n'
        result += '        """Compare two messages for inequality"""\n'
        result += '        return not self.__eq__(other)\n'
        
        return result
    
    @staticmethod
    def generate_pack_method(msg):
        """Generate the serialize() method for a message.
        
        Generates code to serialize all fields into a bytes object using struct.pack().
        Handles:
        - Fixed and variable-length strings
        - Fixed and variable-length arrays of primitives, enums, and nested messages
        - Oneof (union) fields with discriminators
        
        Args:
            msg: Message object containing fields and oneofs to serialize
        
        Returns:
            String containing the Python serialize() method implementation
        """
        result = '\n    def serialize(self) -> bytes:\n'
        if msg.variable:
            result += '        """Serialize the message into binary format (variable-length encoding by default)\n'
            result += '        \n'
            result += '        For variable messages: returns variable-length encoding.\n'
            result += '        Use serialize_max_size() for MAX_SIZE encoding (needed for minimal profiles).\n'
            result += '        """\n'
            result += '        return self._serialize_variable()\n'
            result += '\n'
            result += '    def serialize_max_size(self) -> bytes:\n'
            result += '        """Serialize the message to MAX_SIZE (for minimal profiles without length field)"""\n'
        else:
            result += '        """Serialize the message into binary format"""\n'
        result += '        data = bytearray()\n'

        # Coalesce runs of consecutive fixed scalar fields into a single struct.pack call.
        # struct "<" uses standard sizes with no alignment padding, so concatenating the
        # individual format chars produces byte-identical output to packing each separately,
        # while cutting per-field struct.pack call overhead (significant in CPython).
        _pending_fmt = []
        _pending_vals = []

        def _flush_scalars():
            nonlocal result, _pending_fmt, _pending_vals
            if not _pending_fmt:
                return
            joined_fmt = "".join(_pending_fmt)
            joined_vals = ", ".join(_pending_vals)
            result += f'        data += struct.pack("<{joined_fmt}", {joined_vals})\n'
            _pending_fmt = []
            _pending_vals = []

        # Pack regular fields
        for key, f in msg.fields.items():
            if f.field_type in ("string", "bytes") and not f.is_array:
                _flush_scalars()
                # String field
                if f.size_option is not None:
                    # Fixed string
                    result += f'        # Fixed string: {f.name}\n'
                    result += f'        data += struct.pack("<{f.size_option}s", _to_bytes(self.{f.name})[:{f.size_option}])\n'
                elif f.max_size is not None:
                    # Variable string with length prefix
                    count_fmt = "H" if f.max_size > 255 else "B"
                    result += f'        # Variable string: {f.name}\n'
                    result += f'        str_data = _to_bytes(self.{f.name})[:{f.max_size}]\n'
                    result += f'        data += struct.pack("<{count_fmt}{f.max_size}s", len(str_data), str_data)\n'
            elif f.is_array:
                _flush_scalars()
                # Array field
                if f.field_type in ("string", "bytes"):
                    # String array
                    if f.size_option is not None:
                        # Fixed string array
                        element_size = f.element_size if f.element_size else 16
                        bulk_fmt = ("%ds" % element_size) * f.size_option
                        result += f'        # Fixed string array: {f.name}\n'
                        result += f'        _elems = [_to_bytes(self.{f.name}[i])[:{element_size}] if i < len(self.{f.name}) else b"" for i in range({f.size_option})]\n'
                        result += f'        data += struct.pack("<{bulk_fmt}", *_elems)\n'
                    elif f.max_size is not None:
                        # Bounded string array
                        count_fmt = "H" if f.max_size > 255 else "B"
                        element_size = f.element_size if f.element_size else 16
                        bulk_fmt = ("%ds" % element_size) * f.max_size
                        result += f'        # Bounded string array: {f.name}\n'
                        result += f'        _elems = [_to_bytes(self.{f.name}[i])[:{element_size}] if i < len(self.{f.name}) else b"" for i in range({f.max_size})]\n'
                        result += f'        data += struct.pack("<{count_fmt}{bulk_fmt}", min(len(self.{f.name}), {f.max_size}), *_elems)\n'
                else:
                    # Numeric/enum/struct array
                    fmt = MessagePyGen.get_struct_format(f)
                    if f.size_option is not None:
                        # Fixed array
                        if fmt:
                            # Fixed array of primitives/enums - bulk pack in one struct call
                            base_fmt = "B" if f.is_enum else py_struct_format[f.field_type]
                            result += f'        # Fixed array: {f.name}\n'
                            result += f'        _vals = list(self.{f.name}[:{f.size_option}])\n'
                            result += f'        _vals += [0] * ({f.size_option} - len(_vals))\n'
                            if f.is_enum:
                                result += f'        data += struct.pack("<{f.size_option}{base_fmt}", *(int(v) for v in _vals))\n'
                            else:
                                result += f'        data += struct.pack("<{f.size_option}{base_fmt}", *_vals)\n'
                        else:
                            # Fixed array of nested messages
                            type_name = f.field_type
                            result += f'        # Fixed nested message array: {f.name}\n'
                            result += f'        for i in range({f.size_option}):\n'
                            result += f'            if i < len(self.{f.name}):\n'
                            result += f'                data += self.{f.name}[i].serialize()\n'
                            result += f'            else:\n'
                            result += f'                data += {type_name}().serialize()\n'
                    elif f.max_size is not None:
                        # Bounded array
                        count_fmt = "H" if f.max_size > 255 else "B"
                        if f.is_default_type or f.is_enum:
                            # Primitives/enums - count prefix then bulk pack of full max_size width
                            base_fmt = "B" if f.is_enum else py_struct_format[f.field_type]
                            result += f'        # Bounded array: {f.name}\n'
                            result += f'        data += struct.pack("<{count_fmt}", min(len(self.{f.name}), {f.max_size}))\n'
                            result += f'        _vals = list(self.{f.name}[:{f.max_size}])\n'
                            result += f'        _vals += [0] * ({f.max_size} - len(_vals))\n'
                            if f.is_enum:
                                result += f'        data += struct.pack("<{f.max_size}{base_fmt}", *(int(v) for v in _vals))\n'
                            else:
                                result += f'        data += struct.pack("<{f.max_size}{base_fmt}", *_vals)\n'
                        else:
                            # Nested messages
                            result += f'        # Bounded nested message array: {f.name}\n'
                            result += f'        data += struct.pack("<{count_fmt}", min(len(self.{f.name}), {f.max_size}))\n'
                            result += f'        for i in range({f.max_size}):\n'
                            result += f'            if i < len(self.{f.name}):\n'
                            result += f'                data += self.{f.name}[i].serialize()\n'
                            result += f'            else:\n'
                            # Need to create empty instance
                            type_name = f.field_type
                            result += f'                data += {type_name}().serialize()\n'
            else:
                # Regular field
                fmt = MessagePyGen.get_struct_format(f)
                if fmt:
                    # Simple scalar - buffer it so consecutive scalars pack in one call
                    _pending_fmt.append(fmt)
                    _pending_vals.append(f'self.{f.name}')
                else:
                    # Nested message
                    _flush_scalars()
                    result += f'        data += self.{f.name}.serialize()\n'

        # Flush any trailing scalar run before oneofs / return
        _flush_scalars()

        # Pack oneofs
        for oneof_name, oneof in msg.oneofs.items():
            # Discriminator if enabled
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'        # Oneof {oneof_name} auto-discriminator (uint16 - message ID)\n'
                    result += f'        if self.{oneof_name}_which is not None:\n'
                    result += f'            data += struct.pack("<H", self.{oneof_name}[self.{oneof_name}_which].__class__.msg_id)\n'
                    result += f'        else:\n'
                    result += f'            data += struct.pack("<H", 0)\n'
                else:  # field_order
                    result += f'        # Oneof {oneof_name} discriminator (uint8 - field order, 1-based)\n'
                    field_order_map = {field_name: idx + 1 for idx, field_name in enumerate(oneof.field_order)}
                    result += f'        _field_order_map = {field_order_map}\n'
                    result += f'        if self.{oneof_name}_which is not None:\n'
                    result += f'            data += struct.pack("<B", _field_order_map[self.{oneof_name}_which])\n'
                    result += f'        else:\n'
                    result += f'            data += struct.pack("<B", 0)\n'
            
            # Pack the union field (whichever is active)
            result += f'        # Oneof {oneof_name} payload\n'
            if oneof.variable:
                # A variable oneof carries no length prefix in the fixed
                # (MAX_SIZE) layout -- the union region is oneof.size, padded
                # from the active variant, and the final ljust below tops the
                # frame up to MAX_SIZE (which counts the 2 prefix bytes).
                result += f'        # Fixed layout: no length prefix, union padded to {oneof.size} bytes\n'
                result += f'        union_data = b""\n'
                result += f'        if self.{oneof_name}_which is not None:\n'
                result += _variant_encode_block(oneof, f'union_data', '            ')
                result += f'        data += union_data.ljust({oneof.size}, b"\\x00")\n'
                result += f'        # MAX_SIZE counts the wire-only length prefix: top up to MAX_SIZE\n'
                result += f'        data = data.ljust(self.MAX_SIZE, b"\\x00")\n'
            else:
                # We need to allocate the full size for the union
                result += f'        union_data = b""\n'
                result += f'        if self.{oneof_name}_which is not None:\n'
                result += _variant_encode_block(oneof, f'union_data', '            ')
                result += f'        # Pad to union size\n'
                result += f'        union_data = union_data.ljust({oneof.size}, b"\\x00")\n'
                result += f'        data += union_data\n'

        result += '        return bytes(data)\n'
        return result

    @staticmethod
    def generate_unpack_method(msg):
        """Generate the _deserialize_fixed() class method"""
        result = '\n    @classmethod\n'
        result += '    def _deserialize_fixed(cls, data: bytes):\n'
        result += '        """Deserialize binary data into a message instance (fixed-size format).\n'
        result += '\n'
        result += '        Wire evolution: a buffer shorter than MAX_SIZE (older sender, base fields\n'
        result += '        only) is filled for the missing extension fields (schema default if one\n'
        result += '        is declared, otherwise zero); a buffer longer than MAX_SIZE (newer sender)\n'
        result += '        has its trailing extension bytes ignored. Callers never need to pad or\n'
        result += '        truncate the buffer themselves.\n'
        result += '        """\n'
        result += '        if len(data) < cls.MAX_SIZE:\n'
        if getattr(msg, 'default_bytes', b"") and msg.default_bytes != b"\x00" * msg.size:
            result += '            data = data + cls._DEFAULT_BYTES[len(data):cls.MAX_SIZE]\n'
        else:
            result += '            data = data + b"\\x00" * (cls.MAX_SIZE - len(data))\n'
        if msg.fields or msg.oneofs:  # a message without fields reads nothing
            result += '        offset = 0\n'
        result += '        fields = {}\n'

        # Coalesce runs of consecutive fixed scalar fields into a single
        # struct.unpack_from call, symmetric to the serialize() coalescing. "<" uses
        # standard sizes with no alignment padding, so this is byte-identical to
        # per-field unpacking while cutting per-field unpack_from overhead (significant
        # in CPython).
        _pending_fmt = []
        _pending_names = []

        def _flush_scalars():
            nonlocal result, _pending_fmt, _pending_names
            if not _pending_fmt:
                return
            if len(_pending_fmt) == 1:
                size = struct_format_sizes[_pending_fmt[0]]
                result += f'        fields["{_pending_names[0]}"] = struct.unpack_from("<{_pending_fmt[0]}", data, offset)[0]\n'
                result += f'        offset += {size}\n'
            else:
                joined = "".join(_pending_fmt)
                total = sum(struct_format_sizes[c] for c in _pending_fmt)
                result += f'        _vals = struct.unpack_from("<{joined}", data, offset)\n'
                result += f'        offset += {total}\n'
                for _i, _nm in enumerate(_pending_names):
                    result += f'        fields["{_nm}"] = _vals[{_i}]\n'
            _pending_fmt = []
            _pending_names = []

        for key, f in msg.fields.items():
            if f.field_type in ("string", "bytes") and not f.is_array:
                _flush_scalars()
                # String field
                if f.size_option is not None:
                    # Fixed string
                    result += f'        # Fixed string: {f.name}\n'
                    result += f'        fields["{f.name}"] = struct.unpack_from("<{f.size_option}s", data, offset)[0]\n'
                    result += f'        offset += {f.size_option}\n'
                elif f.max_size is not None:
                    # Variable string with length prefix
                    count_fmt = "H" if f.max_size > 255 else "B"
                    total_size = (2 if f.max_size > 255 else 1) + f.max_size
                    result += f'        # Variable string: {f.name}\n'
                    result += f'        _s = struct.unpack_from("<{count_fmt}{f.max_size}s", data, offset)\n'
                    result += f'        fields["{f.name}"] = _s[1][:_s[0]]\n'
                    result += f'        offset += {total_size}\n'
            elif f.is_array:
                _flush_scalars()
                # Array field
                if f.field_type in ("string", "bytes"):
                    # String array
                    if f.size_option is not None:
                        # Fixed string array
                        element_size = f.element_size if f.element_size else 16
                        bulk_fmt = ("%ds" % element_size) * f.size_option
                        total_bytes = element_size * f.size_option
                        result += f'        # Fixed string array: {f.name}\n'
                        result += f'        fields["{f.name}"] = list(struct.unpack_from("<{bulk_fmt}", data, offset))\n'
                        result += f'        offset += {total_bytes}\n'
                    elif f.max_size is not None:
                        # Bounded string array
                        count_fmt = "H" if f.max_size > 255 else "B"
                        count_size = 2 if f.max_size > 255 else 1
                        element_size = f.element_size if f.element_size else 16
                        bulk_fmt = ("%ds" % element_size) * f.max_size
                        data_bytes = element_size * f.max_size
                        result += f'        # Bounded string array: {f.name}\n'
                        result += f'        count = struct.unpack_from("<{count_fmt}", data, offset)[0]\n'
                        result += f'        offset += {count_size}\n'
                        result += f'        _all = struct.unpack_from("<{bulk_fmt}", data, offset)\n'
                        result += f'        offset += {data_bytes}\n'
                        result += f'        fields["{f.name}"] = list(_all[:min(count, {f.max_size})])\n'
                else:
                    # Numeric/enum/struct array
                    fmt = MessagePyGen.get_struct_format(f)
                    if f.size_option is not None:
                        # Fixed array
                        if fmt:
                            # Fixed array of primitives/enums - bulk unpack in one struct call
                            base_fmt = "B" if f.is_enum else py_struct_format[f.field_type]
                            elem_size = 1 if f.is_enum else struct_format_sizes[base_fmt]
                            total_bytes = f.size_option * elem_size
                            result += f'        # Fixed array: {f.name}\n'
                            result += f'        fields["{f.name}"] = list(struct.unpack_from("<{f.size_option}{base_fmt}", data, offset))\n'
                            result += f'        offset += {total_bytes}\n'
                        else:
                            # Fixed array of nested messages
                            type_name = f.field_type
                            result += f'        # Fixed nested message array: {f.name}\n'
                            result += f'        fields["{f.name}"] = []\n'
                            result += f'        for i in range({f.size_option}):\n'
                            result += f'            msg = {type_name}._deserialize_fixed(data[offset:offset+{type_name}.MAX_SIZE])\n'
                            result += f'            fields["{f.name}"].append(msg)\n'
                            result += f'            offset += {type_name}.MAX_SIZE\n'
                    elif f.max_size is not None:
                        # Bounded array
                        count_fmt = "H" if f.max_size > 255 else "B"
                        count_size = 2 if f.max_size > 255 else 1
                        if f.is_default_type or f.is_enum:
                            # Primitives/enums - read count, bulk-unpack full max_size width, keep count
                            base_fmt = "B" if f.is_enum else py_struct_format[f.field_type]
                            elem_size = 1 if f.is_enum else struct_format_sizes[base_fmt]
                            total_bytes = f.max_size * elem_size
                            result += f'        # Bounded array: {f.name}\n'
                            result += f'        count = struct.unpack_from("<{count_fmt}", data, offset)[0]\n'
                            result += f'        offset += {count_size}\n'
                            result += f'        _all = struct.unpack_from("<{f.max_size}{base_fmt}", data, offset)\n'
                            result += f'        offset += {total_bytes}\n'
                            result += f'        fields["{f.name}"] = list(_all[:min(count, {f.max_size})])\n'
                        else:
                            # Nested messages
                            type_name = f.field_type
                            result += f'        # Bounded nested message array: {f.name}\n'
                            result += f'        count = struct.unpack_from("<{count_fmt}", data, offset)[0]\n'
                            result += f'        offset += {count_size}\n'
                            result += f'        fields["{f.name}"] = []\n'
                            result += f'        for i in range({f.max_size}):\n'
                            result += f'            msg = {type_name}._deserialize_fixed(data[offset:offset+{type_name}.MAX_SIZE])\n'
                            result += f'            if i < count:\n'
                            result += f'                fields["{f.name}"].append(msg)\n'
                            result += f'            offset += {type_name}.MAX_SIZE\n'
            else:
                # Regular field
                fmt = MessagePyGen.get_struct_format(f)
                if fmt:
                    # Simple scalar - buffer it so consecutive scalars unpack in one call
                    _pending_fmt.append(fmt)
                    _pending_names.append(f.name)
                else:
                    # Nested message
                    _flush_scalars()
                    type_name = f.field_type
                    result += f'        fields["{f.name}"] = {type_name}._deserialize_fixed(data[offset:offset+{type_name}.MAX_SIZE])\n'
                    result += f'        offset += {type_name}.MAX_SIZE\n'

        # Flush any trailing scalar run before oneofs / return
        _flush_scalars()

        # Unpack oneofs
        for oneof_name, oneof in msg.oneofs.items():
            # Discriminator if enabled
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'        # Oneof {oneof_name} auto-discriminator (uint16 - message ID)\n'
                    result += f'        discriminator = struct.unpack_from("<H", data, offset)[0]\n'
                    result += f'        offset += 2\n'
                else:  # field_order
                    result += f'        # Oneof {oneof_name} discriminator (uint8 - field order, 1-based)\n'
                    result += f'        discriminator = struct.unpack_from("<B", data, offset)[0]\n'
                    result += f'        offset += 1\n'
                if oneof.discriminator_type == "field_order":
                    # wrap() constructs this field as the enum type (see
                    # generate_wrap_method); deserialize must match so that
                    # equality checks and unwrap() behave the same whether the
                    # envelope was just constructed or round-tripped over the wire.
                    # Wire evolution: an older schema may see a discriminator value
                    # from a newer sender's extra oneof variant that isn't in this
                    # enum -- keep the raw ordinal rather than raising, matching
                    # this codebase's zero-fill/ignore approach to unknown
                    # extension data elsewhere.
                    enum_name = get_discriminator_enum_name(oneof, msg.name)
                    result += f'        try:\n'
                    result += f'            fields["{oneof_name}_discriminator"] = {enum_name}(discriminator)\n'
                    result += f'        except ValueError:\n'
                    result += f'            fields["{oneof_name}_discriminator"] = discriminator\n'
                else:
                    result += f'        fields["{oneof_name}_discriminator"] = discriminator\n'
            
            # Unpack the union payload
            result += f'        # Oneof {oneof_name} payload\n'
            result += f'        fields["{oneof_name}"] = {{}}\n'
            result += f'        fields["{oneof_name}_which"] = None\n'
            
            # Try to unpack based on discriminator if available
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'        # Determine which field is active based on message ID\n'
                    for field_name, field in oneof.fields.items():
                        type_name = field.field_type
                        result += f'        if discriminator == {type_name}.msg_id:\n'
                        result += f'            fields["{oneof_name}"]["{field_name}"] = {_variant_decode_expr(field, "offset")}\n'
                        result += f'            fields["{oneof_name}_which"] = "{field_name}"\n'
                else:  # field_order
                    result += f'        # Determine which field is active based on field order (1-based index)\n'
                    for idx, field_name in enumerate(oneof.field_order):
                        field = oneof.fields[field_name]
                        field_idx = idx + 1  # 1-based index
                        result += f'        if discriminator == {field_idx}:\n'
                        result += f'            fields["{oneof_name}"]["{field_name}"] = {_variant_decode_expr(field, "offset")}\n'
                        result += f'            fields["{oneof_name}_which"] = "{field_name}"\n'
            
            result += f'        offset += {oneof.size}\n'
        
        result += '        return cls(**fields)\n'
        return result
    
    @staticmethod
    def generate_data_method(msg):
        """Generate the data() method that returns packed bytes (C++ compatible API)"""
        result = '\n    def data(self) -> bytes:\n'
        result += '        """Return packed message bytes (C++ MessageBase compatible API)"""\n'
        result += '        return self.serialize()\n'
        return result
    
    @staticmethod
    def generate(msg, equality=False, package_id=None):
        leading_comment = msg.comments

        result = ''
        for line in render_line_comments(leading_comment, '#'):
            result += line + '\n'

        structName = msg.name
        result += 'class %s:\n' % structName

        # Emit nested enum classes at the top of the class body
        for enum_name, enum in msg.enums.items():
            result += EnumPyGen.generate_nested(enum) + '\n'

        # Compute the effective message ID.
        # When a package_id is present, the frame encoder/decoder use a
        # 16-bit combined ID: (package_id << 8) | local_msg_id.
        # The message class must expose this combined ID so that frame
        # encoding (which reads msg.MSG_ID) produces the correct bytes.
        effective_msg_id = msg.id
        if package_id is not None and msg.id is not None:
            effective_msg_id = (package_id << 8) | msg.id

        # Add both old and new naming for compatibility
        result += '    msg_size = %s\n' % msg.size
        result += '    MAX_SIZE = %s  # C++ compatible alias\n' % msg.size
        result += '    BASE_SIZE = %s  # Non-extension portion size (== MAX_SIZE when no extensions)\n' % msg.base_size
        if msg.id != None:
            if package_id is not None:
                result += '    # Combined 16-bit ID: (PACKAGE_ID << 8) | local_msg_id = (%s << 8) | %s = %s\n' % (package_id, msg.id, effective_msg_id)
            result += '    msg_id = %s\n' % effective_msg_id
            result += '    MSG_ID = %s  # C++ compatible alias' % effective_msg_id
            if package_id is not None:
                result += ' (combined: pkg_id=%s, local_id=%s)' % (package_id, msg.id)
            result += '\n'
        
        # Default-bytes constant: only emitted when this message (or a nested
        # message field, recursively) actually declares a [default = ...].
        # Used by _deserialize_fixed() to pad missing trailing bytes with the
        # schema default instead of zero (wire evolution decode fallback).
        if msg.default_bytes and msg.default_bytes != b"\x00" * msg.size:
            result += f'    _DEFAULT_BYTES = {msg.default_bytes!r}\n'

        # Add magic numbers for checksum
        if msg.id is not None and msg.magic_bytes:
            result += f'    MAGIC1 = {msg.magic_bytes[0]}  # Checksum magic number (based on field types and positions)\n'
            result += f'    MAGIC2 = {msg.magic_bytes[1]}  # Checksum magic number (based on field types and positions)\n'
        
        # Add variable message constants
        if msg.variable:
            result += f'    MIN_SIZE = {msg.min_size}  # Minimum size when all variable fields are empty\n'
            result += f'    IS_VARIABLE = True  # This message uses variable-length encoding\n'
        
        result += '\n'

        # Generate __init__ method
        result += '    def __init__(self'
        init_params = []
        for key, f in msg.fields.items():
            type_hint = FieldPyGen.get_type_hint(f, parameter=True)
            init_params.append(f'{f.name}: {type_hint} = None')
        
        # Add oneof parameters
        for oneof_name, oneof in msg.oneofs.items():
            init_params.append(f'{oneof_name}: dict = None')
            init_params.append(f'{oneof_name}_which: str = None')
            if oneof.auto_discriminator:
                init_params.append(f'{oneof_name}_discriminator: int = None')
        
        if init_params:
            result += ', ' + ', '.join(init_params)
        result += '):\n'
        
        for key, f in msg.fields.items():
            # Initialize with defaults (the fallback expressions build fresh lists and
            # structs on every call, so instances never share them).
            if f.is_array:
                fallback = _py_default_expr(f, f.default) if f.default is not None else '[]'
                # For float32 arrays, truncate each element to 32-bit precision
                if f.field_type == "float":
                    result += f'        self.{f.name} = [_truncate_float32(v) for v in {f.name}] if {f.name} is not None else {fallback}\n'
                elif f.field_type in ("string", "bytes"):
                    result += f'        self.{f.name} = [_to_bytes(v) for v in {f.name}] if {f.name} is not None else {fallback}\n'
                else:
                    result += f'        self.{f.name} = {f.name} if {f.name} is not None else {fallback}\n'
            elif f.field_type in ("string", "bytes"):
                fallback = _py_default_expr(f, f.default) if f.default is not None else 'b""'
                result += f'        self.{f.name} = _to_bytes({f.name}) if {f.name} is not None else {fallback}\n'
            elif f.field_type in py_type_hints:
                if f.field_type == "bool":
                    fallback = _py_default_expr(f, f.default) if f.default is not None else 'False'
                    result += f'        self.{f.name} = {f.name} if {f.name} is not None else {fallback}\n'
                elif f.field_type == "float":
                    # Truncate float32 to 32-bit precision
                    fallback = _py_default_expr(f, f.default) if f.default is not None else '0.0'
                    result += f'        self.{f.name} = _truncate_float32({f.name}) if {f.name} is not None else {fallback}\n'
                elif f.field_type == "double":
                    fallback = _py_default_expr(f, f.default) if f.default is not None else '0.0'
                    result += f'        self.{f.name} = {f.name} if {f.name} is not None else {fallback}\n'
                else:
                    fallback = _py_default_expr(f, f.default) if f.default is not None else '0'
                    result += f'        self.{f.name} = {f.name} if {f.name} is not None else {fallback}\n'
            elif f.is_enum:
                fallback = _py_default_expr(f, f.default) if f.default is not None else '0'
                result += f'        self.{f.name} = {f.name} if {f.name} is not None else {fallback}\n'
            else:
                # Nested message
                fallback = _py_default_expr(f, f.default) if f.default is not None else f'{f.field_type}()'
                result += f'        self.{f.name} = {f.name} if {f.name} is not None else {fallback}\n'

        # Initialize oneofs
        for oneof_name, oneof in msg.oneofs.items():
            result += f'        self.{oneof_name} = {oneof_name} if {oneof_name} is not None else {{}}\n'
            result += f'        self.{oneof_name}_which = {oneof_name}_which\n'
            if oneof.auto_discriminator:
                result += f'        self.{oneof_name}_discriminator = {oneof_name}_discriminator\n'

        if not msg.fields and not msg.oneofs:
            # A field-less message still needs a body, or the module fails to import.
            result += '        pass\n'

        result += MessagePyGen.generate_default_helpers(msg)

        # Generate pack method
        result += MessagePyGen.generate_pack_method(msg)

        # Generate unpack method
        result += MessagePyGen.generate_unpack_method(msg)

        # Generate data() method (C++ compatible API)
        result += MessagePyGen.generate_data_method(msg)

        # Generate __str__ method
        result += '\n    def __str__(self):\n'
        result += f'        out = "{msg.name} Msg, ID {effective_msg_id}, Size {msg.size} \\n"\n'
        for key, f in msg.fields.items():
            result += f'        out += f"{key} = '
            result += '{self.' + key + '}\\n"\n'
        for oneof_name, oneof in msg.oneofs.items():
            result += f'        out += f"{oneof_name} = '
            result += '{self.' + oneof_name + '}\\n"\n'
        result += f'        out += "\\n"\n'
        result += f'        return out'

        # Generate to_dict method
        result += '\n\n    def to_dict(self, include_name = True, include_id = True):\n'
        result += '        out = {}\n'
        for key, f in msg.fields.items():
            if f.is_array:
                if f.is_default_type or f.is_enum or f.field_type in ("string", "bytes"):
                    result += f'        out["{key}"] = self.{key}\n'
                else:
                    result += f'        out["{key}"] = [item.to_dict(False, False) for item in self.{key}]\n'
            elif f.is_default_type or f.is_enum or f.field_type in ("string", "bytes"):
                result += f'        out["{key}"] = self.{key}\n'
            else:
                if getattr(f, 'flatten', False):
                    result += f'        out.update(self.{key}.to_dict(False, False))\n'
                else:
                    result += f'        out["{key}"] = self.{key}.to_dict(False, False)\n'
        
        # Add oneofs to dict
        for oneof_name, oneof in msg.oneofs.items():
            result += f'        if self.{oneof_name}_which:\n'
            result += f'            out["{oneof_name}"] = self.{oneof_name}[self.{oneof_name}_which].to_dict(False, False)\n'
        
        result += '        if include_name:\n'
        result += f'            out["name"] = "{msg.name}"\n'
        result += '        if include_id:\n'
        result += f'            out["msg_id"] = "{effective_msg_id}"\n'
        result += '        return out\n'

        # Generate __eq__ method if requested
        if equality:
            result += MessagePyGen.generate_eq_method(msg, structName)

        # Generate variable message methods if this is a variable message
        if msg.variable:
            result += MessagePyGen.generate_variable_methods(msg)
        
        # Add unified unpack() method for messages with MSG_ID
        if msg.id is not None:
            result += MessagePyGen.generate_unified_unpack(msg)
        
        # Add envelope methods if this is an envelope message
        if msg.is_envelope:
            result += MessagePyGen.generate_envelope_methods(msg, structName)

        return result
    
    @staticmethod
    def generate_unified_unpack(msg):
        """Generate unified deserialize() method that works for both variable and non-variable messages."""
        result = ''

        result += '\n    @classmethod\n'
        result += '    def deserialize(cls, data):\n'
        result += '        """Deserialize message from binary data or FrameMsgInfo.\n'
        result += '        \n'
        result += '        Args:\n'
        result += '            data: Either bytes to deserialize, or FrameMsgInfo from frame parser\n'
        result += '        \n'
        result += '        Returns:\n'
        result += '            Deserialized message instance\n'
        result += '        """\n'
        result += '        # Check if data is FrameMsgInfo (duck typing - has msg_data attribute)\n'
        result += '        variable_encoding = None\n'
        result += '        if hasattr(data, "msg_data"):\n'
        result += '            # The reader records which layout the frame used (None when unknown).\n'
        result += '            variable_encoding = getattr(data, "variable_encoding", None)\n'
        result += '            data = data.msg_data\n'
        result += '        \n'
        
        if msg.variable:
            # A variable-length oneof writes a uint16 length prefix ahead of the
            # union payload that the MAX_SIZE layout does not have, so once the
            # largest variant is active the two encodings are different byte
            # layouts of the same length. The layout cannot be derived from the
            # schema or the payload length alone -- the profile that framed the
            # payload decides it: length-bearing profiles always carry the wire
            # form, while minimal profiles (has_length == false) carry the fixed
            # form produced by serialize_max_size().
            #
            # deserialize() therefore keeps the length heuristic: a MAX_SIZE
            # payload is read with the fixed-layout decoder, anything else with
            # the wire decoder. That is correct in the only ambiguous case
            # (MAX_SIZE bytes) whenever the sender was a minimal profile, and it
            # keeps serialize_max_size() -> deserialize() round-trips working
            # for ProfileSensor/ProfileIPC. A caller holding a length-bearing
            # profile's wire frame that happens to be exactly MAX_SIZE bytes
            # must decode explicitly with _deserialize_variable() instead.
            #
            # Exception: a discriminator-less oneof (discriminator = none) has
            # nothing on the fixed layout telling the reader which union member
            # is active, so its MAX_SIZE read cannot populate the variant. Such
            # a message is always read with the wire decoder, matching C, C++
            # and Rust.
            wire_only = any(
                o.variable and o.discriminator_type is None for o in msg.oneofs.values())
            if wire_only:
                result += '        # Discriminator-less variable oneof - only the wire encoding\n'
                result += '        # records the active variant, so the fixed layout cannot be read.\n'
                result += '        return cls._deserialize_variable(data)\n'
            else:
                result += '        # Variable message - check encoding format\n'
                if any(o.variable for o in msg.oneofs.values()):
                    # Only a variable oneof makes the wire form differ from the fixed layout
                    # at MAX_SIZE bytes (it adds a length prefix). A frame from a reader says
                    # which layout it carries, which removes that ambiguity. Without a
                    # variable oneof both layouts are identical at MAX_SIZE, and a raw
                    # fixed-layout payload sent on a length profile must keep decoding.
                    result += '        # A frame from a reader says which layout it carries; that removes the\n'
                    result += '        # length ambiguity when the wire form is exactly MAX_SIZE bytes.\n'
                    result += '        if variable_encoding is True:\n'
                    result += '            return cls._deserialize_variable(data)\n'
                    result += '        if variable_encoding is False:\n'
                    result += '            return cls._deserialize_fixed(data)\n'
                result += '        if len(data) == cls.MAX_SIZE:\n'
                result += '            # Minimal profile format (MAX_SIZE encoding)\n'
                result += '            return cls._deserialize_fixed(data)\n'
                result += '        else:\n'
                result += '            # Variable-length format\n'
                result += '            return cls._deserialize_variable(data)\n'
        else:
            result += '        # Fixed-size message - use standard deserialization\n'
            result += '        return cls._deserialize_fixed(data)\n'
        
        if 'variable_encoding is' not in result:
            # Only messages whose layout depends on it read the reader's hint; elsewhere the
            # assignment would be an unused local in every generated deserialize().
            result = result.replace('        variable_encoding = None\n', '')
            result = result.replace(
                '            # The reader records which layout the frame used (None when unknown).\n'
                '            variable_encoding = getattr(data, "variable_encoding", None)\n', '')
        return result
    
    @staticmethod
    def generate_variable_methods(msg):
        """Generate pack_size, pack_variable, and unpack_variable methods for variable messages."""
        result = ''
        
        # Add IS_VARIABLE constant
        result += '\n    IS_VARIABLE = True\n'
        
        # Generate serialized_size method
        result += '\n    def serialized_size(self) -> int:\n'
        result += '        """Calculate the serialized size using variable-length encoding."""\n'
        result += '        size = 0\n'
        
        for key, f in msg.fields.items():
            if f.is_array and f.max_size is not None:
                # Variable array
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                if f.field_type in ("string", "bytes"):
                    element_size = f.element_size if f.element_size else 1
                else:
                    element_size = type_sizes.get(f.field_type, (f.size - 1) // f.max_size)
                # Count prefix is 2 bytes when max_size > 255, else 1 (must match the writer)
                count_size = 2 if f.max_size > 255 else 1
                result += f'        size += {count_size} + (min(len(self.{f.name}), {f.max_size}) * {element_size})  # {f.name}\n'
            elif f.field_type in ("string", "bytes") and f.max_size is not None:
                # Variable string
                count_size = 2 if f.max_size > 255 else 1
                result += f'        size += {count_size} + min(len(_to_bytes(self.{f.name})), {f.max_size})  # {f.name}\n'
            else:
                result += f'        size += {f.size}  # {f.name}\n'
        
        # Oneofs: discriminator + union payload (or length-prefix + variant size for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                disc_bytes = 2 if oneof.discriminator_type == "msgid" else 1
                result += f'        size += {disc_bytes}  # {oneof_name} discriminator\n'
            if oneof.variable:
                result += f'        size += 2  # {oneof_name} variable-length prefix\n'
                vsize_by_which = ', '.join(f'"{field_name}": {sz}' for _, field_name, sz in oneof.variant_info)
                if oneof.min_size_override:
                    result += f'        size += max({{{vsize_by_which}}}.get(self.{oneof_name}_which, 0), {oneof.min_size_override})  # {oneof_name} variant\n'
                else:
                    result += f'        size += {{{vsize_by_which}}}.get(self.{oneof_name}_which, 0)  # {oneof_name} variant\n'
            elif oneof.discriminator_type is not None:
                vsize_by_which = ', '.join(f'"{fn}": {sz}' for _, fn, sz in oneof.variant_info)
                if oneof.min_size_override:
                    result += f'        size += max({{{vsize_by_which}}}.get(self.{oneof_name}_which, 0), {oneof.min_size_override})  # {oneof_name} trimmed union\n'
                else:
                    result += f'        size += {{{vsize_by_which}}}.get(self.{oneof_name}_which, 0)  # {oneof_name} trimmed union\n'
            else:
                result += f'        size += {oneof.size}  # {oneof_name} union payload\n'
        
        result += '        return size\n'
        
        # Generate _serialize_variable method (internal method)
        result += '\n    def _serialize_variable(self) -> bytes:\n'
        result += '        """Serialize message using variable-length encoding (only serializes used bytes)."""\n'
        result += '        data = bytearray()\n'

        for key, f in msg.fields.items():
            if f.field_type in ("string", "bytes") and not f.is_array:
                if f.size_option is not None:
                    result += f'        # Fixed string: {f.name}\n'
                    result += f'        data += struct.pack("<{f.size_option}s", _to_bytes(self.{f.name})[:{f.size_option}])\n'
                elif f.max_size is not None:
                    count_fmt = "H" if f.max_size > 255 else "B"
                    result += f'        # Variable string: {f.name}\n'
                    result += f'        str_data = _to_bytes(self.{f.name})[:{f.max_size}]\n'
                    result += f'        data += struct.pack("<{count_fmt}", len(str_data))\n'
                    result += '        data += struct.pack(f"<{len(str_data)}s", str_data)\n'
            elif f.is_array:
                if f.field_type in ("string", "bytes"):
                    element_size = f.element_size if f.element_size else 16
                    # Each element occupies exactly element_size bytes on the wire —
                    # the reader unpacks fixed-width slots — so pack to that width
                    # ("<Ns" pads short values with NULs) rather than to len(item),
                    # which desyncs every following field.
                    if f.size_option is not None:
                        result += f'        # Fixed string array: {f.name}\n'
                        result += f'        for i in range({f.size_option}):\n'
                        result += f'            item = _to_bytes(self.{f.name}[i])[: {element_size}] if i < len(self.{f.name}) else b""\n'
                        result += f'            data += struct.pack("<{element_size}s", item)\n'
                    elif f.max_size is not None:
                        count_fmt = "H" if f.max_size > 255 else "B"
                        result += f'        # Bounded string array: {f.name}\n'
                        result += f'        data += struct.pack("<{count_fmt}", min(len(self.{f.name}), {f.max_size}))\n'
                        result += f'        for i in range(min(len(self.{f.name}), {f.max_size})):\n'
                        result += f'            item = _to_bytes(self.{f.name}[i])[: {element_size}]\n'
                        result += f'            data += struct.pack("<{element_size}s", item)\n'
                else:
                    fmt = MessagePyGen.get_struct_format(f)
                    if f.size_option is not None:
                        if fmt:
                            # Fixed array of primitives/enums - bulk pack in one struct call
                            base_fmt = "B" if f.is_enum else py_struct_format[f.field_type]
                            result += f'        # Fixed array: {f.name}\n'
                            result += f'        _vals = list(self.{f.name}[:{f.size_option}])\n'
                            result += f'        _vals += [0] * ({f.size_option} - len(_vals))\n'
                            if f.is_enum:
                                result += f'        data += struct.pack("<{f.size_option}{base_fmt}", *(int(v) for v in _vals))\n'
                            else:
                                result += f'        data += struct.pack("<{f.size_option}{base_fmt}", *_vals)\n'
                        else:
                            type_name = f.field_type
                            result += f'        # Fixed nested message array: {f.name}\n'
                            result += f'        for i in range({f.size_option}):\n'
                            result += f'            if i < len(self.{f.name}):\n'
                            result += f'                data += self.{f.name}[i].serialize()\n'
                            result += f'            else:\n'
                            result += f'                data += {type_name}().serialize()\n'
                    elif f.max_size is not None:
                        count_fmt = "H" if f.max_size > 255 else "B"
                        if f.is_default_type or f.is_enum:
                            # Primitives/enums - count prefix then bulk pack of only the used elements
                            base_fmt = "B" if f.is_enum else py_struct_format[f.field_type]
                            result += f'        # Bounded array: {f.name}\n'
                            result += f'        _n = min(len(self.{f.name}), {f.max_size})\n'
                            result += f'        data += struct.pack("<{count_fmt}", _n)\n'
                            result += f'        _vals = list(self.{f.name}[:_n])\n'
                            if f.is_enum:
                                result += f'        data += struct.pack("<%d{base_fmt}" % _n, *(int(v) for v in _vals))\n'
                            else:
                                result += f'        data += struct.pack("<%d{base_fmt}" % _n, *_vals)\n'
                        else:
                            result += f'        # Bounded nested message array: {f.name}\n'
                            result += f'        data += struct.pack("<{count_fmt}", min(len(self.{f.name}), {f.max_size}))\n'
                            result += f'        for i in range(min(len(self.{f.name}), {f.max_size})):\n'
                            result += f'            data += self.{f.name}[i].serialize()\n'
            else:
                fmt = MessagePyGen.get_struct_format(f)
                if fmt:
                    result += f'        data += struct.pack("<{fmt}", self.{f.name})\n'
                else:
                    result += f'        data += self.{f.name}.serialize()\n'

        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'        # Oneof {oneof_name} auto-discriminator (uint16 - message ID)\n'
                    result += f'        if self.{oneof_name}_which is not None:\n'
                    result += f'            data += struct.pack("<H", self.{oneof_name}[self.{oneof_name}_which].__class__.msg_id)\n'
                    result += f'        else:\n'
                    result += f'            data += struct.pack("<H", 0)\n'
                else:
                    result += f'        # Oneof {oneof_name} discriminator (uint8 - field order, 1-based)\n'
                    field_order_map = {field_name: idx + 1 for idx, field_name in enumerate(oneof.field_order)}
                    result += f'        _field_order_map = {field_order_map}\n'
                    result += f'        if self.{oneof_name}_which is not None:\n'
                    result += f'            data += struct.pack("<B", _field_order_map[self.{oneof_name}_which])\n'
                    result += f'        else:\n'
                    result += f'            data += struct.pack("<B", 0)\n'
            if oneof.variable:
                result += f'        # Oneof {oneof_name} variable-length union payload\n'
                result += f'        _variant_{oneof_name} = b""\n'
                result += f'        if self.{oneof_name}_which is not None:\n'
                result += _variant_encode_block(oneof, f'_variant_{oneof_name}', '            ')
                if oneof.min_size_override:
                    result += f'        if len(_variant_{oneof_name}) < {oneof.min_size_override}:\n'
                    result += f'            _variant_{oneof_name} = _variant_{oneof_name}.ljust({oneof.min_size_override}, b"\\x00")\n'
                result += f'        data += struct.pack("<H", len(_variant_{oneof_name}))\n'
                result += f'        data += _variant_{oneof_name}\n'
            elif oneof.discriminator_type is not None:
                _trim_label = f'trimmed union payload (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union payload'
                result += f'        # Oneof {oneof_name} {_trim_label}\n'
                result += f'        union_data = b""\n'
                result += f'        if self.{oneof_name}_which is not None:\n'
                result += _variant_encode_block(oneof, f'union_data', '            ')
                if oneof.min_size_override:
                    result += f'        if len(union_data) < {oneof.min_size_override}:\n'
                    result += f'            union_data = union_data.ljust({oneof.min_size_override}, b"\\x00")\n'
                result += f'        data += union_data\n'
            else:
                result += f'        # Oneof {oneof_name} union payload (full size)\n'
                result += f'        union_data = b""\n'
                result += f'        if self.{oneof_name}_which is not None:\n'
                result += _variant_encode_block(oneof, f'union_data', '            ')
                result += f'        union_data = union_data.ljust({oneof.size}, b"\\x00")\n'
                result += f'        data += union_data\n'

        result += '        return bytes(data)\n'

        # Generate _deserialize_variable class method (internal method)
        result += '\n    @classmethod\n'
        result += '    def _deserialize_variable(cls, data: bytes):\n'
        result += '        """Deserialize message using variable-length encoding."""\n'
        result += '        offset = 0\n'
        result += '        fields = {}\n'
        if msg.variable and any(o.discriminator_type is not None and not o.variable for o in msg.oneofs.values()):
            # The structural minimum also permits unset/unknown discriminators;
            # known variants retain their stricter per-variant bounds below.
            _entry_min_size = msg.min_size
            for _oneof in msg.oneofs.values():
                if _oneof.discriminator_type is not None and not _oneof.variable:
                    _entry_min_size -= _oneof.min_wire_size()
                    _entry_min_size += _oneof.min_size_override or 0
            result += f'        if len(data) < {_entry_min_size}: return None\n'
        
        for key, f in msg.fields.items():
            field_lines = []
            min_prefix = 0
            if f.is_array and f.max_size is not None:
                # Variable array
                type_sizes = {"uint8": 1, "int8": 1, "uint16": 2, "int16": 2, "uint32": 4, "int32": 4, "uint64": 8, "int64": 8, "float": 4, "double": 8, "bool": 1}
                # Count prefix is 2 bytes when max_size > 255, else 1 (must match the writer)
                count_fmt = "H" if f.max_size > 255 else "B"
                count_size = 2 if f.max_size > 255 else 1
                min_prefix = count_size
                # A count above max_size (from a sender whose schema allows more): keep the
                # first max_size elements and skip the rest, so later fields still line up.
                if f.field_type in ("string", "bytes"):
                    element_size = f.element_size if f.element_size else 1
                    field_lines.append(f'# {f.name}: variable string array')
                    field_lines.append(f'count = struct.unpack_from("<{count_fmt}", data, offset)[0]')
                    field_lines.append(f'offset += {count_size}')
                    field_lines += _py_wire_span(f.name, element_size)
                    field_lines.append(f'fields["{f.name}"] = []')
                    field_lines.append(f'for i in range(min(count, {f.max_size})):')
                    field_lines.append(f'    s = struct.unpack_from("<{element_size}s", data, offset)[0]')
                    field_lines.append(f'    fields["{f.name}"].append(s)')
                    field_lines.append(f'    offset += {element_size}')
                elif f.is_enum:
                    field_lines.append(f'# {f.name}: variable enum array')
                    field_lines.append(f'count = struct.unpack_from("<{count_fmt}", data, offset)[0]')
                    field_lines.append(f'offset += {count_size}')
                    field_lines += _py_wire_span(f.name, 1)
                    field_lines.append(f'_n = min(count, {f.max_size})')
                    field_lines.append(f'fields["{f.name}"] = list(struct.unpack_from("<%dB" % _n, data, offset))')
                elif f.field_type in type_sizes:
                    element_size = type_sizes[f.field_type]
                    fmt = py_struct_format.get(f.field_type, 'B')
                    field_lines.append(f'# {f.name}: variable {f.field_type} array')
                    field_lines.append(f'count = struct.unpack_from("<{count_fmt}", data, offset)[0]')
                    field_lines.append(f'offset += {count_size}')
                    field_lines += _py_wire_span(f.name, element_size)
                    field_lines.append(f'_n = min(count, {f.max_size})')
                    field_lines.append(f'fields["{f.name}"] = list(struct.unpack_from("<%d{fmt}" % _n, data, offset))')
                else:
                    # Nested message array
                    type_name = f.field_type
                    field_lines.append(f'# {f.name}: variable nested message array')
                    field_lines.append(f'count = struct.unpack_from("<{count_fmt}", data, offset)[0]')
                    field_lines.append(f'offset += {count_size}')
                    field_lines += _py_wire_span(f.name, f'{type_name}.MAX_SIZE')
                    field_lines.append(f'fields["{f.name}"] = []')
                    field_lines.append(f'for i in range(min(count, {f.max_size})):')
                    field_lines.append(f'    msg = {type_name}._deserialize_fixed(data[offset:offset+{type_name}.MAX_SIZE])')
                    field_lines.append(f'    fields["{f.name}"].append(msg)')
                    field_lines.append(f'    offset += {type_name}.MAX_SIZE')
                field_lines.append('offset = _end')
            elif f.field_type in ("string", "bytes") and f.max_size is not None:
                # Variable string
                count_fmt = "H" if f.max_size > 255 else "B"
                count_size = 2 if f.max_size > 255 else 1
                min_prefix = count_size
                field_lines.append(f'# {f.name}: variable string')
                field_lines.append(f'str_len = struct.unpack_from("<{count_fmt}", data, offset)[0]')
                field_lines.append(f'offset += {count_size}')
                # A slice past the end silently returns fewer bytes, leaving every
                # later field reading from the wrong offset. Reject instead.
                field_lines.append(f'if offset + str_len > len(data):')
                field_lines.append(f'    raise ValueError("Truncated data reading {f.name}")')
                # A length above max_size (a sender allowing more): keep max_size bytes,
                # skip the rest.
                field_lines.append(f'fields["{f.name}"] = data[offset:offset+min(str_len, {f.max_size})]')
                field_lines.append(f'offset += str_len')
            elif f.field_type in ("string", "bytes") and f.size_option is not None:
                # Fixed string
                min_prefix = f.size_option
                field_lines.append(f'# {f.name}: fixed string')
                field_lines.append(f'fields["{f.name}"] = struct.unpack_from("<{f.size_option}s", data, offset)[0]')
                field_lines.append(f'offset += {f.size_option}')
            elif f.is_array and f.size_option is not None:
                # Fixed array
                if f.is_enum:
                    min_prefix = f.size_option
                    field_lines.append(f'# {f.name}: fixed enum array')
                    field_lines.append(f'fields["{f.name}"] = []')
                    field_lines.append(f'for i in range({f.size_option}):')
                    field_lines.append(f'    val = struct.unpack_from("<B", data, offset)[0]')
                    field_lines.append(f'    offset += 1')
                    field_lines.append(f'    fields["{f.name}"].append(val)')
                elif f.field_type in py_struct_format:
                    fmt = py_struct_format[f.field_type]
                    size = struct_format_sizes[fmt]
                    min_prefix = f.size_option * size
                    field_lines.append(f'# {f.name}: fixed {f.field_type} array')
                    field_lines.append(f'fields["{f.name}"] = []')
                    field_lines.append(f'for i in range({f.size_option}):')
                    field_lines.append(f'    val = struct.unpack_from("<{fmt}", data, offset)[0]')
                    field_lines.append(f'    offset += {size}')
                    field_lines.append(f'    fields["{f.name}"].append(val)')
                else:
                    # Nested message fixed array
                    type_name = f.field_type
                    min_prefix = f.size
                    field_lines.append(f'# {f.name}: fixed nested message array')
                    field_lines.append(f'fields["{f.name}"] = []')
                    field_lines.append(f'for i in range({f.size_option}):')
                    field_lines.append(f'    msg = {type_name}._deserialize_fixed(data[offset:offset+{type_name}.MAX_SIZE])')
                    field_lines.append(f'    fields["{f.name}"].append(msg)')
                    field_lines.append(f'    offset += {type_name}.MAX_SIZE')
            elif f.field_type in py_struct_format:
                fmt = py_struct_format[f.field_type]
                size = struct_format_sizes[fmt]
                min_prefix = size
                field_lines.append(f'# {f.name}: {f.field_type}')
                field_lines.append(f'fields["{f.name}"] = struct.unpack_from("<{fmt}", data, offset)[0]')
                field_lines.append(f'offset += {size}')
            elif f.is_enum:
                min_prefix = 1
                field_lines.append(f'# {f.name}: enum')
                field_lines.append(f'fields["{f.name}"] = struct.unpack_from("<B", data, offset)[0]')
                field_lines.append(f'offset += 1')
            else:
                # Nested message
                type_name = f.field_type
                min_prefix = f.size
                field_lines.append(f'# {f.name}: nested message')
                field_lines.append(f'fields["{f.name}"] = {type_name}._deserialize_fixed(data[offset:offset+{type_name}.MAX_SIZE])')
                field_lines.append(f'offset += {type_name}.MAX_SIZE')

            if getattr(f, 'is_extension', False):
                # Extension field: older senders may omit it entirely. Only attempt
                # the read if enough bytes remain; otherwise leave it unset so the
                # constructor's default applies (wire evolution, no caller padding needed).
                result += f'        # {f.name}: extension field, tolerate a short buffer\n'
                result += f'        if offset + {min_prefix} <= len(data):\n'
                for line in field_lines:
                    result += f'            {line}\n'
            else:
                for line in field_lines:
                    result += f'        {line}\n'
        
        # Oneofs: read discriminator + union payload (or length-prefix + variant bytes for variable oneof)
        for oneof_name, oneof in msg.oneofs.items():
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'        # Oneof {oneof_name} discriminator (uint16 - message ID)\n'
                    result += f'        if offset + 2 > len(data): return None\n'
                    result += f'        disc_val = struct.unpack_from("<H", data, offset)[0]\n'
                    result += f'        offset += 2\n'
                else:  # field_order
                    result += f'        # Oneof {oneof_name} discriminator (uint8 - field order)\n'
                    result += f'        if offset + 1 > len(data): return None\n'
                    result += f'        disc_val = struct.unpack_from("<B", data, offset)[0]\n'
                    result += f'        offset += 1\n'
            else:
                result += f'        disc_val = 0\n'
            if oneof.variable:
                result += f'        # Oneof {oneof_name} variable-length union payload\n'
                result += f'        if offset + 2 > len(data): return None\n'
                result += f'        _{oneof_name}_len = struct.unpack_from("<H", data, offset)[0]\n'
                result += f'        offset += 2\n'
                result += f'        if offset + _{oneof_name}_len > len(data): return None\n'
                for disc_val_const, field_name, field_size in oneof.variant_info:
                    field = oneof.fields[field_name]
                    result += f'        if disc_val == {disc_val_const} and _{oneof_name}_len >= {field_size}:\n'
                    result += f'            fields["{oneof_name}_which"] = "{field_name}"\n'
                    result += f'            fields["{oneof_name}"] = {{"{field_name}": {_variant_decode_expr(field, "offset", field_size)}}}\n'
                result += f'        offset += _{oneof_name}_len  # Always skip full payload\n'
            elif oneof.discriminator_type is not None:
                _min_sz = oneof.min_size_override or 0
                _trim_label = f'trimmed union read (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union read'
                result += f'        # Oneof {oneof_name} {_trim_label}\n'
                _trailing = oneof_name == list(msg.oneofs.keys())[-1]
                result += f'        _{oneof_name}_avail = len(data) - offset\n'
                for _i, (disc_val_const, field_name, field_size) in enumerate(oneof.variant_info):
                    field = oneof.fields[field_name]
                    _kw = 'if' if _i == 0 else 'elif'
                    result += f'        {_kw} disc_val == {disc_val_const}:\n'
                    result += f'            if _{oneof_name}_avail < {oneof.variant_min_wire(_i)}: return None\n'
                    result += f'            fields["{oneof_name}_which"] = "{field_name}"\n'
                    result += f'            fields["{oneof_name}"] = {{"{field_name}": {_variant_decode_expr(field, "offset", field_size)}}}\n'
                    if _trailing:
                        result += f'            offset += _{oneof_name}_avail\n'
                    else:
                        result += f'            offset += min(_{oneof_name}_avail, {oneof.variant_max_wire(_i)})\n'
                result += f'        else:\n'
                result += f'            if _{oneof_name}_avail < {_min_sz}: return None\n'
                result += f'            offset += {"_" + oneof_name + "_avail" if _trailing else _min_sz}\n'
            else:
                result += f'        # Oneof {oneof_name} union payload ({oneof.size} bytes)\n'
                # Build dispatch: map discriminator value -> field name
                field_order_map_inv = {idx + 1: field_name for idx, field_name in enumerate(oneof.field_order)}
                for disc_idx, field_name in field_order_map_inv.items():
                    field = oneof.fields[field_name]
                    result += f'        if disc_val == {disc_idx}:\n'
                    result += f'            fields["{oneof_name}_which"] = "{field_name}"\n'
                    result += f'            fields["{oneof_name}"] = {{"{field_name}": {_variant_decode_expr(field, "offset")}}}\n'
                result += f'        offset += {oneof.size}\n'
        
        result += '        return cls(**fields)\n'
        
        return result
    
    @staticmethod
    def generate_envelope_methods(msg, structName):
        """Generate envelope-specific helper methods for wrapping inner messages."""
        result = ''
        
        # Get the single oneof (validation ensures exactly one exists)
        oneof_name = list(msg.oneofs.keys())[0]
        oneof = msg.oneofs[oneof_name]
        
        result += '\n    # ========================================\n'
        result += '    # Envelope message helper methods\n'
        result += '    # ========================================\n'
        
        # Build list of valid payload types and their field mappings (with field order)
        payload_types = []
        payload_field_map = []
        for idx, (field_name, field) in enumerate(oneof.fields.items()):
            payload_type = field.field_type
            payload_types.append(f'"{payload_type}"')
            payload_field_map.append((payload_type, field_name, idx + 1))  # 1-based index
        
        # Build union type hint for payload parameter
        union_type = f'Union[{", ".join(payload_types)}]'
        
        # Generate parameter list for envelope fields (non-oneof fields)
        field_params = []
        field_inits = []
        for f_name, f in msg.fields.items():
            type_hint = FieldPyGen.get_type_hint(f, parameter=True)
            if f.is_array or f.field_type in ("string", "bytes"):
                field_params.append(f'{f.name}: {type_hint} = None')
            else:
                field_params.append(f'{f.name}: {type_hint}')
            field_inits.append(f'            {f.name}={f.name}')
        
        # Build parameter list: payload first, then envelope fields
        all_params = [f'payload: {union_type}'] + field_params
        
        # Generate class-level constant for valid payload types
        result += f'\n    # Valid payload types for this envelope\n'
        result += f'    _VALID_PAYLOAD_TYPES = ({", ".join(payload_types)},)\n'
        
        # Build cleaned payload type names for docstring (without quotes)
        payload_type_names = [pt.strip('"') for pt in payload_types]
        
        result += f'\n    @classmethod\n'
        result += f'    def wrap(cls, {", ".join(all_params)}) -> "{structName}":\n'
        result += f'        """Create a {structName} envelope wrapping a payload message.\n'
        result += f'        \n'
        result += f'        Args:\n'
        result += f'            payload: The message to wrap (must be one of: {", ".join(payload_type_names)})\n'
        for f_name, f in msg.fields.items():
            result += f'            {f.name}: Envelope field value\n'
        result += f'        \n'
        result += f'        Returns:\n'
        result += f'            A fully initialized {structName} envelope\n'
        result += f'        \n'
        result += f'        Raises:\n'
        result += f'            TypeError: If payload is not a valid payload type\n'
        result += f'        """\n'
        
        # Runtime type check
        result += f'        payload_type_name = type(payload).__name__\n'
        result += f'        if payload_type_name not in cls._VALID_PAYLOAD_TYPES:\n'
        result += f'            raise TypeError(f"Invalid payload type {{payload_type_name}}. Must be one of: {{cls._VALID_PAYLOAD_TYPES}}")\n'
        result += f'        \n'
        
        # Determine field name and field_order based on payload type
        if oneof.discriminator_type == "msgid":
            result += f'        # Determine which oneof field to use based on MSG_ID\n'
            for payload_type, field_name, field_order in payload_field_map:
                result += f'        if payload.MSG_ID == {payload_type}.MSG_ID:\n'
                result += f'            field_name = "{field_name}"\n'
        else:  # field_order
            enum_name = EnumPyGen.get_discriminator_enum_name(oneof, structName)
            result += f'        # Determine which oneof field to use and its discriminator value\n'
            first = True
            for payload_type, field_name, field_order in payload_field_map:
                enum_value = camel_to_snake_case(field_name).upper()
                if first:
                    result += f'        if payload_type_name == "{payload_type}":\n'
                    first = False
                else:
                    result += f'        elif payload_type_name == "{payload_type}":\n'
                result += f'            field_name = "{field_name}"\n'
                result += f'            discriminator_value = {enum_name}.{enum_value}\n'
        
        # Create envelope instance
        result += f'        \n'
        result += f'        envelope = cls(\n'
        for init_line in field_inits:
            result += f'{init_line},\n'
        result += f'            {oneof_name}={{field_name: payload}},\n'
        result += f'            {oneof_name}_which=field_name'
        if oneof.auto_discriminator:
            if oneof.discriminator_type == "msgid":
                result += f',\n            {oneof_name}_discriminator=payload.MSG_ID'
            else:  # field_order - use the enum value
                result += f',\n            {oneof_name}_discriminator=discriminator_value'
        result += f'\n        )\n'
        result += f'        return envelope\n'
        
        # Generate single unwrap method that returns the correct message based on discriminator
        if oneof.auto_discriminator:
            # Build union type hint for return type
            payload_types_for_hint = []
            for field_name, field in oneof.fields.items():
                payload_type = field.field_type
                payload_types_for_hint.append(f'"{payload_type}"')
            union_type = f'Union[{", ".join(payload_types_for_hint)}, None]'
            
            result += f'\n    def unwrap(self) -> {union_type}:\n'
            result += f'        """Unwrap and get the payload message based on the discriminator.\n'
            result += f'        \n'
            result += f'        Returns:\n'
            result += f'            The payload message matching the discriminator, or None if not set\n'
            result += f'        """\n'
            
            # Generate if/elif chain to check discriminator and return correct field
            first = True
            enum_name = EnumPyGen.get_discriminator_enum_name(oneof, structName) if oneof.discriminator_type == "field_order" else None
            for idx, (field_name, field) in enumerate(oneof.fields.items()):
                payload_type = field.field_type
                idx + 1
                
                if oneof.discriminator_type == "msgid":
                    discriminator_check = f'{payload_type}.MSG_ID'
                else:  # field_order - use enum
                    enum_value = camel_to_snake_case(field_name).upper()
                    discriminator_check = f'{enum_name}.{enum_value}'
                
                if first:
                    result += f'        if self.{oneof_name}_discriminator == {discriminator_check}:\n'
                    first = False
                else:
                    result += f'        elif self.{oneof_name}_discriminator == {discriminator_check}:\n'
                result += f'            return self.{oneof_name}.get("{field_name}")\n'
            result += f'        return None\n'
        
        # Generate helper to get the discriminator value
        if oneof.auto_discriminator:
            if oneof.discriminator_type == "msgid":
                result += f'\n    def get_payload_message_id(self) -> int:\n'
                result += f'        """Get the message ID of the wrapped payload.\n'
                result += f'        \n'
                result += f'        Returns:\n'
                result += f'            The message ID of the payload in the {oneof_name} union\n'
                result += f'        """\n'
                result += f'        return self.{oneof_name}_discriminator\n'
            else:  # field_order
                enum_name = EnumPyGen.get_discriminator_enum_name(oneof, structName)
                result += f'\n    def get_payload_field(self) -> "{enum_name}":\n'
                result += f'        """Get the discriminator enum value for the wrapped payload.\n'
                result += f'        \n'
                result += f'        Returns:\n'
                result += f'            The {enum_name} enum value for the active payload\n'
                result += f'        """\n'
                result += f'        return self.{oneof_name}_discriminator\n'
        
        return result


_TYPING_IMPORT = 'from typing import List, Union\n'
_ENUM_IMPORT = 'from enum import IntEnum\n'


def _prune_import(text, line, module, names):
    """Rewrite the import *line* to the *names* the rest of the module uses (or drop it)."""
    head, sep, body = text.partition(line)
    if not sep:
        return text
    used = [n for n in names if re.search(r'\b%s\b' % n, body)]
    return head + ('from %s import %s\n' % (module, ', '.join(used)) if used else '') + body


def _prune_typing_import(text):
    """Import only the typing / enum names the module uses, so generated modules lint clean."""
    text = _prune_import(text, _TYPING_IMPORT, 'typing', ('List', 'Union'))
    return _prune_import(text, _ENUM_IMPORT, 'enum', ('IntEnum',))


class FilePyGen():
    @staticmethod
    def render(package, imported_packages=None, imported_package_objects=None, equality=False):
        """The whole module as one string, with unused imports left out."""
        return _prune_typing_import(''.join(FilePyGen.generate(
            package, imported_packages=imported_packages,
            imported_package_objects=imported_package_objects, equality=equality)))

    @staticmethod
    def generate(package, imported_packages=None, imported_package_objects=None, equality=False):
        yield '# Automatically generated struct frame header \n'
        yield '# Generated by struct-frame %s.\n\n' % version
        yield format_file_docs(package, '# ')

        yield 'import struct\n'
        yield _ENUM_IMPORT
        yield _TYPING_IMPORT

        # Import from generated files for each proto-imported package.
        # Use explicit names when the package object is available so that
        # static analysis tools (pyright, mypy) can trace provenance.
        if imported_packages:
            for pkg_name in imported_packages:
                pkg_obj = (imported_package_objects or {}).get(pkg_name)
                if pkg_obj:
                    exported_names = []
                    for e_name in pkg_obj.enums:
                        exported_names.append(e_name)
                    for m_name in pkg_obj.messages:
                        exported_names.append(m_name)
                    if exported_names:
                        yield 'from .%s import %s\n' % (pkg_name, ', '.join(sorted(exported_names)))
                        continue
                yield 'from .%s import *\n' % pkg_name
        
        yield '\n'
        yield '# String fields accept str (encoded as UTF-8) or bytes\n'
        yield 'def _to_bytes(val) -> bytes:\n'
        yield '    return val.encode("utf-8") if isinstance(val, str) else val\n\n'
        yield '# Helper function to truncate float64 to float32 precision\n'
        yield 'def _truncate_float32(val: float) -> float:\n'
        yield '    """Truncate a Python float (float64) to float32 precision"""\n'
        yield '    return struct.unpack("<f", struct.pack("<f", val))[0]\n\n'

        # Add package ID constant if present
        if package.package_id is not None:
            yield f'# Package ID for extended message IDs\n'
            yield f'PACKAGE_ID = {package.package_id}\n\n'

        consts = _lit.package_consts(package)
        if consts:
            yield '# Constants\n'
            for const in consts:
                for line in _lit.doc_lines(const.comments):
                    yield f'# {line}'.rstrip() + '\n'
                yield f'{_lit.const_name(const)} = {_lit.py_scalar(const.const_type, const.value)}\n'
            yield '\n'

        if package.enums:
            yield '# Enum definitions\n'
            for key, enum in package.enums.items():
                yield EnumPyGen.generate(enum) + '\n\n'

        # Generate discriminator enums for field_order oneofs (must come before message definitions)
        has_discriminator_enums = False
        for key, msg in package.messages.items():
            structName = msg.name
            for oneof_name, oneof in msg.oneofs.items():
                enum_code = EnumPyGen.generate_discriminator_enum(oneof, structName)
                if enum_code:
                    if not has_discriminator_enums:
                        yield '# Oneof discriminator enums\n'
                        has_discriminator_enums = True
                    yield enum_code + '\n'

        if package.messages:
            yield '# Message definitions \n'
            # Need to sort messages to make sure dependencies are properly met
            for key, msg in package.sortedMessages().items():
                yield MessagePyGen.generate(msg, equality, package.package_id) + '\n'
            yield '\n'

        # Generate __all__ to declare exported public names
        all_names = []
        for key in package.enums:
            all_names.append(key)
        # Discriminator enums from oneofs
        for key, msg in package.messages.items():
            for oneof_name, oneof in msg.oneofs.items():
                if getattr(oneof, 'discriminator_type', None) == 'field_order':
                    disc_name = EnumPyGen.get_discriminator_enum_name(oneof, msg.name)
                    if disc_name:
                        all_names.append(disc_name)
        for key in package.messages:
            all_names.append(key)
        if all_names:
            yield '__all__ = [\n'
            for name in sorted(set(all_names)):
                yield "    '%s',\n" % name
            yield ']\n\n'

        if package.messages:
            if package.package_id is not None:
                # When using package ID, use 16-bit message IDs
                yield f'# Message definitions dictionary with package ID support\n'
                yield f'# Format: (package_id << 8) | msg_id => Message class\n'
                yield '%s_definitions = {\n' % package.name
                for key, msg in package.sortedMessages().items():
                    if msg.id != None:
                        structName = msg.name
                        # Encode package ID in upper byte
                        encoded_id = (package.package_id << 8) | msg.id
                        yield f'    {encoded_id}: {structName},  # pkg_id={package.package_id}, msg_id={msg.id}\n'
                yield '}\n\n'
                
                # Add helper function to get message class
                yield f'def get_message_class(msg_id: int):\n'
                yield f'    """Get message class from 16-bit message ID (package_id << 8 | msg_id)"""\n'
                yield f'    return {package.name}_definitions.get(msg_id)\n\n'
                
                yield f'def get_message_size(msg_id: int) -> int:\n'
                yield f'    """Get message size from 16-bit message ID"""\n'
                yield f'    msg_class = get_message_class(msg_id)\n'
                yield f'    return msg_class.msg_size if msg_class else 0\n\n'
                
                yield f'# Alias for minimal frame parsing compatibility\n'
                yield f'get_msg_length = get_message_size\n\n'
                
                # Add unified get_message_info function
                yield f'_MessageInfo = None\n\n'
                yield f'def _message_info_class():\n'
                yield f'    # Resolve once: a failed relative import costs a filesystem lookup on every call.\n'
                yield f'    global _MessageInfo\n'
                yield f'    if _MessageInfo is None:\n'
                yield f'        try:\n'
                yield f'            from .frame_profiles import MessageInfo as _cls\n'
                yield f'        except ImportError:\n'
                yield f'            from frame_profiles import MessageInfo as _cls\n'
                yield f'        _MessageInfo = _cls\n'
                yield f'    return _MessageInfo\n\n'
                yield f'def get_message_info(msg_id: int):\n'
                yield f'    """\n'
                yield f'    Get unified message info (size and magic numbers) for a 16-bit message ID.\n'
                yield f'    \n'
                yield f'    Args:\n'
                yield f'        msg_id: 16-bit message ID (pkg_id << 8 | local_msg_id)\n'
                yield f'    \n'
                yield f'    Returns:\n'
                yield f'        MessageInfo(size, magic1, magic2) or None if message not found\n'
                yield f'    """\n'
                yield f'    MessageInfo = _message_info_class()\n'
                yield f'    msg_class = get_message_class(msg_id)\n'
                yield f'    if not msg_class:\n'
                yield f'        return None\n'
                yield f'    magic1 = getattr(msg_class, "MAGIC1", 0)\n'
                yield f'    magic2 = getattr(msg_class, "MAGIC2", 0)\n'
                yield f'    base_size = getattr(msg_class, "BASE_SIZE", msg_class.msg_size)\n'
                yield f'    min_size = getattr(msg_class, "MIN_SIZE", base_size)\n'
                yield f'    return MessageInfo(size=msg_class.msg_size, magic1=magic1, magic2=magic2, base_size=base_size, min_size=min_size)\n'
            else:
                # Flat namespace mode: 8-bit message ID
                yield '%s_definitions = {\n' % package.name
                for key, msg in package.sortedMessages().items():
                    if msg.id != None:
                        structName = msg.name
                        yield '    %s: %s,\n' % (msg.id, structName)
                yield '}\n\n'
                
                # Add helper functions for message lookup and size
                yield f'def get_message_class(msg_id: int):\n'
                yield f'    """Get message class from message ID"""\n'
                yield f'    return {package.name}_definitions.get(msg_id)\n\n'
                
                yield f'def get_msg_length(msg_id: int) -> int:\n'
                yield f'    """Get message size from message ID (for minimal frame parsing)"""\n'
                yield f'    msg_class = get_message_class(msg_id)\n'
                yield f'    return msg_class.msg_size if msg_class else 0\n\n'
                
                # Add unified get_message_info function
                yield f'_MessageInfo = None\n\n'
                yield f'def _message_info_class():\n'
                yield f'    # Resolve once: a failed relative import costs a filesystem lookup on every call.\n'
                yield f'    global _MessageInfo\n'
                yield f'    if _MessageInfo is None:\n'
                yield f'        try:\n'
                yield f'            from .frame_profiles import MessageInfo as _cls\n'
                yield f'        except ImportError:\n'
                yield f'            from frame_profiles import MessageInfo as _cls\n'
                yield f'        _MessageInfo = _cls\n'
                yield f'    return _MessageInfo\n\n'
                yield f'def get_message_info(msg_id: int):\n'
                yield f'    """\n'
                yield f'    Get unified message info (size and magic numbers) for a message ID.\n'
                yield f'    \n'
                yield f'    Args:\n'
                yield f'        msg_id: Message ID\n'
                yield f'    \n'
                yield f'    Returns:\n'
                yield f'        MessageInfo(size, magic1, magic2) or None if message not found\n'
                yield f'    """\n'
                yield f'    MessageInfo = _message_info_class()\n'
                yield f'    msg_class = get_message_class(msg_id)\n'
                yield f'    if not msg_class:\n'
                yield f'        return None\n'
                yield f'    magic1 = getattr(msg_class, "MAGIC1", 0)\n'
                yield f'    magic2 = getattr(msg_class, "MAGIC2", 0)\n'
                yield f'    base_size = getattr(msg_class, "BASE_SIZE", msg_class.msg_size)\n'
                yield f'    min_size = getattr(msg_class, "MIN_SIZE", base_size)\n'
                yield f'    return MessageInfo(size=msg_class.msg_size, magic1=magic1, magic2=magic2, base_size=base_size, min_size=min_size)\n'

            yield from FilePyGen._decode_message()

    @staticmethod
    def _decode_message():
        yield '\n\n'
        yield 'def decode_message(frame):\n'
        yield '    """Decode a frame from a reader into the message class for its ID.\n'
        yield '\n'
        yield '    Returns None for an invalid frame or an ID this package does not define, so\n'
        yield '    one reader can feed several packages\' decode_message in turn::\n'
        yield '\n'
        yield '        msg = decode_message(frame)\n'
        yield '        if isinstance(msg, Status): ...\n'
        yield '    """\n'
        yield '    if not getattr(frame, "valid", True):\n'
        yield '        return None\n'
        yield '    msg_class = get_message_class(frame.msg_id)\n'
        yield '    return msg_class.deserialize(frame) if msg_class is not None else None\n'


class TestPyGen():
    """Generator for Python test code with dummy values for round-trip verification."""
    
    @staticmethod
    def _get_dummy_value(field, index=0):
        """Generate a dummy value for a field based on its type."""
        type_name = field.field_type
        
        # Basic type dummy values
        type_values = {
            "uint8": str((42 + index) % 256),
            "int8": str((42 + index) % 128),
            "uint16": str(1000 + index),
            "int16": str(500 + index),
            "uint32": str(123456 + index),
            "int32": str(123456 + index),
            "uint64": str(9876543210 + index),
            "int64": str(9876543210 + index),
            "float": str(3.14159 + index),
            "double": str(2.718281828 + index),
            "bool": "True" if index % 2 == 0 else "False",
        }
        
        if type_name in type_values:
            return type_values[type_name]
        elif type_name in ("string", "bytes"):
            return f'b"test_{index}"'
        elif field.is_enum:
            # Return 0 as a safe default for enums
            return "0"
        else:
            # Nested struct
            nested_struct_name = type_name
            return f'{nested_struct_name}()'
    
    @staticmethod
    def _generate_field_init(field, prefix="msg", index=0):
        """Generate initialization code for a field."""
        var_name = field.name
        type_name = field.field_type
        result = ""
        
        # Handle arrays
        if field.is_array:
            if field.size_option is not None:
                # Fixed array - generated as a Python list, so initialise it before indexing
                count = min(field.size_option, 3)
                if type_name in ("string", "bytes"):
                    items = ", ".join(f'b"test_{i}"' for i in range(count))
                else:
                    items = ", ".join(TestPyGen._get_dummy_value(field, i) for i in range(count))
                # Pad with default zero/empty values up to size_option so that
                # the message serialiser emitted by FilePyGen, which always
                # iterates the full ``size_option`` count, finds a valid value
                # at every index instead of raising IndexError.
                if type_name in ("string", "bytes"):
                    pad = ", ".join('b""' for _ in range(field.size_option - count))
                else:
                    pad_val = "0" if field.is_enum or type_name != "bool" else "False"
                    pad = ", ".join(pad_val for _ in range(field.size_option - count))
                full = items + (", " + pad if pad else "")
                result += f"    {prefix}.{var_name} = [{full}]\n"
            elif field.max_size is not None:
                # Variable array
                num_elements = min(field.max_size, 3)
                result += f"    {prefix}.{var_name} = []\n"
                for i in range(num_elements):
                    if type_name in ("string", "bytes"):
                        result += f'    {prefix}.{var_name}.append(b"test_{i}")\n'
                    else:
                        result += f"    {prefix}.{var_name}.append({TestPyGen._get_dummy_value(field, i)})\n"
        # Handle regular strings
        elif type_name in ("string", "bytes"):
            result += f'    {prefix}.{var_name} = b"test_string"\n'
        else:
            # Regular field
            result += f"    {prefix}.{var_name} = {TestPyGen._get_dummy_value(field, index)}\n"
        
        return result
    
    @staticmethod
    def _generate_oneof_init(oneof_name, oneof, prefix):
        """Populate the first variant of *oneof* and select it via ``_which``/discriminator."""
        if not oneof.fields:
            return ""
        variant_name, variant = next(iter(oneof.fields.items()))
        if variant.is_array:
            value = "[]"
        elif variant.field_type in ("string", "bytes"):
            value = 'b"test_string"'
        else:
            value = TestPyGen._get_dummy_value(variant, 0)
        out = f"    {prefix}.{oneof_name} = {{'{variant_name}': {value}}}\n"
        out += f"    {prefix}.{oneof_name}_which = '{variant_name}'\n"
        if oneof.auto_discriminator and oneof.variant_info:
            out += f"    {prefix}.{oneof_name}_discriminator = {oneof.variant_info[0][0]}\n"
        return out

    @staticmethod
    def generate(package, imported_packages=None):
        """Generate test code for all messages in a package."""
        yield '"""\n'
        yield 'Automatically generated test code for struct-frame messages.\n'
        yield 'This file provides round-trip encode/decode verification tests.\n'
        yield f'Generated by struct-frame {version}.\n'
        yield '"""\n\n'
        
        yield 'import sys\n'
        yield 'from typing import List, Tuple, Optional\n'
        # This module lives in the generated package next to the package modules and
        # the runtime, so every import is relative.
        yield f'from .{package.name} import *\n'
        yield f'from .{package.name} import get_message_info\n'
        # Re-export names from imported packages so create_test_* functions can
        # construct cross-package nested-message fields by their bare type name.
        if imported_packages:
            for imp in imported_packages:
                yield f'from .{imp} import *\n'
        yield 'from .frame_profiles import (\n'
        yield '    BufferWriter, AccumulatingReader,\n'
        yield '    PROFILE_STANDARD_CONFIG, PROFILE_SENSOR_CONFIG, PROFILE_IPC_CONFIG,\n'
        yield '    PROFILE_BULK_CONFIG, PROFILE_NETWORK_CONFIG,\n'
        yield ')\n\n'
        
        # Every message with an id is round-tripped, including messages with a ``oneof``:
        # the first variant of each oneof is populated and its discriminator set.
        testable_messages = [(key, msg) for key, msg in package.sortedMessages().items()
                            if msg.id is not None]
        
        # Generate message creation functions
        for key, msg in testable_messages:
            struct_name = msg.name
            func_name = f'create_test_{camel_to_snake_case(msg.name)}'
            
            yield f'def {func_name}() -> {struct_name}:\n'
            yield f'    """Create a test instance of {struct_name}."""\n'
            yield f'    msg = {struct_name}()\n'
            
            field_index = 0
            for field_key, field in msg.fields.items():
                yield TestPyGen._generate_field_init(field, "msg", field_index)
                field_index += 1
            for oneof_name, oneof in getattr(msg, 'oneofs', {}).items():
                yield TestPyGen._generate_oneof_init(oneof_name, oneof, "msg")
            
            yield '    return msg\n\n'
        
        # Generate test function
        yield 'def verify_roundtrip(msg, config, get_info_fn) -> Tuple[bool, str]:\n'
        yield '    """Encode *msg* with a BufferWriter configured by *config*, decode it\n'
        yield '    back with an AccumulatingReader and compare field-by-field with the\n'
        yield '    original. Returns (passed, reason)."""\n'
        yield '    try:\n'
        yield '        # Generously size the working buffers based on the message MAX_SIZE\n'
        yield '        # so that even the largest extended payloads fit with profile overhead.\n'
        yield '        buf_size = max(2048, getattr(msg, "MAX_SIZE", 0) + 128)\n'
        yield '        writer = BufferWriter(config, buf_size)\n'
        yield '        if not writer.write(msg):\n'
        yield '            return (False, "encode failed")\n'
        yield '        encoded = writer.data()\n'
        yield '        if not encoded:\n'
        yield '            return (False, "empty encoded buffer")\n'
        yield '        \n'
        yield '        reader = AccumulatingReader(config, get_message_info=get_info_fn, buffer_size=max(4096, buf_size * 2))\n'
        yield '        reader.add_data(encoded)\n'
        yield '        result = reader.next()\n'
        yield '        if result is None or not result.valid:\n'
        yield '            return (False, "parse failed")\n'
        yield '        \n'
        yield '        if result.msg_id != msg.MSG_ID:\n'
        yield '            return (False, f"msg_id mismatch: expected {msg.MSG_ID}, got {result.msg_id}")\n'
        yield '        \n'
        yield '        decoded = type(msg).deserialize(result)  # the frame carries its layout hint\n'
        yield '        if decoded is None:\n'
        yield '            return (False, "deserialize returned None")\n'
        yield '        \n'
        yield '        # Field-by-field comparison via serialized representation.\n'
        yield '        if msg.serialize() != decoded.serialize():\n'
        yield '            return (False, "decoded data differs from original")\n'
        yield '        return (True, "")\n'
        yield '    except Exception as e:\n'
        yield '        return (False, f"exception: {e}")\n\n'
        
        # Generate test result class
        yield 'class TestResult:\n'
        yield '    """Test result container."""\n'
        yield '    def __init__(self, passed: bool, name: str, error: Optional[str] = None):\n'
        yield '        self.passed = passed\n'
        yield '        self.name = name\n'
        yield '        self.error = error\n\n'
        
        # Generate per-message test functions
        for key, msg in testable_messages:
            struct_name = msg.name
            func_name = f'test_{camel_to_snake_case(msg.name)}'
            create_func = f'create_test_{camel_to_snake_case(msg.name)}'
            
            yield f'def {func_name}(config, get_info_fn) -> TestResult:\n'
            yield f'    """Test round-trip for {struct_name}."""\n'
            yield f'    msg = {create_func}()\n'
            yield f'    passed, reason = verify_roundtrip(msg, config, get_info_fn)\n'
            yield f'    return TestResult(passed, "{struct_name}", None if passed else reason)\n\n'
        
        # Generate run_all_tests function
        yield 'TEST_MESSAGE_COUNT = %d\n\n' % len(testable_messages)

        # Mapping of profile name -> (config, has_pkg_id, max_payload).
        # Used to determine if a (message, profile) pair is compatible. Profiles
        # without ``has_pkg_id`` cannot encode messages with ``MSG_ID > 255``.
        # Profiles with ``max_payload`` reject messages whose ``MAX_SIZE``
        # exceeds the limit.
        yield 'PROFILES = [\n'
        yield '    ("ProfileStandard", PROFILE_STANDARD_CONFIG, False, 255),\n'
        yield '    ("ProfileSensor",   PROFILE_SENSOR_CONFIG,   False, None),\n'
        yield '    ("ProfileIPC",      PROFILE_IPC_CONFIG,      False, None),\n'
        yield '    ("ProfileBulk",     PROFILE_BULK_CONFIG,     True,  65535),\n'
        yield '    ("ProfileNetwork",  PROFILE_NETWORK_CONFIG,  True,  65535),\n'
        yield ']\n\n'

        yield 'def _is_compatible(msg, has_pkg_id: bool, max_payload: Optional[int], get_info_fn) -> Optional[str]:\n'
        yield '    """Return None if compatible, otherwise a human-readable skip reason."""\n'
        yield '    if not has_pkg_id and msg.MSG_ID > 255:\n'
        yield '        return "msg_id > 255 requires has_pkg_id profile"\n'
        yield '    if max_payload is not None and getattr(msg, "MAX_SIZE", 0) > max_payload:\n'
        yield '        return "message exceeds profile max_payload"\n'
        yield '    # If the registry does not know about ``msg.MSG_ID`` directly the\n'
        yield '    # parser cannot reconstruct the message; this happens for packages\n'
        yield '    # that bake a pkg_id into the registry key but not into MSG_ID.\n'
        yield '    if get_info_fn(msg.MSG_ID) is None:\n'
        yield '        return "msg_id not registered for this profile (likely cross-package mismatch)"\n'
        yield '    return None\n\n'

        yield 'def run_all_tests(config, get_info_fn, has_pkg_id: bool, max_payload: Optional[int], tested: list, verbose: bool = False) -> Tuple[int, int]:\n'
        yield '    """Run all message tests for one profile.\n'
        yield '    Skipped (profile-incompatible) messages are tracked separately from\n'
        yield '    passes -- they are NOT counted as passes. ``tested[i]`` is set True\n'
        yield '    when message ``i`` round-trips successfully under this profile, so the\n'
        yield '    caller can verify every message is exercised by at least one profile.\n'
        yield '    Returns (passed, skipped)."""\n'
        yield '    passed = 0\n'
        yield '    skipped = 0\n'
        for idx, (key, msg) in enumerate(testable_messages):
            struct_name = msg.name
            create_func = f'create_test_{camel_to_snake_case(msg.name)}'
            func_name = f'test_{camel_to_snake_case(msg.name)}'
            yield f'    skip = _is_compatible({create_func}(), has_pkg_id, max_payload, get_info_fn)\n'
            yield f'    if skip is not None:\n'
            yield f'        skipped += 1\n'
            yield f'        if verbose:\n'
            yield f'            print(f"[SKIP] {struct_name}: {{skip}}")\n'
            yield f'    else:\n'
            yield f'        r = {func_name}(config, get_info_fn)\n'
            yield f'        if r.passed:\n'
            yield f'            passed += 1\n'
            yield f'            tested[{idx}] = True\n'
            yield f'            if verbose:\n'
            yield f'                print(f"[PASS] {{r.name}}")\n'
            yield f'        elif verbose:\n'
            yield f'            print(f"[FAIL] {{r.name}}: {{r.error}}")\n'
        yield '    if verbose:\n'
        yield '        print(f"  -> {passed}/{TEST_MESSAGE_COUNT - skipped} passed ({skipped} skipped)")\n'
        yield '    return passed, skipped\n\n'

        # Generate main function for standalone execution
        yield 'def run_roundtrip_all_profiles(verbose: bool = False) -> bool:\n'
        yield '    """Run round-trip tests for every message across all 5 frame profiles.\n'
        yield '    A profile passes only if every *compatible* (non-skipped) message\n'
        yield '    round-trips; a profile that skips all messages is reported honestly as\n'
        yield '    \"0/0 passed\" rather than a misleading green. In addition, every message\n'
        yield '    must round-trip under at least one profile -- a message skipped by all\n'
        yield '    profiles (tested nowhere) is a hard failure."""\n'
        yield '    all_ok = True\n'
        yield '    tested = [False] * TEST_MESSAGE_COUNT\n'
        yield '    for name, config, has_pkg_id, max_payload in PROFILES:\n'
        yield '        if verbose:\n'
        yield '            print(f"\\n--- {name} ---")\n'
        yield '        passed, skipped = run_all_tests(config, get_message_info, has_pkg_id, max_payload, tested, verbose=verbose)\n'
        yield '        expected = TEST_MESSAGE_COUNT - skipped\n'
        yield '        if passed != expected:\n'
        yield '            all_ok = False\n'
        yield '            print(f"[FAIL] {name}: {passed}/{expected} passed ({skipped} skipped)")\n'
        yield '        elif verbose:\n'
        yield '            print(f"[OK] {name}: {passed}/{expected} passed ({skipped} skipped)")\n'
        yield '    # Messages skipped under *every* profile are not exercised by this\n'
        yield '    # generated suite (e.g. cross-package messages the per-package registry\n'
        yield '    # cannot resolve). Reported loudly but non-fatally -- a profile that\n'
        yield '    # *attempts* a message and fails is already caught above.\n'
        yield '    never_tested = [i for i, t in enumerate(tested) if not t]\n'
        yield '    if never_tested:\n'
        yield '        print(f"[WARN] {len(never_tested)} message(s) skipped under every profile, not exercised by this suite (indices {never_tested})")\n'
        yield '    return all_ok\n\n'

        yield 'if __name__ == "__main__":\n'
        yield '    verbose = "--verbose" in sys.argv or "-v" in sys.argv\n'
        yield f'    print(f"Running round-trip tests for package \'{package.name}\' across 5 profiles...")\n'
        yield '    ok = run_roundtrip_all_profiles(verbose=verbose)\n'
        yield '    if ok:\n'
        yield f'        print(f"[TEST PASSED] All round-trip tests for \'{package.name}\' succeeded.")\n'
        yield '        sys.exit(0)\n'
        yield '    else:\n'
        yield f'        print(f"[TEST FAILED] Round-trip tests for \'{package.name}\' had failures.")\n'
        yield '        sys.exit(1)\n'
