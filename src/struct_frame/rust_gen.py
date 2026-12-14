#!/usr/bin/env python3
# kate: replace-tabs on; indent-width 4;
"""
Rust code generator for struct-frame.

This module generates Rust code for struct serialization with explicit
pack/unpack methods for binary compatibility across platforms.
"""

from struct_frame.base import render_line_comments
from struct_frame import version, NamingStyleC, camel_to_snake_case, normalize_bytes_type
from struct_frame.base import format_file_docs, length_clamp_needed
from struct_frame import literals as _lit
import math
import os

_style_c = NamingStyleC()

# Mapping from proto types to Rust types
rust_types = {
    "uint8": "u8",
    "int8": "i8",
    "uint16": "u16",
    "int16": "i16",
    "uint32": "u32",
    "int32": "i32",
    "bool": "bool",
    "float": "f32",
    "double": "f64",
    "uint64": "u64",
    "int64": "i64",
    "string": "u8",  # strings are byte arrays in Rust
    "bytes": "u8",   # bytes fields are byte arrays in Rust (same wire format as string)
}

# Encoded width of each Rust primitive, for in-place oneof variant access.
_RUST_PRIMITIVE_WIDTH = {"u8": 1, "i8": 1, "u16": 2, "i16": 2, "u32": 4, "i32": 4, "f32": 4,
                         "u64": 8, "i64": 8, "f64": 8}

# Rust reserved keywords that need escaping with r# prefix
RUST_KEYWORDS = {
    "as", "async", "await", "break", "const", "continue", "crate", "dyn",
    "else", "enum", "extern", "false", "fn", "for", "if", "impl", "in",
    "let", "loop", "match", "mod", "move", "mut", "pub", "ref", "return",
    "self", "Self", "static", "struct", "super", "trait", "true", "type",
    "union", "unsafe", "use", "where", "while", "abstract", "become",
    "box", "do", "final", "macro", "override", "priv", "typeof", "unsized",
    "virtual", "yield", "try",
}

def _escape_rust_field_name(name):
    """Escape field names that conflict with Rust keywords."""
    if name in RUST_KEYWORDS:
        return f'r#{name}'
    return name

def _normalize_bytes_type(type_name):
    """Normalize 'bytes' to 'string' since they share the same wire format
    and Rust representation ([u8; N] byte arrays)."""
    return normalize_bytes_type(type_name)

# Byte sizes for each proto type
rust_type_sizes = {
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

# Pack/unpack method names (Rust read/write functions)
rust_pack_fns = {
    "uint8": ("buf[_pos] = self.{f};", 1),
    "int8": ("buf[_pos] = self.{f} as u8;", 1),
    "uint16": ("buf[_pos.._pos+2].copy_from_slice(&self.{f}.to_le_bytes());", 2),
    "int16": ("buf[_pos.._pos+2].copy_from_slice(&self.{f}.to_le_bytes());", 2),
    "uint32": ("buf[_pos.._pos+4].copy_from_slice(&self.{f}.to_le_bytes());", 4),
    "int32": ("buf[_pos.._pos+4].copy_from_slice(&self.{f}.to_le_bytes());", 4),
    "bool": ("buf[_pos] = if self.{f} { 1 } else { 0 };", 1),
    "float": ("buf[_pos.._pos+4].copy_from_slice(&self.{f}.to_le_bytes());", 4),
    "double": ("buf[_pos.._pos+8].copy_from_slice(&self.{f}.to_le_bytes());", 8),
    "uint64": ("buf[_pos.._pos+8].copy_from_slice(&self.{f}.to_le_bytes());", 8),
    "int64": ("buf[_pos.._pos+8].copy_from_slice(&self.{f}.to_le_bytes());", 8),
}

rust_unpack_fns = {
    "uint8": ("buf[_pos]", 1),
    "int8": ("buf[_pos] as i8", 1),
    "uint16": ("u16::from_le_bytes(buf[_pos.._pos+2].try_into().ok()?)", 2),
    "int16": ("i16::from_le_bytes(buf[_pos.._pos+2].try_into().ok()?)", 2),
    "uint32": ("u32::from_le_bytes(buf[_pos.._pos+4].try_into().ok()?)", 4),
    "int32": ("i32::from_le_bytes(buf[_pos.._pos+4].try_into().ok()?)", 4),
    "bool": ("buf[_pos] != 0", 1),
    "float": ("f32::from_le_bytes(buf[_pos.._pos+4].try_into().ok()?)", 4),
    "double": ("f64::from_le_bytes(buf[_pos.._pos+8].try_into().ok()?)", 8),
    "uint64": ("u64::from_le_bytes(buf[_pos.._pos+8].try_into().ok()?)", 8),
    "int64": ("i64::from_le_bytes(buf[_pos.._pos+8].try_into().ok()?)", 8),
}


def _rust_struct_name(package, name):
    """Get Rust struct name: just the name (no package prefix; use module for namespacing)"""
    return name


def _rust_const_prefix(package, name):
    """Get constant prefix: UPPER_SNAKE_CASE(package) + '_' + UPPER_SNAKE_CASE(name)"""
    return '%s_%s' % (camel_to_snake_case(package).upper(), camel_to_snake_case(name).upper())


def _is_upper_camel(name):
    """rustc's non_camel_case_types test for a type or variant name."""
    name = name.removeprefix('r#').strip('_')
    if not name:
        return True
    if name[0].islower() or '__' in name:
        return False
    # No underscore next to a letter (a letter is a character that has case).
    return not any((a.lower() != a.upper() and b == '_') or (a == '_' and b.lower() != b.upper())
                   for a, b in zip(name, name[1:]))


def _camel_case_allow(*names):
    """`#[allow(non_camel_case_types)]` for an item whose name (or a variant's) is not
    UpperCamelCase. Generated names follow the schema: enum entries are SCREAMING_CASE in
    every language, and type names are the schema's own."""
    if all(_is_upper_camel(n) for n in names):
        return ''
    return '#[allow(non_camel_case_types)]\n'


class EnumRustGen():
    @staticmethod
    def generate(field):
        result = ''.join(line + '\n' for line in render_line_comments(field.comments, '///'))

        enum_name = _rust_struct_name(field.package, field.name)
        result += _camel_case_allow(enum_name, *(_style_c.enum_entry(k) for k in field.data))
        result += '#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]\n'
        result += '#[repr(u8)]\n'
        result += 'pub enum %s {\n' % enum_name

        enum_entries = list(field.data.items())

        for idx, (entry_key, (value, comments)) in enumerate(enum_entries):
            for line in render_line_comments(comments, '///', indent='    '):
                result += line + '\n'
            display_name = _style_c.enum_entry(entry_key)
            # First variant gets #[default]
            if idx == 0:
                result += '    #[default]\n'
            result += '    %s = %d,\n' % (display_name, value)

        result += '}\n\n'

        # Add from_u8 impl for deserialization
        result += 'impl %s {\n' % enum_name
        result += '    pub fn from_u8(v: u8) -> Option<Self> {\n'
        result += '        match v {\n'
        for entry_key, (value, _) in field.data.items():
            display_name = _style_c.enum_entry(entry_key)
            result += '            %d => Some(Self::%s),\n' % (value, display_name)
        result += '            _ => None,\n'
        result += '        }\n'
        result += '    }\n'
        result += '}\n'

        return result

    @staticmethod
    def generate_for_message(field, msg_name):
        """Generate a flattened Rust enum for a message-nested enum.

        Rust doesn't support enum nesting inside structs, so the enum is
        emitted at module scope with a prefixed name: MsgNameEnumName.
        """
        result = ''
        for line in render_line_comments(field.comments, '///'):
            result += line + '\n'
        enum_name = f'{msg_name}{field.name}'
        result += '/// Nested enum %s::%s (module-scoped for Rust)\n' % (msg_name, field.name)
        result += _camel_case_allow(enum_name, *(_style_c.enum_entry(k) for k in field.data))
        result += '#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]\n'
        result += '#[repr(u8)]\n'
        result += 'pub enum %s {\n' % enum_name

        entries = list(field.data.items())
        for idx, (entry_key, (value, comments)) in enumerate(entries):
            for line in render_line_comments(comments, '///', indent='    '):
                result += line + '\n'
            display_name = _style_c.enum_entry(entry_key)
            if idx == 0:
                result += '    #[default]\n'
            result += '    %s = %d,\n' % (display_name, value)

        result += '}\n\n'
        # from_u8 impl
        result += 'impl %s {\n' % enum_name
        result += '    pub fn from_u8(v: u8) -> Option<Self> {\n'
        result += '        match v {\n'
        for entry_key, (value, _) in field.data.items():
            display_name = _style_c.enum_entry(entry_key)
            result += '            %d => Some(Self::%s),\n' % (value, display_name)
        result += '            _ => None,\n'
        result += '        }\n'
        result += '    }\n'
        result += '}\n'
        return result


def _get_field_type(field):
    """Get Rust type for a field (non-array, non-string)."""
    type_name = field.field_type
    if type_name in rust_types:
        return rust_types[type_name]
    # Nested enum: flattened as MsgNameEnumName
    type_msg = getattr(field, 'type_message', None)
    if type_msg and field.is_enum:
        return type_msg + type_name
    # Use type_package if available (for cross-package type references)
    type_pkg = getattr(field, 'type_package', None) or field.package
    if field.is_enum:
        return _rust_struct_name(type_pkg, type_name)
    return _rust_struct_name(type_pkg, type_name)


def _generate_field_decl(field):
    """Generate a Rust struct field declaration."""
    var_name = _escape_rust_field_name(field.name)
    type_name = _normalize_bytes_type(field.field_type)

    if field.is_array:
        if type_name == "string":
            elem_size = field.element_size if field.element_size else 16
            if field.size_option is not None:
                # Fixed string array: [[u8; elem_size]; size]
                return f'    pub {var_name}: [[u8; {elem_size}]; {field.size_option}],  // Fixed string array'
            elif field.max_size is not None:
                count_type = "u16" if field.max_size > 255 else "u8"
                return f'    pub {var_name}_count: {count_type},  // Bounded string array count\n    pub {var_name}: [[u8; {elem_size}]; {field.max_size}],  // Bounded string array: up to {field.max_size} strings'
        else:
            base_type = _get_field_type(field)
            if field.size_option is not None:
                return f'    pub {var_name}: [{base_type}; {field.size_option}],  // Fixed array'
            elif field.max_size is not None:
                count_type = "u16" if field.max_size > 255 else "u8"
                return f'    pub {var_name}_count: {count_type},  // Bounded array count\n    pub {var_name}: [{base_type}; {field.max_size}],  // Bounded array: up to {field.max_size} elements'
    elif type_name == "string":
        if field.size_option is not None:
            return f'    pub {var_name}: [u8; {field.size_option}],  // Fixed string: {field.size_option} bytes'
        elif field.max_size is not None:
            count_type = "u16" if field.max_size > 255 else "u8"
            return f'    pub {var_name}_length: {count_type},  // Variable string length\n    pub {var_name}: [u8; {field.max_size}],  // Variable string: up to {field.max_size} bytes'
    else:
        base_type = _get_field_type(field)
        return f'    pub {var_name}: {base_type},'

    return f'    pub {var_name}: u8,  // Unknown type'


def _pack_byte_elems(lines, indent, field, var_name, variable_count, value):
    """Pack a bool/int8/enum array (one byte per element): zip the elements with the
    output bytes, so no index or byte counter is needed. *value* converts `*_v`."""
    if variable_count:
        lines.append(f'{indent}let _n = self.{var_name}_count as usize;')
        lines.append(f'{indent}for (_b, _v) in buf[_pos.._pos+_n].iter_mut().zip(&self.{var_name}[.._n]) {{')
        n = '_n'
    else:
        n = field.size_option if field.size_option is not None else field.max_size
        lines.append(f'{indent}for (_b, _v) in buf[_pos.._pos+{n}].iter_mut().zip(&self.{var_name}) {{')
    lines.append(f'{indent}    *_b = {value};')
    lines.append(f'{indent}}}')
    lines.append(f'{indent}_pos += {n};')


def _generate_pack_field(field, indent='        ', variable=False):
    """Generate pack code for a single field.

    When variable=True, bounded arrays and variable strings are packed with
    only actual elements (variable-length encoding). When variable=False,
    always packs max_size elements (fixed-size encoding).

    C3: u8 fixed/bounded arrays use copy_from_slice bulk copy.
    A5: nested messages always use pack_max_size (fixed-size on wire).
    """
    var_name = _escape_rust_field_name(field.name)
    type_name = _normalize_bytes_type(field.field_type)
    lines = []

    if field.is_array:
        # Element loops iterate the array (and, for one-byte elements, the output bytes)
        # instead of indexing: clippy's needless_range_loop and explicit_counter_loop.
        # A bounded array packed variably covers its first `count` elements; slicing
        # `[..count]` panics on a count above the capacity, as indexing did.
        bounded = field.size_option is None and field.max_size is not None
        if bounded:
            count_size = 2 if field.max_size > 255 else 1
        elems = f'self.{var_name}[..self.{var_name}_count as usize]' if bounded and variable else f'self.{var_name}'
        if type_name == "string":
            elem_size = field.element_size if field.element_size else 16
            if field.size_option is not None:
                # Fixed string array - same in both modes
                lines.append(f'{indent}// Fixed string array: {var_name}')
            elif bounded:
                lines.append(f'{indent}// Bounded string array: {var_name}')
                lines.append(f'{indent}buf[_pos.._pos+{count_size}].copy_from_slice(&self.{var_name}_count.to_le_bytes());')
                lines.append(f'{indent}_pos += {count_size};')
            if elem_size == 1:
                _pack_byte_elems(lines, indent, field, var_name, bounded and variable, '_v[0]')
            else:
                lines.append(f'{indent}for _s in &{elems} {{')
                lines.append(f'{indent}    buf[_pos.._pos+{elem_size}].copy_from_slice(_s);')
                lines.append(f'{indent}    _pos += {elem_size};')
                lines.append(f'{indent}}}')
        else:
            if type_name in rust_type_sizes:
                type_size = rust_type_sizes[type_name]
                label = 'Fixed array' if field.size_option is not None else 'Bounded array'
                lines.append(f'{indent}// {label}: {var_name}')
                if bounded:
                    lines.append(f'{indent}buf[_pos.._pos+{count_size}].copy_from_slice(&self.{var_name}_count.to_le_bytes());')
                    lines.append(f'{indent}_pos += {count_size};')
                if type_name == "uint8":
                    # C3: u8 arrays — bulk copy
                    if bounded and variable:
                        lines.append(f'{indent}let _n = self.{var_name}_count as usize;')
                        lines.append(f'{indent}buf[_pos.._pos+_n].copy_from_slice(&self.{var_name}[.._n]);')
                        lines.append(f'{indent}_pos += _n;')
                    else:
                        n = field.size_option if field.size_option is not None else field.max_size
                        lines.append(f'{indent}buf[_pos.._pos+{n}].copy_from_slice(&self.{var_name});')
                        lines.append(f'{indent}_pos += {n};')
                elif type_size == 1:
                    value = 'if *_v { 1 } else { 0 }' if type_name == "bool" else '*_v as u8'
                    _pack_byte_elems(lines, indent, field, var_name, bounded and variable, value)
                else:
                    lines.append(f'{indent}for _v in &{elems} {{')
                    lines.append(f'{indent}    buf[_pos.._pos+{type_size}].copy_from_slice(&_v.to_le_bytes());')
                    lines.append(f'{indent}    _pos += {type_size};')
                    lines.append(f'{indent}}}')
            elif field.is_enum:
                # Enum array (u8)
                label = 'Fixed enum array' if field.size_option is not None else 'Bounded enum array'
                lines.append(f'{indent}// {label}: {var_name}')
                if bounded:
                    lines.append(f'{indent}buf[_pos.._pos+{count_size}].copy_from_slice(&self.{var_name}_count.to_le_bytes());')
                    lines.append(f'{indent}_pos += {count_size};')
                _pack_byte_elems(lines, indent, field, var_name, bounded and variable, '*_v as u8')
            else:
                # A5: nested message arrays — always pack_max_size (fixed-size on wire)
                if field.size_option is not None:
                    lines.append(f'{indent}// Fixed nested message array: {var_name}')
                else:
                    lines.append(f'{indent}// Bounded nested message array: {var_name}')
                    lines.append(f'{indent}buf[_pos.._pos+{count_size}].copy_from_slice(&self.{var_name}_count.to_le_bytes());')
                    lines.append(f'{indent}_pos += {count_size};')
                lines.append(f'{indent}for _m in &{elems} {{')
                lines.append(f'{indent}    _pos += _m.pack_max_size(&mut buf[_pos..]);')
                lines.append(f'{indent}}}')
    elif type_name == "string":
        if field.size_option is not None:
            # Fixed string - same in both modes
            lines.append(f'{indent}// Fixed string: {var_name}')
            lines.append(f'{indent}buf[_pos.._pos+{field.size_option}].copy_from_slice(&self.{var_name});')
            lines.append(f'{indent}_pos += {field.size_option};')
        elif field.max_size is not None:
            count_size = 2 if field.max_size > 255 else 1
            lines.append(f'{indent}// Variable string: {var_name}')
            lines.append(f'{indent}buf[_pos.._pos+{count_size}].copy_from_slice(&self.{var_name}_length.to_le_bytes());')
            lines.append(f'{indent}_pos += {count_size};')
            if variable:
                lines.append(f'{indent}let _str_len = self.{var_name}_length as usize;')
                lines.append(f'{indent}buf[_pos.._pos+_str_len].copy_from_slice(&self.{var_name}[.._str_len]);')
                lines.append(f'{indent}_pos += _str_len;')
            else:
                lines.append(f'{indent}buf[_pos.._pos+{field.max_size}].copy_from_slice(&self.{var_name});')
                lines.append(f'{indent}_pos += {field.max_size};')
    else:
        if type_name in rust_pack_fns:
            pack_stmt, type_size = rust_pack_fns[type_name]
            pack_stmt = pack_stmt.replace('{f}', var_name)
            lines.append(f'{indent}{pack_stmt}')
            lines.append(f'{indent}_pos += {type_size};')
        elif field.is_enum:
            lines.append(f'{indent}buf[_pos] = self.{var_name} as u8;')
            lines.append(f'{indent}_pos += 1;')
        else:
            # A5: nested message — always pack_max_size (fixed-size on wire)
            lines.append(f'{indent}_pos += self.{var_name}.pack_max_size(&mut buf[_pos..]);')

    return '\n'.join(lines)


def _unpack_byte_elems(lines, indent, var_name, count, cap, value):
    """Unpack a one-byte-per-element array: zip it with the input bytes. *count* names the
    number of elements to keep (None: all *cap*); *value* converts the byte `*_b`."""
    n = count if count else cap
    lines.append(f'{indent}for (_v, _b) in {var_name}.iter_mut().zip(buf.get(_pos.._pos+{n})?) {{')
    lines.append(f'{indent}    *_v = {value};')
    lines.append(f'{indent}}}')
    lines.append(f'{indent}_pos += {n};')


def _generate_unpack_field(field, indent='        ', variable=False):
    """Generate unpack code for a single field.

    When variable=True, bounded arrays and variable strings are unpacked with
    only actual elements (variable-length). When variable=False (fixed),
    always reads max_size elements.

    A1: all reads use buf.get(...)? / *buf.get(_pos)? to avoid panics on truncated input.
    A5: nested messages are always read from a bounded SIZE-byte slice (fixed-size on wire).
    """
    var_name = _escape_rust_field_name(field.name)
    type_name = _normalize_bytes_type(field.field_type)
    lines = []

    if field.is_array:
        # Element loops iterate the array (one-byte elements zip it with the input bytes)
        # instead of indexing: clippy's needless_range_loop and explicit_counter_loop.
        bounded = field.size_option is None and field.max_size is not None
        cap = field.size_option if field.size_option is not None else field.max_size
        if type_name == "string":
            elem_size = field.element_size if field.element_size else 16
            kind, elem_t, init = 'string array', f'[u8; {elem_size}]', f'[[0u8; {elem_size}]; {cap}]'
            elem_bytes = elem_size
        elif type_name in rust_type_sizes:
            rust_t = rust_types[type_name]
            kind, elem_t, init = 'array', rust_t, f'[{rust_t}::default(); {cap}]'
            elem_bytes = rust_type_sizes[type_name]
        elif field.is_enum:
            type_msg = getattr(field, 'type_message', None)
            if type_msg:
                elem_t = type_msg + field.field_type
            else:
                elem_t = _rust_struct_name(getattr(field, "type_package", None) or field.package, field.field_type)
            kind, init = 'enum array', f'[{elem_t}::default(); {cap}]'
            elem_bytes = 1
        else:
            # A5: nested message array — bounded slice, always fixed-size decode
            elem_t = _rust_struct_name(getattr(field, "type_package", None) or field.package, field.field_type)
            kind, init = 'nested message array', f'core::array::from_fn(|_| {elem_t}::default())'
            elem_bytes = f'{elem_t}::SIZE'
        lines.append(f'{indent}// {"Bounded" if bounded else "Fixed"} {kind}: {var_name}')
        if bounded:
            count_size = 2 if field.max_size > 255 else 1
            count_type = "u16" if field.max_size > 255 else "u8"
            lines.append(f'{indent}let {var_name}_count = {count_type}::from_le_bytes(buf.get(_pos.._pos+{count_size})?.try_into().ok()?);')
            lines.append(f'{indent}_pos += {count_size};')
        lines.append(f'{indent}let mut {var_name}: [{elem_t}; {cap}] = {init};')
        # A variably encoded bounded array carries `count` elements. A count above the
        # capacity (from a sender whose schema allows more) keeps the first `cap` elements
        # and skips the rest, so the fields after it still line up.
        count = None
        if bounded and variable:
            wire = f'{var_name}_count as usize' + ('' if elem_bytes == 1 else f' * {elem_bytes}')
            lines.append(f'{indent}if buf.len() < _pos + {wire} {{')
            lines.append(f'{indent}    return None;')
            lines.append(f'{indent}}}')
            lines.append(f'{indent}let _n = ({var_name}_count as usize).min({cap});')
            count = '_n'
        elems = f'{var_name}.iter_mut().take(_n)' if count else f'&mut {var_name}'
        # A1: every read is a checked buf.get(...)?
        if type_name == "uint8":
            if count:
                lines.append(f'{indent}{var_name}[.._n].copy_from_slice(buf.get(_pos.._pos+_n)?);')
                lines.append(f'{indent}_pos += _n;')
            else:
                lines.append(f'{indent}{var_name}.copy_from_slice(buf.get(_pos.._pos+{cap})?);')
                lines.append(f'{indent}_pos += {cap};')
        elif type_name == "string" and elem_size == 1:
            _unpack_byte_elems(lines, indent, var_name, count, cap, '[*_b]')
        elif type_name == "string":
            lines.append(f'{indent}for _s in {elems} {{')
            lines.append(f'{indent}    _s.copy_from_slice(buf.get(_pos.._pos+{elem_size})?);')
            lines.append(f'{indent}    _pos += {elem_size};')
            lines.append(f'{indent}}}')
        elif type_name == "bool":
            _unpack_byte_elems(lines, indent, var_name, count, cap, '*_b != 0')
        elif type_name == "int8":
            _unpack_byte_elems(lines, indent, var_name, count, cap, '*_b as i8')
        elif type_name in rust_type_sizes:
            type_size = rust_type_sizes[type_name]
            lines.append(f'{indent}for _v in {elems} {{')
            lines.append(f'{indent}    *_v = {elem_t}::from_le_bytes(buf.get(_pos.._pos+{type_size})?.try_into().ok()?);')
            lines.append(f'{indent}    _pos += {type_size};')
            lines.append(f'{indent}}}')
        elif field.is_enum:
            _unpack_byte_elems(lines, indent, var_name, count, cap, f'{elem_t}::from_u8(*_b).unwrap_or_default()')
        else:
            lines.append(f'{indent}for _m in {elems} {{')
            lines.append(f'{indent}    *_m = {elem_t}::unpack(buf.get(_pos.._pos+{elem_t}::SIZE)?)?;')
            lines.append(f'{indent}    _pos += {elem_t}::SIZE;')
            lines.append(f'{indent}}}')
        if count:
            skipped = (f'{var_name}_count as usize - _n' if elem_bytes == 1
                       else f'({var_name}_count as usize - _n) * {elem_bytes}')
            lines.append(f'{indent}_pos += {skipped};  // elements beyond the capacity')
        if bounded and length_clamp_needed(field.max_size):
            lines.append(f'{indent}let {var_name}_count = {var_name}_count.min({cap});')
    elif type_name == "string":
        if field.size_option is not None:
            lines.append(f'{indent}// Fixed string: {var_name}')
            lines.append(f'{indent}let mut {var_name} = [0u8; {field.size_option}];')
            lines.append(f'{indent}let _str_slice = buf.get(_pos.._pos+{field.size_option})?;')
            lines.append(f'{indent}{var_name}.copy_from_slice(_str_slice);')
            lines.append(f'{indent}_pos += {field.size_option};')
        elif field.max_size is not None:
            count_size = 2 if field.max_size > 255 else 1
            count_type = "u16" if field.max_size > 255 else "u8"
            lines.append(f'{indent}// Variable string: {var_name}')
            lines.append(f'{indent}let {var_name}_length = {count_type}::from_le_bytes(buf.get(_pos.._pos+{count_size})?.try_into().ok()?);')
            lines.append(f'{indent}_pos += {count_size};')
            lines.append(f'{indent}let mut {var_name} = [0u8; {field.max_size}];')
            if variable:
                # A length above max_size: keep max_size bytes and skip the rest.
                lines.append(f'{indent}let _str_slice = buf.get(_pos.._pos+{var_name}_length as usize)?;')
                lines.append(f'{indent}let _str_len = _str_slice.len().min({field.max_size});')
                lines.append(f'{indent}{var_name}[.._str_len].copy_from_slice(&_str_slice[.._str_len]);')
                lines.append(f'{indent}_pos += _str_slice.len();')
            else:
                lines.append(f'{indent}let _str_slice = buf.get(_pos.._pos+{field.max_size})?;')
                lines.append(f'{indent}{var_name}.copy_from_slice(_str_slice);')
                lines.append(f'{indent}_pos += {field.max_size};')
            if length_clamp_needed(field.max_size):
                lines.append(f'{indent}let {var_name}_length = {var_name}_length.min({field.max_size});')
    else:
        if type_name in rust_unpack_fns:
            unpack_expr, type_size = rust_unpack_fns[type_name]
            # A1: replace bare buf[_pos] with safe *buf.get(_pos)?
            safe_expr = unpack_expr.replace('buf[_pos]', '*buf.get(_pos)?')
            # A1: replace multi-byte buf[_pos.._pos+N] with safe buf.get(...)?
            import re as _re
            safe_expr = _re.sub(
                r'buf\[_pos\.\._pos\+(\d+)\]',
                r'buf.get(_pos.._pos+\1)?',
                safe_expr
            )
            lines.append(f'{indent}let {var_name} = {safe_expr};')
            lines.append(f'{indent}_pos += {type_size};')
        elif field.is_enum:
            type_msg = getattr(field, 'type_message', None)
            if type_msg:
                enum_type = type_msg + field.field_type
            else:
                enum_type = _rust_struct_name(getattr(field, "type_package", None) or field.package, field.field_type)
            # A1: safe single-byte read
            lines.append(f'{indent}let {var_name} = {enum_type}::from_u8(*buf.get(_pos)?).unwrap_or_default();')
            lines.append(f'{indent}_pos += 1;')
        else:
            # A5: nested message — bounded slice for fixed-size decode
            nested_type = _rust_struct_name(getattr(field, "type_package", None) or field.package, field.field_type)
            lines.append(f'{indent}let {var_name} = {nested_type}::unpack(buf.get(_pos.._pos+{nested_type}::SIZE)?)?;')
            lines.append(f'{indent}_pos += {nested_type}::SIZE;')

    return '\n'.join(lines)


def _get_field_var_names(field):
    """Get variable names introduced by _generate_unpack_field for a field.
    Order must match the declaration order in _generate_unpack_field."""
    var_name = _escape_rust_field_name(field.name)
    type_name = _normalize_bytes_type(field.field_type)
    names = []

    if field.is_array:
        if field.max_size is not None:
            # Bounded arrays declare count first, then the array
            names.append(f'{var_name}_count')
        names.append(var_name)
    elif type_name == "string":
        if field.max_size is not None:
            names.append(f'{var_name}_length')
        names.append(var_name)
    else:
        names.append(var_name)

    return names


def _msg_is_variable(msg):
    """Returns True if the message uses variable-length encoding (has option variable = true in proto)."""
    return getattr(msg, 'variable', False)


def _large_array_size(field):
    """Returns array size if field is a large array needing manual Default, else 0."""
    if field.is_array:
        if field.size_option is not None and field.size_option > 32:
            return field.size_option
        if field.max_size is not None and field.max_size > 32:
            return field.max_size
    if field.field_type in ("string", "bytes"):
        if field.size_option is not None and field.size_option > 32:
            return field.size_option
        if field.max_size is not None and field.max_size > 32:
            return field.max_size
    return 0


def _rust_default_is_derived(field):
    """True when *field*'s schema default is the value #[derive(Default)] gives it anyway
    (zero, false, the first enum entry, empty text): a hand-written Default would only
    repeat it (clippy::derivable_impls)."""
    value = field.default
    if field.is_array or _rust_is_message_type(field):
        return False
    if field.is_enum:
        entries = getattr(field.type_ref, 'data', None)
        return bool(entries) and value == next(iter(entries))
    if field.field_type in ("string", "bytes"):
        return len(value) == 0
    if field.field_type in ("float", "double"):
        # -0.0 differs from the derived 0.0 in its sign bit (and on the wire)
        return float(value) == 0.0 and math.copysign(1.0, float(value)) > 0
    return not value


def _needs_manual_default(msg):
    """Returns True if the message struct has arrays larger than 32 elements,
    or any field declares a schema [default = ...].

    A nested message field with no default of its own doesn't force this:
    #[derive(Default)] already calls NestedType::default() for that field,
    which correctly picks up defaults declared inside the nested type.
    """
    for field in msg.fields.values():
        if field.default is not None and not _rust_default_is_derived(field):
            return True
        if _large_array_size(field) > 0:
            return True
        # Non-array string/bytes fields with large max_size or size_option
        if field.field_type in ("string", "bytes") and not field.is_array:
            if field.size_option is not None and field.size_option > 32:
                return True
            if field.max_size is not None and field.max_size > 32:
                return True
    for oneof in msg.oneofs.values():
        if oneof.size > 32:
            return True
    return False


def _rust_zero_literal(type_name):
    """Get the zero literal for a Rust type."""
    if type_name in ('float',):
        return '0.0f32'
    if type_name in ('double',):
        return '0.0f64'
    if type_name == 'bool':
        return 'false'
    return '0'


def _rust_byte_array_literal(data):
    """Render `data` as a Rust array-literal body, e.g. "0x01, 0x02"."""
    return ', '.join('0x%02x' % b for b in data)


def _rust_scalar_default_literal(field):
    """Render field.default as a Rust literal for a Default::default() field."""
    if field.is_enum:
        base_type = _get_field_type(field)
        # Both top-level and message-nested Rust enums use SCREAMING_CASE
        # variant names (EnumRustGen, via NamingStyleC.enum_entry).
        return f'{base_type}::{_style_c.enum_entry(field.default)}'
    return _lit.rust_scalar(field.field_type, field.default)

def _rust_bytes_of(value):
    return value if isinstance(value, (bytes, bytearray)) else value.encode('utf-8')


def _rust_is_struct_field(field):
    return not field.is_default_type and not field.is_enum and field.type_ref is not None


def _rust_element_expr(field, value):
    """Rust expression for one element of *field* holding canonical *value*."""
    if field.is_enum:
        return f'{_get_field_type(field)}::{_style_c.enum_entry(value)}'
    if field.field_type in ("string", "bytes"):
        capacity = field.element_size if field.is_array else field.size_option
        padded = _rust_bytes_of(value).ljust(capacity, b"\x00")
        return '[' + _rust_byte_array_literal(padded) + ']'
    if field.is_default_type:
        return _lit.rust_scalar(field.field_type, value)
    return _rust_struct_expr(field, value)


def _rust_struct_expr(field, value):
    """`T { a: .., ..T::default() }` for nested-message *field* holding *value* (its
    sub-fields by name). A struct expression, not `let mut s = T::default(); s.a = ..`
    (clippy::field_reassign_with_default)."""
    msg = field.type_ref
    type_name = _get_field_type(field)
    inits = []
    for name, sub_value in value.items():
        inits.extend(_rust_member_inits(msg.fields[name], sub_value))
    covered = {init.split(':', 1)[0] for init in inits}
    members = {m for f in msg.fields.values() for m in _rust_field_members(f)}
    if covered != members or getattr(msg, 'oneofs', None):  # clippy::needless_update
        inits.append(f'..{type_name}::default()')
    return f'{type_name} {{ {", ".join(inits)} }}'


def _rust_member_inits(field, value):
    """`member: expr` initializers giving *field* the canonical *value*."""
    var = _escape_rust_field_name(field.name)
    if not field.is_array:
        if field.field_type in ("string", "bytes") and field.size_option is None:
            data = _rust_bytes_of(value)
            padded = _rust_byte_array_literal(data.ljust(field.max_size, b"\x00"))
            return [f'{var}: [{padded}]', f'{field.name}_length: {len(data)}']
        return [f'{var}: {_rust_element_expr(field, value)}']
    capacity = field.size_option if field.size_option is not None else field.max_size
    array = _rust_reset_expr(field, capacity)
    if value:
        sets = ' '.join(f'a[{i}] = {_rust_element_expr(field, item)};' for i, item in enumerate(value))
        array = f'{{ let mut a: {_rust_array_type(field, capacity)} = {array}; {sets} a }}'
    inits = [f'{var}: {array}']
    if field.size_option is None:
        inits.append(f'{field.name}_count: {len(value)}')
    return inits


def _rust_array_type(field, capacity):
    type_name = _normalize_bytes_type(field.field_type)
    if type_name == "string":
        return f'[[u8; {field.element_size}]; {capacity}]'
    return f'[{_get_field_type(field)}; {capacity}]'


def _rust_reset_expr(field, capacity):
    """Expression for an array of *capacity* slots at the element default."""
    type_name = _normalize_bytes_type(field.field_type)
    if type_name == "string":
        return f'[[0u8; {field.element_size}]; {capacity}]'
    if type_name in rust_types:
        return f'[{_rust_zero_literal(type_name)}; {capacity}]'
    return f'core::array::from_fn(|_| {_get_field_type(field)}::default())'


def _rust_value_stmts(field, value, lhs):
    """Statements setting the (already default-initialized) place *lhs* to *value*."""
    if not field.is_array:
        if field.field_type in ("string", "bytes") and field.size_option is None:
            data = _rust_bytes_of(value)
            padded = _rust_byte_array_literal(data.ljust(field.max_size, b"\x00"))
            return [f'{lhs}_length = {len(data)};', f'{lhs} = [{padded}];']
        if _rust_is_struct_field(field):
            stmts = []
            for name, sub_value in value.items():
                stmts.extend(_rust_value_stmts(field.type_ref.fields[name], sub_value,
                                               f'{lhs}.{_escape_rust_field_name(name)}'))
            return stmts
        return [f'{lhs} = {_rust_element_expr(field, value)};']
    capacity = field.size_option if field.size_option is not None else field.max_size
    stmts = [f'{lhs} = {_rust_reset_expr(field, capacity)};']
    if field.size_option is None:
        stmts.append(f'{lhs}_count = {len(value)};')
    for index, item in enumerate(value):
        stmts.append(f'{lhs}[{index}] = {_rust_element_expr(field, item)};')
    return stmts


def _rust_is_composite_default(field):
    return field.default is not None and (field.is_array or _rust_is_struct_field(field)
                                          or isinstance(field.default, (bytes, bytearray)))


def _rust_is_message_type(field):
    """True for a nested message field (or array of them): Clone, but not Copy."""
    return not field.is_enum and _normalize_bytes_type(field.field_type) not in rust_types


def _rust_field_members(field):
    """Struct members a schema field declares: itself, then its `_count`/`_length`."""
    var = _escape_rust_field_name(field.name)
    if field.is_array and field.size_option is None and field.max_size is not None:
        return [var, f'{field.name}_count']
    if (not field.is_array and _normalize_bytes_type(field.field_type) == "string"
            and field.size_option is None and field.max_size is not None):
        return [var, f'{field.name}_length']
    return [var]


def _disc_as_u16(oneof):
    """Cast that widens a oneof discriminator to u16 for matching on variant ids (a msgid
    discriminator already is one: clippy::unnecessary_cast)."""
    return '' if oneof.discriminator_type == "msgid" else ' as u16'


def _rust_default_helpers(msg):
    """reset() / is_default() / <field>_is_default() (compared by encoding)."""
    r = '\n    /// Reset every field to its schema default.\n'
    r += '    pub fn reset(&mut self) { *self = Self::default(); }\n'
    r += '\n    /// True when this message encodes exactly like one at its schema defaults.\n'
    r += '    pub fn is_default(&self) -> bool { Self::same_encoding_(self, &Self::default()) }\n'
    all_members = {m for f in msg.fields.values() for m in _rust_field_members(f)}
    for oneof_name, oneof in msg.oneofs.items():
        all_members.add(f'{oneof_name}_bytes')
        if oneof.auto_discriminator:
            all_members.add(f'{oneof_name}_discriminator')
    for field in msg.fields.values():
        var = _escape_rust_field_name(field.name)
        members = _rust_field_members(field)
        # Only nested messages are Clone without being Copy (clippy::clone_on_copy).
        value = f'self.{var}.clone()' if _rust_is_message_type(field) else f'self.{var}'
        inits = [f'{var}: {value}'] + [f'{m}: self.{m}' for m in members[1:]]
        if set(members) != all_members:  # clippy::needless_update
            inits.append('..Self::default()')
        r += f'\n    /// True when field `{field.name}` holds its schema default.\n'
        r += f'    pub fn {field.name}_is_default(&self) -> bool {{\n'
        r += f'        let probe = Self {{ {", ".join(inits)} }};\n'
        r += '        Self::same_encoding_(&probe, &Self::default())\n'
        r += '    }\n'
    r += '\n    fn same_encoding_(a: &Self, b: &Self) -> bool {\n'
    r += '        let mut x = [0u8; Self::SIZE + 1];\n'
    r += '        let mut y = [0u8; Self::SIZE + 1];\n'
    r += '        let nx = a.pack(&mut x);\n'
    r += '        let ny = b.pack(&mut y);\n'
    r += '        x[..nx] == y[..ny]\n'
    r += '    }\n'
    return r


def _generate_default_impl(msg, struct_name):
    """Generate manual Default implementation for structs with large arrays."""
    composite = [f for f in msg.fields.values() if _rust_is_composite_default(f)]
    result = f'impl Default for {struct_name} {{\n'
    result += '    fn default() -> Self {\n'
    result += '        let mut v = Self {\n' if composite else '        Self {\n'
    for field in msg.fields.values():
        var_name = _escape_rust_field_name(field.name)
        type_name = _normalize_bytes_type(field.field_type)
        if field.is_array:
            if field.size_option is not None:
                if type_name == "string":
                    elem_size = field.element_size if field.element_size else 16
                    result += f'            {var_name}: [[0u8; {elem_size}]; {field.size_option}],\n'
                elif type_name in rust_types:
                    zero = _rust_zero_literal(type_name)
                    result += f'            {var_name}: [{zero}; {field.size_option}],\n'
                else:
                    nested_type = _get_field_type(field)
                    result += f'            {var_name}: core::array::from_fn(|_| {nested_type}::default()),\n'
            elif field.max_size is not None:
                result += f'            {var_name}_count: 0,\n'
                if type_name == "string":
                    elem_size = field.element_size if field.element_size else 16
                    result += f'            {var_name}: [[0u8; {elem_size}]; {field.max_size}],\n'
                elif type_name in rust_types:
                    zero = _rust_zero_literal(type_name)
                    result += f'            {var_name}: [{zero}; {field.max_size}],\n'
                else:
                    nested_type = _get_field_type(field)
                    result += f'            {var_name}: core::array::from_fn(|_| {nested_type}::default()),\n'
        elif type_name == "string":
            default_text = _rust_bytes_of(field.default) if field.default is not None else b""
            if field.size_option is not None:
                if default_text:
                    padded = _rust_byte_array_literal(default_text.ljust(field.size_option, b"\x00"))
                    result += f'            {var_name}: [{padded}],\n'
                else:
                    result += f'            {var_name}: [0u8; {field.size_option}],\n'
            elif field.max_size is not None:
                if default_text:
                    padded = _rust_byte_array_literal(default_text.ljust(field.max_size, b"\x00"))
                    result += f'            {var_name}_length: {len(default_text)},\n'
                    result += f'            {var_name}: [{padded}],\n'
                else:
                    result += f'            {var_name}_length: 0,\n'
                    result += f'            {var_name}: [0u8; {field.max_size}],\n'
            else:
                result += f'            {var_name}: Default::default(),\n'
        elif field.default is not None and not _rust_is_struct_field(field):
            result += f'            {var_name}: {_rust_scalar_default_literal(field)},\n'
        else:
            result += f'            {var_name}: Default::default(),\n'
    for oneof_name, oneof in msg.oneofs.items():
        if oneof.auto_discriminator:
            result += f'            {oneof_name}_discriminator: 0,\n'
        result += f'            {oneof_name}_bytes: [0u8; {oneof.size}],\n'
    if composite:
        result += '        };\n'
        for field in composite:
            for stmt in _rust_value_stmts(field, field.default, f'v.{_escape_rust_field_name(field.name)}'):
                result += f'        {stmt}\n'
        result += '        v\n'
    else:
        result += '        }\n'
    result += '    }\n'
    result += '}\n\n'
    return result


class MessageRustGen():
    @staticmethod
    def generate(msg, package=None, equality=False):
        """Generate a Rust struct and impl for a message."""
        struct_name = _rust_struct_name(msg.package, msg.name)
        const_prefix = _rust_const_prefix(msg.package, msg.name)

        result = ''

        # Emit nested enum definitions before the struct (Rust has no nested types in structs)
        for enum_name, enum in msg.enums.items():
            result += EnumRustGen.generate_for_message(enum, struct_name)
            result += '\n'

        # Doc comments go right above the struct's attributes so rustdoc attaches them to
        # the struct, not to a nested enum emitted before it.
        for line in render_line_comments(msg.comments, '///'):
            result += line + '\n'

        # Derive attributes (Default is manually implemented if large arrays are present)
        needs_manual_default = _needs_manual_default(msg)
        eq_derive = ', PartialEq' if equality else ''
        result += _camel_case_allow(struct_name)
        if needs_manual_default:
            result += f'#[derive(Debug, Clone{eq_derive})]\n'
        else:
            result += f'#[derive(Debug, Clone, Default{eq_derive})]\n'
        result += 'pub struct %s {\n' % struct_name

        # Regular fields
        for key, field in msg.fields.items():
            for line in render_line_comments(field.comments, '///', indent='    '):
                result += line + '\n'
            decl = _generate_field_decl(field)
            result += decl + '\n'

        # Oneof fields: discriminator + raw bytes storage (union semantics)
        for oneof_name, oneof in msg.oneofs.items():
            for line in render_line_comments(oneof.comments, '///', indent='    '):
                result += line + '\n'
            if oneof.auto_discriminator:
                if oneof.discriminator_type == "msgid":
                    result += f'    pub {oneof_name}_discriminator: u16,  // Auto-generated message ID discriminator\n'
                else:
                    result += f'    pub {oneof_name}_discriminator: u8,  // Field order discriminator\n'
            result += f'    pub {oneof_name}_bytes: [u8; {oneof.size}],  // Union storage: max of all variant sizes\n'

        result += '}\n\n'

        # Manual Default implementation if needed
        if needs_manual_default:
            result += _generate_default_impl(msg, struct_name)

        # Constants
        has_msg_id = msg.id is not None
        is_variable = _msg_is_variable(msg)
        is_empty = not msg.fields and not msg.oneofs
        if has_msg_id:
            msg_id_value = msg.id
            if package and package.package_id is not None:
                msg_id_value = (package.package_id << 8) | msg.id
            magic1 = msg.magic_bytes[0] if msg.magic_bytes else 0
            magic2 = msg.magic_bytes[1] if msg.magic_bytes else 0
            result += f'pub const {const_prefix}_MSG_ID: u16 = {msg_id_value};\n'
            result += f'pub const {const_prefix}_MAX_SIZE: usize = {msg.size};\n'
            result += f'pub const {const_prefix}_BASE_SIZE: usize = {msg.base_size};\n'
            result += f'pub const {const_prefix}_MAGIC1: u8 = {magic1};\n'
            result += f'pub const {const_prefix}_MAGIC2: u8 = {magic2};\n'
        else:
            result += f'pub const {const_prefix}_MAX_SIZE: usize = {msg.size};\n'

        result += '\n'

        # impl block
        result += 'impl %s {\n' % struct_name

        if has_msg_id:
            result += f'    pub const MSG_ID: u16 = {const_prefix}_MSG_ID;\n'
            result += f'    pub const MAX_SIZE: usize = {const_prefix}_MAX_SIZE;\n'
            result += f'    pub const SIZE: usize = {const_prefix}_MAX_SIZE;\n'
            result += f'    pub const BASE_SIZE: usize = {const_prefix}_BASE_SIZE;\n'
            result += f'    pub const MAGIC1: u8 = {const_prefix}_MAGIC1;\n'
            result += f'    pub const MAGIC2: u8 = {const_prefix}_MAGIC2;\n'
            result += f'    pub const IS_VARIABLE: bool = {str(is_variable).lower()};\n'
        else:
            result += f'    pub const MAX_SIZE: usize = {const_prefix}_MAX_SIZE;\n'
            result += f'    pub const SIZE: usize = {const_prefix}_MAX_SIZE;\n'

        # Wire-format bytes with schema [default=...] values applied to unset
        # fields (zero elsewhere). Used by the fixed-message unpack below to pad
        # a short buffer so missing trailing bytes resolve to the schema default
        # instead of always zero. (A variable message's _unpack_fixed needs the
        # whole buffer, and _unpack_variable pads its extensions inline.)
        has_defaults = msg.default_bytes and msg.default_bytes != b"\x00" * msg.size
        if has_defaults and not is_variable:  # a variable message pads extensions inline
            result += f'    const DEFAULT_BYTES: [u8; {msg.size}] = [{_rust_byte_array_literal(msg.default_bytes)}];\n'

        # Oneof accessor methods. Variants can be messages/structs, but also primitives,
        # enums and fixed strings/bytes (the documented `oneof value { float t; ... }`):
        # those have no unpack()/pack_max_size(), so they are read and written in place.
        for oneof_name, oneof in msg.oneofs.items():
            for field_name, field in oneof.fields.items():
                store = f'self.{oneof_name}_bytes'
                disc = ''
                if oneof.auto_discriminator:
                    if oneof.discriminator_type == "msgid":
                        nested = _rust_struct_name(getattr(field, "type_package", None) or field.package, field.field_type)
                        disc = f'        self.{oneof_name}_discriminator = {nested}::MSG_ID;\n'
                    else:
                        # field_order: the 1-based index of this field
                        idx = list(oneof.fields.keys()).index(field_name) + 1
                        disc = f'        self.{oneof_name}_discriminator = {idx};\n'
                clear = f'        {store} = [0u8; {oneof.size}];\n'
                ftype = _normalize_bytes_type(field.field_type)
                if ftype == "string" and field.size_option is not None:
                    n = field.size_option
                    rtype, arg = f'[u8; {n}]', f'value: &[u8; {n}]'
                    getter = f'<[u8; {n}]>::try_from(&{store}[..{n}]).ok()'
                    setter = clear + f'        {store}[..{n}].copy_from_slice(value);\n'
                elif field.is_enum:
                    rtype = _get_field_type(field)
                    arg = f'value: {rtype}'
                    getter = f'{rtype}::from_u8({store}[0])'
                    setter = clear + f'        {store}[0] = value as u8;\n'
                elif field.is_default_type and field.field_type == "bool":
                    rtype, arg = 'bool', 'value: bool'
                    getter = f'Some({store}[0] != 0)'
                    setter = clear + f'        {store}[0] = value as u8;\n'
                elif field.is_default_type:
                    rtype = rust_types[field.field_type]
                    width = _RUST_PRIMITIVE_WIDTH[rtype]
                    arg = f'value: {rtype}'
                    getter = f'{store}[..{width}].try_into().ok().map({rtype}::from_le_bytes)'
                    setter = clear + f'        {store}[..{width}].copy_from_slice(&value.to_le_bytes());\n'
                else:
                    rtype = _rust_struct_name(getattr(field, "type_package", None) or field.package, field.field_type)
                    arg = f'msg: &{rtype}'
                    # A4: slice to exactly MAX_SIZE so unpack dispatches to the fixed path
                    getter = f'{rtype}::unpack(&{store}[..{rtype}::MAX_SIZE])'
                    setter = (f'        let mut tmp = [0u8; {oneof.size}];\n'
                              f'        msg.pack_max_size(&mut tmp);\n'
                              f'        {store}.copy_from_slice(&tmp[..{oneof.size}]);\n')
                result += f'\n    /// Get {field_name} from the {oneof_name} oneof.\n'
                result += f'    pub fn get_{field_name}(&self) -> Option<{rtype}> {{\n'
                result += f'        {getter}\n'
                result += f'    }}\n'
                result += f'\n    /// Set {field_name} in the {oneof_name} oneof.\n'
                result += f'    pub fn set_{field_name}(&mut self, {arg}) {{\n'
                result += disc + setter
                result += f'    }}\n'

        # Helper to generate oneof pack code
        def _pack_oneofs(result, variable_pack=False):
            for oneof_name, oneof in msg.oneofs.items():
                if oneof.auto_discriminator:
                    if oneof.discriminator_type == "msgid":
                        result += f'        // Oneof {oneof_name} discriminator (msgid)\n'
                        result += f'        buf[_pos.._pos+2].copy_from_slice(&self.{oneof_name}_discriminator.to_le_bytes());\n'
                        result += f'        _pos += 2;\n'
                    else:
                        result += f'        // Oneof {oneof_name} discriminator (field_order)\n'
                        result += f'        buf[_pos] = self.{oneof_name}_discriminator;\n'
                        result += f'        _pos += 1;\n'
                if oneof.variable and variable_pack:
                    result += f'        // Oneof {oneof_name} variable-length union bytes\n'
                    result += f'        let _{oneof_name}_raw_len: u16 = match self.{oneof_name}_discriminator{_disc_as_u16(oneof)} {{\n'
                    for disc_val, field_name, field_size in oneof.variant_info:
                        result += f'            {disc_val} => {field_size},  // {field_name}\n'
                    result += f'            _ => 0,\n'
                    result += f'        }};\n'
                    if oneof.min_size_override:
                        result += f'        let _{oneof_name}_len: u16 = if _{oneof_name}_raw_len < {oneof.min_size_override} {{ {oneof.min_size_override} }} else {{ _{oneof_name}_raw_len }};\n'
                    else:
                        result += f'        let _{oneof_name}_len: u16 = _{oneof_name}_raw_len;\n'
                    result += f'        buf[_pos.._pos+2].copy_from_slice(&_{oneof_name}_len.to_le_bytes());\n'
                    result += f'        _pos += 2;\n'
                    result += f'        buf[_pos.._pos+_{oneof_name}_raw_len as usize].copy_from_slice(&self.{oneof_name}_bytes[.._{oneof_name}_raw_len as usize]);\n'
                    if oneof.min_size_override:
                        result += f'        if _{oneof_name}_len > _{oneof_name}_raw_len {{\n'
                        result += f'            buf[_pos+_{oneof_name}_raw_len as usize.._pos+_{oneof_name}_len as usize].fill(0);\n'
                        result += f'        }}\n'
                    result += f'        _pos += _{oneof_name}_len as usize;\n'
                elif oneof.variable and not variable_pack:
                    # A3: pack_max_size must write full fixed-size oneof bytes (no length prefix)
                    result += f'        // Oneof {oneof_name} union bytes (fixed-size pad to {oneof.size})\n'
                    result += f'        buf[_pos.._pos+{oneof.size}].copy_from_slice(&self.{oneof_name}_bytes);\n'
                    result += f'        _pos += {oneof.size};\n'
                elif variable_pack and oneof.auto_discriminator:
                    _min_sz = oneof.min_size_override or 0
                    _trim_label = f'trimmed union bytes (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union bytes'
                    result += f'        // Oneof {oneof_name} {_trim_label}\n'
                    result += f'        let _{oneof_name}_tlen: usize = match self.{oneof_name}_discriminator{_disc_as_u16(oneof)} {{\n'
                    for disc_val, field_name, field_size in oneof.variant_info:
                        result += f'            {disc_val} => {max(field_size, _min_sz)},  // {field_name}\n'
                    result += f'            _ => {_min_sz},\n'
                    result += f'        }};\n'
                    result += f'        buf[_pos.._pos+_{oneof_name}_tlen].copy_from_slice(&self.{oneof_name}_bytes[.._{oneof_name}_tlen]);\n'
                    result += f'        _pos += _{oneof_name}_tlen;\n'
                else:
                    result += f'        // Oneof {oneof_name} union bytes\n'
                    result += f'        buf[_pos.._pos+{oneof.size}].copy_from_slice(&self.{oneof_name}_bytes);\n'
                    result += f'        _pos += {oneof.size};\n'
            return result

        # pack method (variable-length for IS_VARIABLE, same as pack_max_size for fixed)
        result += '\n    /// Serialize the message into a byte buffer. Returns bytes written.\n'
        if is_variable:
            result += '    /// For variable messages, only actual data is written (not padded to MAX_SIZE).\n'
        result += '    pub fn pack(&self, buf: &mut [u8]) -> usize {\n'
        if is_empty:
            result += '        let _ = buf;  // a message without fields writes nothing\n'
            result += '        0\n'
        else:
            result += '        let mut _pos = 0usize;\n'
            for key, field in msg.fields.items():
                pack_code = _generate_pack_field(field, variable=is_variable)
                if pack_code:
                    result += pack_code + '\n'
            result = _pack_oneofs(result, variable_pack=is_variable)
            result += '        _pos\n'
        result += '    }\n'

        # pack_max_size method (always fixed-size, writes MAX_SIZE bytes)
        result += '\n    /// Serialize the message to exactly MAX_SIZE bytes (fixed-size encoding).\n'
        result += '    /// Use this for profiles without a length field (sensor, ipc).\n'
        result += '    pub fn pack_max_size(&self, buf: &mut [u8]) -> usize {\n'
        if is_empty:
            result += '        let _ = buf;  // a message without fields writes nothing\n'
            result += '        0\n'
        else:
            result += '        let mut _pos = 0usize;\n'
            for key, field in msg.fields.items():
                pack_code = _generate_pack_field(field, variable=False)
                if pack_code:
                    result += pack_code + '\n'
            result = _pack_oneofs(result)
            if is_variable and any(o.variable for o in msg.oneofs.values()):
                # MAX_SIZE counts the wire-only length prefix of a variable oneof, which the fixed
                # layout does not carry: top up with zeros so the frame is exactly MAX_SIZE bytes
                # (what minimal-profile readers expect).
                result += '        while _pos < Self::MAX_SIZE {\n'
                result += '            buf[_pos] = 0;\n'
                result += '            _pos += 1;\n'
                result += '        }\n'
            result += '        _pos\n'
        result += '    }\n'

        # unpack method - smart dispatch for variable messages
        result += '\n    /// Deserialize a message from a byte buffer. Returns None if buffer is too small.\n'
        if is_variable:
            result += '    /// For variable messages: if buf.len() == MAX_SIZE, uses fixed-size reading;\n'
            result += '    /// otherwise uses variable-length reading.\n'
        result += '    pub fn unpack(buf: &[u8]) -> Option<Self> {\n'

        if is_variable:
            has_variable_oneof = any(o.variable for o in msg.oneofs.values())
            if has_variable_oneof:
                # Variable oneof: memcpy shortcut invalid (wire has length prefix, struct doesn't)
                result += '        // Variable oneof message - always use variable-length unpack\n'
                result += '        Self::_unpack_variable(buf)\n'
                result += '    }\n'
            else:
                result += '        if buf.len() == Self::MAX_SIZE {\n'
                result += '            Self::_unpack_fixed(buf)\n'
                result += '        } else {\n'
                result += '            Self::_unpack_variable(buf)\n'
                result += '        }\n'
                result += '    }\n'

            # Helper to build unpack body
            def _build_unpack_body(result, variable_mode, indent='        '):
                field_names = []
                min_guard = "Self::SIZE"
                if variable_mode:
                    min_guard = "Self::MIN_SIZE"
                    if any(o.discriminator_type is not None and not o.variable for o in msg.oneofs.values()):
                        structural_min_size = msg.min_size
                        for oneof in msg.oneofs.values():
                            if oneof.discriminator_type is not None and not oneof.variable:
                                structural_min_size -= oneof.min_wire_size()
                                structural_min_size += oneof.min_size_override or 0
                        min_guard = str(structural_min_size)
                result += f'{indent}if buf.len() < {min_guard} {{ return None; }}\n'
                result += f'{indent}let mut _pos = 0usize;\n'
                result += f'{indent}#[allow(unused_variables)]\n'
                result += f'{indent}let _ = _pos;\n'
                # Wire evolution: extension fields form a contiguous trailing block
                # (guaranteed by the extensions_start numbering rule). The moment we
                # reach the first one, rebind buf/_pos to a zero-padded, fixed-width
                # slice sized to the extension region's max width so every read below
                # succeeds whether an older sender omitted the extensions (short buf,
                # zero-filled) or a newer sender appended more than we know about
                # (long buf, extras ignored). Only meaningful for the true
                # variable-length wire format (variable_mode) - the fixed/minimal-
                # profile encoding already requires an exact-length buffer.
                ext_width = msg.size - msg.base_size
                emitted_ext_pad = False
                for key, field in msg.fields.items():
                    if variable_mode and ext_width > 0 and getattr(field, 'is_extension', False) and not emitted_ext_pad:
                        ext_default = msg.default_bytes[msg.base_size:msg.base_size + ext_width] if msg.default_bytes else b""
                        if ext_default and ext_default != b"\x00" * ext_width:
                            # Extension fields declare schema defaults: pad with
                            # those instead of zero, so a base-only (older
                            # sender) frame decodes with the defaults rather
                            # than zero for the fields it never sent.
                            result += f'{indent}let mut _ext_padded: [u8; {ext_width}] = [{_rust_byte_array_literal(ext_default)}];\n'
                        else:
                            result += f'{indent}let mut _ext_padded = [0u8; {ext_width}];\n'
                        result += f'{indent}let _ext_n = buf.len().saturating_sub(_pos).min({ext_width});\n'
                        result += f'{indent}_ext_padded[.._ext_n].copy_from_slice(&buf[_pos.._pos + _ext_n]);\n'
                        result += f'{indent}let buf = &_ext_padded[..];\n'
                        result += f'{indent}let mut _pos = 0usize;\n'
                        emitted_ext_pad = True
                    unpack_code = _generate_unpack_field(field, variable=variable_mode)
                    if unpack_code:
                        result += unpack_code + '\n'
                    field_names.extend(_get_field_var_names(field))
                oneof_var_names = []
                for oneof_name, oneof in msg.oneofs.items():
                    if oneof.auto_discriminator:
                        if oneof.discriminator_type == "msgid":
                            # A1: safe read
                            result += f'{indent}let {oneof_name}_discriminator = u16::from_le_bytes(buf.get(_pos.._pos+2)?.try_into().ok()?);\n'
                            result += f'{indent}_pos += 2;\n'
                            oneof_var_names.append(f'{oneof_name}_discriminator')
                        else:
                            # A1: safe read
                            result += f'{indent}let {oneof_name}_discriminator = *buf.get(_pos)?;\n'
                            result += f'{indent}_pos += 1;\n'
                            oneof_var_names.append(f'{oneof_name}_discriminator')
                    result += f'{indent}let mut {oneof_name}_bytes = [0u8; {oneof.size}];\n'
                    if oneof.variable and variable_mode:
                        # A1: safe read
                        result += f'{indent}let _{oneof_name}_len = u16::from_le_bytes(buf.get(_pos.._pos+2)?.try_into().ok()?) as usize;\n'
                        result += f'{indent}_pos += 2;\n'
                        result += f'{indent}if _pos + _{oneof_name}_len > buf.len() {{ return None; }}\n'
                        result += f'{indent}let _copy = _{oneof_name}_len.min({oneof.size});\n'
                        # A1: safe slice
                        result += f'{indent}{oneof_name}_bytes[.._copy].copy_from_slice(buf.get(_pos.._pos+_copy)?);\n'
                        result += f'{indent}_pos += _{oneof_name}_len;\n'
                    elif variable_mode and oneof.auto_discriminator:
                        _min_sz = oneof.min_size_override or 0
                        _trim_label = f'trimmed union read (min_size={oneof.min_size_override})' if oneof.min_size_override else 'trimmed union read'
                        _trailing = oneof_name == list(msg.oneofs.keys())[-1]
                        result += f'{indent}// Oneof {oneof_name} {_trim_label}\n'
                        result += f'{indent}let _{oneof_name}_avail: usize = buf.len().saturating_sub(_pos);\n'
                        result += f'{indent}let (_{oneof_name}_min, _{oneof_name}_max, _{oneof_name}_vsize): (usize, usize, usize) = match {oneof_name}_discriminator{_disc_as_u16(oneof)} {{\n'
                        for _i, (disc_val, field_name, field_size) in enumerate(oneof.variant_info):
                            result += f'{indent}    {disc_val} => ({oneof.variant_min_wire(_i)}, {oneof.variant_max_wire(_i)}, {field_size}),  // {field_name}\n'
                        result += f'{indent}    _ => ({_min_sz}, {_min_sz}, 0),\n'
                        result += f'{indent}}};\n'
                        result += f'{indent}if _{oneof_name}_avail < _{oneof_name}_min {{ return None; }}\n'
                        _defaults = [(oneof.variant_info[_i][0], oneof.variant_extra[_i][1]) for _i in range(len(oneof.variant_info)) if oneof.variant_extra[_i][1]]
                        disc = f'{oneof_name}_discriminator{_disc_as_u16(oneof)}'
                        if len(_defaults) == 1:  # clippy::single_match
                            disc_val, def_bytes = _defaults[0]
                            result += f'{indent}if {disc} == {disc_val} {{\n'
                            result += f'{indent}    {oneof_name}_bytes[..{len(def_bytes)}].copy_from_slice(&[{_rust_byte_array_literal(def_bytes)}]);\n'
                            result += f'{indent}}}\n'
                        elif _defaults:
                            result += f'{indent}match {disc} {{\n'
                            for disc_val, def_bytes in _defaults:
                                result += f'{indent}    {disc_val} => {oneof_name}_bytes[..{len(def_bytes)}].copy_from_slice(&[{_rust_byte_array_literal(def_bytes)}]),\n'
                            result += f'{indent}    _ => {{}}\n'
                            result += f'{indent}}}\n'
                        result += f'{indent}let _copy = _{oneof_name}_avail.min(_{oneof_name}_vsize);\n'
                        # A1: safe slice
                        result += f'{indent}{oneof_name}_bytes[.._copy].copy_from_slice(buf.get(_pos.._pos+_copy)?);\n'
                        if _trailing:
                            result += f'{indent}_pos += _{oneof_name}_avail;\n'
                        else:
                            result += f'{indent}_pos += _{oneof_name}_avail.min(_{oneof_name}_max);\n'
                    else:
                        # A1: safe slice
                        result += f'{indent}{oneof_name}_bytes.copy_from_slice(buf.get(_pos.._pos+{oneof.size})?);\n'
                        result += f'{indent}_pos += {oneof.size};\n'
                    oneof_var_names.append(f'{oneof_name}_bytes')
                result += f'{indent}Some(Self {{\n'
                for var in field_names:
                    result += f'{indent}    {var},\n'
                for var in oneof_var_names:
                    result += f'{indent}    {var},\n'
                result += f'{indent}}})\n'
                return result

            # MIN_SIZE constant for variable messages. Extension fields
            # contribute nothing: an older sender omits them entirely, so the
            # smallest valid payload is base fields only (matches msg.min_size).
            result += '\n    /// Calculate minimum serialized size (all variable fields empty).\n'
            min_size = 0
            for field in msg.fields.values():
                if getattr(field, 'is_extension', False):
                    continue
                if field.is_array:
                    if field.max_size is not None:
                        min_size += 2 if field.max_size > 255 else 1  # just the count
                    elif field.size_option is not None:
                        ts = rust_type_sizes.get(field.field_type, 1)
                        elem_size = field.element_size if (field.field_type in ("string", "bytes") and field.element_size) else ts
                        if field.field_type in ("string", "bytes"):
                            elem_size = field.element_size if field.element_size else 16
                        min_size += field.size_option * elem_size
                    else:
                        min_size += field.size if field.size else 0
                elif field.field_type in ("string", "bytes"):
                    if field.max_size is not None and field.size_option is None:
                        min_size += 2 if field.max_size > 255 else 1  # just the length
                    elif field.size_option is not None:
                        min_size += field.size_option
                    else:
                        min_size += field.size if field.size else 0
                else:
                    min_size += field.size if field.size else 0
            for oneof in msg.oneofs.values():
                if oneof.variable:
                    min_size += 2  # length prefix only; minimum payload is 0 bytes
                    if oneof.min_size_override:
                        min_size += oneof.min_size_override  # min_size guarantee
                elif oneof.auto_discriminator:
                    min_size += oneof.min_wire_size()  # smallest valid trimmed payload
                else:
                    min_size += oneof.size
                if oneof.auto_discriminator:
                    min_size += 2 if oneof.discriminator_type == "msgid" else 1
            result += f'    pub const MIN_SIZE: usize = {min_size};\n'

            # Fixed unpack (for sensor/ipc profiles where payload is MAX_SIZE)
            result += '\n    fn _unpack_fixed(buf: &[u8]) -> Option<Self> {\n'
            result = _build_unpack_body(result, variable_mode=False, indent='        ')
            result += '    }\n'

            # Variable unpack (for standard/bulk/network profiles where payload is variable)
            result += '\n    fn _unpack_variable(buf: &[u8]) -> Option<Self> {\n'
            result = _build_unpack_body(result, variable_mode=True, indent='        ')
            result += '    }\n'
        elif is_empty:
            result += '        let _ = buf;  // a message without fields reads nothing\n'
            result += '        Some(Self {})\n'
            result += '    }\n'
        else:
            # Fixed message: simple unpack.
            # Wire evolution: fill any bytes an older sender omitted (a shorter
            # buffer) with the schema default (zero if none declared); ignore
            # any trailing bytes a newer sender appended (a longer buffer).
            # Padding into a fixed Self::SIZE-length array up front means
            # every field read below always has the bytes it expects, so callers
            # never need to pad or truncate the buffer themselves.
            if has_defaults:
                result += '        let mut _padded = Self::DEFAULT_BYTES;\n'
            else:
                result += '        let mut _padded = [0u8; Self::SIZE];\n'
            result += '        let _n = buf.len().min(Self::SIZE);\n'
            result += '        _padded[.._n].copy_from_slice(&buf[.._n]);\n'
            result += '        let buf = &_padded[..];\n'
            result += '        let mut _pos = 0usize;\n'
            result += '        #[allow(unused_variables)]\n'
            result += '        let _ = _pos;\n'
            field_names = []
            for key, field in msg.fields.items():
                unpack_code = _generate_unpack_field(field, variable=False)
                if unpack_code:
                    result += unpack_code + '\n'
                field_names.extend(_get_field_var_names(field))
            oneof_var_names = []
            for oneof_name, oneof in msg.oneofs.items():
                if oneof.auto_discriminator:
                    if oneof.discriminator_type == "msgid":
                        # A1: safe read
                        result += f'        let {oneof_name}_discriminator = u16::from_le_bytes(buf.get(_pos.._pos+2)?.try_into().ok()?);\n'
                        result += f'        _pos += 2;\n'
                        oneof_var_names.append(f'{oneof_name}_discriminator')
                    else:
                        # A1: safe read
                        result += f'        let {oneof_name}_discriminator = *buf.get(_pos)?;\n'
                        result += f'        _pos += 1;\n'
                        oneof_var_names.append(f'{oneof_name}_discriminator')
                result += f'        let mut {oneof_name}_bytes = [0u8; {oneof.size}];\n'
                if oneof.variable:
                    # A1: safe read
                    result += f'        let _{oneof_name}_len = u16::from_le_bytes(buf.get(_pos.._pos+2)?.try_into().ok()?) as usize;\n'
                    result += f'        _pos += 2;\n'
                    result += f'        if _pos + _{oneof_name}_len > buf.len() {{ return None; }}\n'
                    result += f'        let _copy = _{oneof_name}_len.min({oneof.size});\n'
                    # A1: safe slice
                    result += f'        {oneof_name}_bytes[.._copy].copy_from_slice(buf.get(_pos.._pos+_copy)?);\n'
                    result += f'        _pos += _{oneof_name}_len;\n'
                else:
                    # A1: safe slice
                    result += f'        {oneof_name}_bytes.copy_from_slice(buf.get(_pos.._pos+{oneof.size})?);\n'
                    result += f'        _pos += {oneof.size};\n'
                oneof_var_names.append(f'{oneof_name}_bytes')
            result += '        Some(Self {\n'
            for var in field_names:
                result += f'            {var},\n'
            for var in oneof_var_names:
                result += f'            {var},\n'
            result += '        })\n'
            result += '    }\n'

        # message_info method for messages with ID
        if has_msg_id:
            result += '\n    /// Get message info (size + magic numbers) for frame parsing.\n'
            result += '    pub fn message_info() -> crate::frame_base::MessageInfo {\n'
            if is_variable:
                # Variable messages: emit min_size so the reader can detect length errors
                result += f'        crate::frame_base::MessageInfo::new_variable(Self::MAX_SIZE, Self::MAGIC1, Self::MAGIC2, Self::BASE_SIZE, Self::MIN_SIZE)\n'
            else:
                result += f'        crate::frame_base::MessageInfo::new_with_base_size(Self::MAX_SIZE, Self::MAGIC1, Self::MAGIC2, Self::BASE_SIZE)\n'
            result += '    }\n'
            result += _rust_default_helpers(msg)

        result += '}\n\n'

        # Implement StructFrameMessage for messages with IDs
        if has_msg_id:
            result += f'impl crate::frame_base::StructFrameMessage for {struct_name} {{\n'
            result += f'    const MSG_ID: u16 = {const_prefix}_MSG_ID;\n'
            result += f'    const MAX_SIZE: usize = {const_prefix}_MAX_SIZE;\n'
            result += f'    const MAGIC1: u8 = {const_prefix}_MAGIC1;\n'
            result += f'    const MAGIC2: u8 = {const_prefix}_MAGIC2;\n'
            # Only emit BASE_SIZE override when it differs from MAX_SIZE (extension messages).
            if msg.base_size < msg.size:
                result += f'    const BASE_SIZE: usize = {const_prefix}_BASE_SIZE;\n'
            result += f'    const IS_VARIABLE: bool = {str(is_variable).lower()};\n'
            result += f'    fn pack(&self, buf: &mut [u8]) -> usize {{ Self::pack(self, buf) }}\n'
            result += f'    fn pack_max_size(&self, buf: &mut [u8]) -> usize {{ Self::pack_max_size(self, buf) }}\n'
            result += f'    fn unpack(buf: &[u8]) -> Option<Self> {{ Self::unpack(buf) }}\n'
            # A variable oneof's wire form can be exactly MAX_SIZE bytes, the same length as
            # the fixed layout minimal profiles send, so unpack() cannot tell them apart. The
            # frame records which layout it carried; use that. (A discriminator-less variable
            # oneof has no readable fixed layout and is always wire-decoded.)
            has_variable_oneof = any(o.variable for o in msg.oneofs.values())
            wire_only_oneof = any(o.variable and o.discriminator_type is None for o in msg.oneofs.values())
            if is_variable and has_variable_oneof and not wire_only_oneof:
                result += f'    fn unpack_frame(info: &crate::frame_base::FrameMsgInfo) -> Option<Self> {{\n'
                result += f'        match info.variable_encoding {{\n'
                result += f'            Some(false) => Self::_unpack_fixed(&info.msg_data),\n'
                result += f'            Some(true) => Self::_unpack_variable(&info.msg_data),\n'
                result += f'            None => Self::unpack(&info.msg_data),\n'
                result += f'        }}\n'
                result += f'    }}\n'
            result += f'}}\n\n'

        return result
class FileRustGen():
    """Generator for Rust files from proto definitions."""

    @staticmethod
    def generate(package, equality=False):
        """Generate Rust source code for a package."""
        result = []

        # File header
        result.append('// Automatically generated struct-frame Rust code\n')
        result.append(f'// Generated by struct-frame {version}\n')
        result.append('// DO NOT EDIT - regenerate using struct-frame\n\n')

        # Collect cross-package imports
        referenced_packages = set()
        for msg in package.messages.values():
            for field in msg.fields.values():
                type_pkg = getattr(field, 'type_package', None)
                if type_pkg and type_pkg != package.name and not field.is_default_type:
                    pkg_mod = type_pkg.replace('-', '_').replace(' ', '_')
                    referenced_packages.add(pkg_mod)
            for oneof in msg.oneofs.values():
                for field in oneof.fields.values():
                    type_pkg = getattr(field, 'type_package', None)
                    if type_pkg and type_pkg != package.name and not field.is_default_type:
                        pkg_mod = type_pkg.replace('-', '_').replace(' ', '_')
                        referenced_packages.add(pkg_mod)

        # Standard imports
        result.append('use crate::frame_base::MessageInfo;\n')
        for pkg_mod in sorted(referenced_packages):
            result.append(f'use crate::{pkg_mod}::*;\n')
        result.append('\n')

        # File-level docs (own-line comments before the `package` statement)
        file_docs = format_file_docs(package, '// ')
        if file_docs:
            result.append(file_docs)

        consts = _lit.package_consts(package)
        if consts:
            result.append('// Constants\n')
            for const in consts:
                for line in _lit.doc_lines(const.comments):
                    result.append(f'/// {line}'.rstrip() + '\n')
                result.append(f'pub const {_lit.const_name(const)}: {_lit.rust_type(const.const_type)} = '
                              f'{_lit.rust_scalar(const.const_type, const.value)};\n')
            if 'WIRE_HASH' in package.consts:
                # This package's entry in the crate's combined WIRE_HASH (lib.rs).
                result.append('/// This package in `crate::WIRE_HASH` (see `combine_wire_hashes`).\n')
                result.append('pub const WIRE_PACKAGE: crate::frame_base::WirePackage = crate::frame_base::WirePackage {\n')
                result.append(f'    package_id: {package.package_id or 0},\n')
                result.append(f'    name: "{package.name}",\n')
                result.append('    wire_hash: WIRE_HASH,\n')
                result.append('};\n')
            result.append('\n')

        # Generate enums
        if package.enums:
            result.append('// ============================================================================\n')
            result.append('// Enums\n')
            result.append('// ============================================================================\n\n')
            for key, enum in package.enums.items():
                result.append(EnumRustGen.generate(enum))
                result.append('\n')

        # Generate structs (messages without IDs first, then with IDs)
        if package.messages:
            result.append('// ============================================================================\n')
            result.append('// Message Structs\n')
            result.append('// ============================================================================\n\n')
            for key, msg in package.messages.items():
                result.append(MessageRustGen.generate(msg, package=package, equality=equality))

        # Generate get_message_info function
        msgs_with_id = [(k, v) for k, v in package.messages.items() if v.id is not None]
        if msgs_with_id:
            result.append('// ============================================================================\n')
            result.append('// Message info lookup\n')
            result.append('// ============================================================================\n\n')
            result.append('/// Look up message info (size + magic bytes) by message ID.\n')
            result.append('pub fn get_message_info(msg_id: u16) -> Option<MessageInfo> {\n')
            result.append('    match msg_id {\n')
            for key, msg in msgs_with_id:
                struct_name = _rust_struct_name(msg.package, msg.name)
                msg_id_value = msg.id
                if package.package_id is not None:
                    msg_id_value = (package.package_id << 8) | msg.id
                result.append(f'        {msg_id_value} => Some({struct_name}::message_info()),\n')
            result.append('        _ => None,\n')
            result.append('    }\n')
            result.append('}\n')
        else:
            result.append('/// Look up message info (size + magic bytes) by message ID.\n')
            result.append('pub fn get_message_info(_msg_id: u16) -> Option<MessageInfo> {\n')
            result.append('    None\n')
            result.append('}\n')

        return result

    @staticmethod
    def generate_cargo_toml(crate_name='struct_frame_sdk', output_path=None):
        """Generate a Cargo.toml for the generated crate.

        If *output_path* is provided, scan it for ``test_roundtrip_*.rs`` files
        and append a ``[[bin]]`` section for each one so they can be built via
        ``cargo build --bin test_roundtrip_<pkg>``.
        """
        toml = f'''[package]
name = "{crate_name}"
version = "0.1.0"
edition = "2021"

[lib]
name = "{crate_name.replace("-", "_")}"
path = "lib.rs"

# `std` (default) adds the SDK, latency probe and link tests. Without it the crate is
# no_std and needs only `alloc`: depend on it with `default-features = false`.
[features]
default = ["std"]
std = []
'''
        if output_path and os.path.isdir(output_path):
            for fname in sorted(os.listdir(output_path)):
                if fname.startswith('test_roundtrip_') and fname.endswith('.rs'):
                    bin_name = fname[:-3]
                    toml += f'\n[[bin]]\nname = "{bin_name}"\npath = "{fname}"\n'
        return toml

    @staticmethod
    def generate_lib_rs(package_names):
        """Generate a lib.rs that mods the boilerplate and all generated packages."""
        result = '// Auto-generated lib.rs for struct-frame SDK\n'
        result += '// DO NOT EDIT - regenerate using struct-frame\n\n'
        # approx_constant: schema constants and defaults such as 3.14159 are the user's values.
        result += '#![allow(clippy::approx_constant)]\n'
        result += '// no_std: with `default-features = false` the crate needs only `core` and `alloc` (a\n'
        result += '// global allocator). The `std` feature (on by default) adds the SDK, the latency probe\n'
        result += '// and link tests, which use Mutex and HashMap.\n'
        result += '#![cfg_attr(not(feature = "std"), no_std)]\n\n'
        result += 'extern crate alloc;\n\n'
        result += '// Boilerplate SDK modules\n'
        result += 'pub mod frame_base;\n'
        result += 'pub mod frame_headers;\n'
        result += 'pub mod payload_types;\n'
        result += 'pub mod frame_profiles;\n'
        result += '#[cfg(feature = "std")]\n'
        result += 'pub mod struct_frame_sdk;\n'
        result += '// System messages (id-0 frames) and the built-in sf_system messages\n'
        result += 'pub mod system_frames;\n'
        result += 'pub mod sf_system;\n'
        result += '// SystemNode: link endpoint with the heartbeat service\n'
        result += 'pub mod system_node;\n'
        result += '// Ping/pong latency probe and link tests (sans-IO services on a SystemNode)\n'
        result += '#[cfg(feature = "std")]\n'
        result += 'pub mod latency;\n'
        result += '#[cfg(feature = "std")]\n'
        result += 'pub mod link_test;\n\n'
        result += '// Re-export main SDK items at the crate root for backward compatibility.\n'
        result += '// Prefer `use your_crate::prelude::*;` in new code.\n'
        result += 'pub use frame_base::{\n'
        result += '    combine_wire_hashes, fletcher_checksum, fletcher_checksum_ext, FrameChecksum,\n'
        result += '    FrameMsgInfo, FrameMsgStatus, MessageInfo, ParserDiagnostics, StructFrameMessage,\n'
        result += '    WirePackage,\n'
        result += '};\n'
        result += 'pub use frame_profiles::{\n'
        result += '    AccumulatingReader, BufferReader, BufferWriter, Frames, MessageInfoFn, ProfileConfig,\n'
        result += '    PROFILE_BULK_CONFIG, PROFILE_IPC_CONFIG, PROFILE_NETWORK_CONFIG,\n'
        result += '    PROFILE_SENSOR_CONFIG, PROFILE_STANDARD_CONFIG,\n'
        result += '    encode_message, encode_message_crc, encode_message_crc_ext, encode_message_minimal,\n'
        result += '    encode_minimal, encode_with_crc, encode_with_crc_ext, parse_frame, parse_minimal,\n'
        result += '    parse_with_crc,\n'
        result += '    new_bulk_reader, new_bulk_writer, new_ipc_reader, new_ipc_writer,\n'
        result += '    new_network_reader, new_network_writer, new_sensor_reader, new_sensor_writer,\n'
        result += '    new_standard_reader, new_standard_writer,\n'
        result += '};\n'
        result += '#[cfg(feature = "std")]\n'
        result += 'pub use struct_frame_sdk::{MessageHandler, SdkNode, SdkNodeIo, SendOptions, SendResult, Subscription, StructFrameSdk};\n\n'
        result += '/// Convenience prelude — preferred import for new code.\n'
        result += '/// ```rust\n'
        result += '/// use your_crate::prelude::*;\n'
        result += '/// ```\n'
        result += 'pub mod prelude {\n'
        result += '    pub use crate::frame_base::{\n'
        result += '        fletcher_checksum, fletcher_checksum_ext, FrameChecksum, FrameMsgInfo,\n'
        result += '        FrameMsgStatus, MessageInfo, ParserDiagnostics, StructFrameMessage,\n'
        result += '    };\n'
        result += '    pub use crate::frame_profiles::{\n'
        result += '        AccumulatingReader, BufferReader, BufferWriter, Frames, MessageInfoFn, ProfileConfig,\n'
        result += '        PROFILE_BULK_CONFIG, PROFILE_IPC_CONFIG, PROFILE_NETWORK_CONFIG,\n'
        result += '        PROFILE_SENSOR_CONFIG, PROFILE_STANDARD_CONFIG,\n'
        result += '        encode_message, encode_message_crc, encode_message_crc_ext, encode_message_minimal,\n'
        result += '        encode_minimal, encode_with_crc, encode_with_crc_ext, parse_frame, parse_minimal,\n'
        result += '        parse_with_crc,\n'
        result += '        new_bulk_reader, new_bulk_writer, new_ipc_reader, new_ipc_writer,\n'
        result += '        new_network_reader, new_network_writer, new_sensor_reader, new_sensor_writer,\n'
        result += '        new_standard_reader, new_standard_writer,\n'
        result += '    };\n'
        result += '    #[cfg(feature = "std")]\n'
        result += '    pub use crate::struct_frame_sdk::{MessageHandler, SdkNode, SdkNodeIo, SendOptions, SendResult, Subscription, StructFrameSdk};\n'
        result += '}\n\n'
        result += '// Generated message modules\n'
        for pkg_name in package_names:
            mod_name = pkg_name.replace('-', '_').replace(' ', '_')
            file_name = f'{pkg_name}.structframe.rs'
            result += f'#[path = "{file_name}"]\n'
            result += f'pub mod {mod_name};\n'
        result += '\n'
        result += '// Merged get_message_info that queries all packages\n'
        result += 'pub fn get_message_info(msg_id: u16) -> Option<MessageInfo> {\n'
        for pkg_name in package_names:
            mod_name = pkg_name.replace('-', '_').replace(' ', '_')
            result += f'    if let Some(info) = {mod_name}::get_message_info(msg_id) {{\n'
            result += f'        return Some(info);\n'
            result += f'    }}\n'
        result += '    None\n'
        result += '}\n'
        if package_names:
            result += '\n/// Wire hash of all the packages in this crate together (`combine_wire_hashes` over\n'
            result += '/// their `WIRE_HASH` values). Give it to the node: heartbeats carry it, so a peer\n'
            result += '/// built from another schema is reported as a schema mismatch.\n'
            result += 'pub const WIRE_HASH: u32 = frame_base::combine_wire_hashes(&[\n'
            for pkg_name in package_names:
                mod_name = pkg_name.replace('-', '_').replace(' ', '_')
                result += f'    {mod_name}::WIRE_PACKAGE,\n'
            result += ']);\n'
        return result


class TestRustGen():
    """Generator for Rust round-trip test code with deterministic dummy values."""

    @staticmethod
    def _get_dummy_value(field, index=0):
        """Generate a Rust literal dummy value for a field's element type."""
        type_name = field.field_type
        type_values = {
            "uint8":  f'{(42 + index) % 256}u8',
            "int8":   f'{(42 + index) % 128}i8',
            "uint16": f'{1000 + index}u16',
            "int16":  f'{500 + index}i16',
            "uint32": f'{123456 + index}u32',
            "int32":  f'{123456 + index}i32',
            "uint64": f'{9876543210 + index}u64',
            "int64":  f'{9876543210 + index}i64',
            "float":  f'{3.14159 + index}f32',
            "double": f'{2.718281828 + index}f64',
            "bool":   "true" if index % 2 == 0 else "false",
        }
        if type_name in type_values:
            return type_values[type_name]
        if field.is_enum:
            # Default-construct the enum (always defined as Default).
            type_pkg = getattr(field, 'type_package', None) or field.package
            type_msg = getattr(field, 'type_message', None)
            if type_msg:
                return f'{type_msg}{type_name}::default()'
            return f'{_rust_struct_name(type_pkg, type_name)}::default()'
        # Nested struct: rely on Default so we don't recurse into possibly
        # large array fields.
        type_pkg = getattr(field, 'type_package', None) or field.package
        return f'{_rust_struct_name(type_pkg, type_name)}::default()'

    @staticmethod
    def _generate_field_init(field, prefix="msg", index=0):
        """Generate Rust code that assigns a dummy value to ``<prefix>.<field>``.

        Strings (fixed and bounded) are filled by copying ``b"test_<i>"`` into
        the underlying byte slice. Bounded arrays/strings also set the
        accompanying ``_count``/``_length`` field.
        """
        var_name = _escape_rust_field_name(field.name)
        type_name = _normalize_bytes_type(field.field_type)
        result = ""

        if field.is_array:
            if type_name == "string":
                if field.size_option is not None:
                    count = min(field.size_option, 3)
                    for i in range(count):
                        s = f'test_{i}'
                        result += f'    {{ let s = b"{s}"; let n = s.len().min({prefix}.{var_name}[{i}].len()); {prefix}.{var_name}[{i}][..n].copy_from_slice(&s[..n]); }}\n'
                elif field.max_size is not None:
                    count = min(field.max_size, 3)
                    result += f'    {prefix}.{var_name}_count = {count} as _;\n'
                    for i in range(count):
                        s = f'test_{i}'
                        result += f'    {{ let s = b"{s}"; let n = s.len().min({prefix}.{var_name}[{i}].len()); {prefix}.{var_name}[{i}][..n].copy_from_slice(&s[..n]); }}\n'
            else:
                if field.size_option is not None:
                    count = min(field.size_option, 3)
                    for i in range(count):
                        result += f'    {prefix}.{var_name}[{i}] = {TestRustGen._get_dummy_value(field, i)};\n'
                elif field.max_size is not None:
                    count = min(field.max_size, 3)
                    result += f'    {prefix}.{var_name}_count = {count} as _;\n'
                    for i in range(count):
                        result += f'    {prefix}.{var_name}[{i}] = {TestRustGen._get_dummy_value(field, i)};\n'
        elif type_name == "string":
            if field.size_option is not None:
                s = 'test_string'
                result += f'    {{ let s = b"{s}"; let n = s.len().min({prefix}.{var_name}.len()); {prefix}.{var_name}[..n].copy_from_slice(&s[..n]); }}\n'
            elif field.max_size is not None:
                s = 'test_string'
                result += f'    {{ let s = b"{s}"; let n = s.len().min({prefix}.{var_name}.len()); {prefix}.{var_name}_length = n as _; {prefix}.{var_name}[..n].copy_from_slice(&s[..n]); }}\n'
        else:
            result += f'    {prefix}.{var_name} = {TestRustGen._get_dummy_value(field, index)};\n'

        return result

    @staticmethod
    def generate(package):
        """Generate a self-contained Rust round-trip test binary for *package*.

        For every message in the package the generated ``main()`` populates a
        deterministic test instance, encodes it via the profile's BufferWriter,
        decodes it via AccumulatingReader, and compares the original and
        decoded payloads byte-for-byte (using ``pack_max_size``). Each message
        is exercised against all five frame profiles; combinations that are
        intentionally incompatible (msg_id > 255 on a profile without pkg_id,
        or payload exceeding the profile maximum) are reported as skipped.
        """
        crate_name = 'struct_frame_sdk'
        mod_name = package.name.replace('-', '_').replace(' ', '_')
        # Every message with an id is round-tripped, including messages with a ``oneof``:
        # the discriminator selects the first variant (its payload bytes stay at the
        # zeroed default, which is a valid value for every variant type).
        testable_messages = [(k, m) for k, m in package.sortedMessages().items()
                             if m.id is not None]

        # Collect cross-package modules referenced by any field type so we can
        # bring nested struct/enum types into scope for create_test_* helpers.
        referenced_packages = set()
        for _, m in testable_messages:
            for _, field in m.fields.items():
                type_pkg = getattr(field, 'type_package', None)
                if type_pkg and type_pkg != package.name and not field.is_default_type:
                    referenced_packages.add(type_pkg.replace('-', '_').replace(' ', '_'))

        yield '// Automatically generated round-trip test for struct-frame messages.\n'
        yield f'// Generated by struct-frame {version}.\n'
        yield '// DO NOT EDIT - regenerate using struct-frame.\n\n'
        yield '#![allow(unused_imports, dead_code, unused_mut, unused_variables, clippy::all)]\n\n'
        yield f'use {crate_name}::{{\n'
        yield '    AccumulatingReader, BufferWriter, ProfileConfig,\n'
        yield '    PROFILE_BULK_CONFIG, PROFILE_IPC_CONFIG, PROFILE_NETWORK_CONFIG,\n'
        yield '    PROFILE_SENSOR_CONFIG, PROFILE_STANDARD_CONFIG,\n'
        yield '    new_bulk_reader, new_bulk_writer, new_ipc_reader, new_ipc_writer,\n'
        yield '    new_network_reader, new_network_writer, new_sensor_reader, new_sensor_writer,\n'
        yield '    new_standard_reader, new_standard_writer,\n'
        yield '};\n'
        yield f'use {crate_name}::frame_base::{{MessageInfo, StructFrameMessage}};\n'
        yield f'use {crate_name}::{mod_name}::*;\n'
        yield f'use {crate_name}::{mod_name}::get_message_info;\n'
        for ref_mod in sorted(referenced_packages):
            yield f'use {crate_name}::{ref_mod}::*;\n'
        yield '\n'

        # create_test_<msg> functions
        for _, msg in testable_messages:
            struct_name = msg.name
            fn = camel_to_snake_case(msg.name)
            yield f'/// Build a deterministic test instance of `{struct_name}`.\n'
            yield f'fn create_test_{fn}() -> {struct_name} {{\n'
            yield f'    let mut msg = {struct_name}::default();\n'
            field_index = 0
            for _, field in msg.fields.items():
                code = TestRustGen._generate_field_init(field, "msg", field_index)
                if code:
                    yield code
                field_index += 1
            for oneof_name, oneof in getattr(msg, 'oneofs', {}).items():
                if oneof.auto_discriminator and oneof.variant_info:
                    yield f'    msg.{oneof_name}_discriminator = {oneof.variant_info[0][0]} as _;\n'
            yield '    msg\n'
            yield '}\n\n'

        # Profile descriptor table.
        yield 'struct ProfileEntry {\n'
        yield '    name: &\'static str,\n'
        yield '    has_pkg_id: bool,\n'
        yield '    max_payload: Option<u16>,\n'
        yield '    new_writer: fn(usize) -> BufferWriter,\n'
        yield '    new_reader: fn(usize) -> AccumulatingReader,\n'
        yield '    has_crc: bool,\n'
        yield '}\n\n'
        yield 'const PROFILES: &[ProfileEntry] = &[\n'
        yield '    ProfileEntry { name: "ProfileStandard", has_pkg_id: false, max_payload: Some(255),   new_writer: new_standard_writer, new_reader: new_standard_reader, has_crc: true  },\n'
        yield '    ProfileEntry { name: "ProfileSensor",   has_pkg_id: false, max_payload: None,        new_writer: new_sensor_writer,   new_reader: new_sensor_reader,   has_crc: false },\n'
        yield '    ProfileEntry { name: "ProfileIPC",      has_pkg_id: false, max_payload: None,        new_writer: new_ipc_writer,      new_reader: new_ipc_reader,      has_crc: false },\n'
        yield '    ProfileEntry { name: "ProfileBulk",     has_pkg_id: true,  max_payload: Some(65535), new_writer: new_bulk_writer,     new_reader: new_bulk_reader,     has_crc: true  },\n'
        yield '    ProfileEntry { name: "ProfileNetwork",  has_pkg_id: true,  max_payload: Some(65535), new_writer: new_network_writer,  new_reader: new_network_reader,  has_crc: true  },\n'
        yield '];\n\n'

        # Skip-reason logic: returns Some(reason) when this (message, profile) pair
        # cannot legitimately round-trip; counts as "passed" for the suite total.
        yield 'fn skip_reason<M: StructFrameMessage>(profile: &ProfileEntry) -> Option<&\'static str> {\n'
        yield '    if !profile.has_pkg_id && M::MSG_ID > 255 {\n'
        yield '        return Some("msg_id > 255 requires has_pkg_id profile");\n'
        yield '    }\n'
        yield '    if let Some(max) = profile.max_payload {\n'
        yield '        if M::MAX_SIZE > max as usize {\n'
        yield '            return Some("message exceeds profile max_payload");\n'
        yield '        }\n'
        yield '    }\n'
        yield '    if get_message_info(M::MSG_ID).is_none() {\n'
        yield '        return Some("msg_id not registered (cross-package mismatch)");\n'
        yield '    }\n'
        yield '    None\n'
        yield '}\n\n'

        yield 'fn verify_roundtrip<M: StructFrameMessage>(msg: &M, profile: &ProfileEntry) -> Result<(), String> {\n'
        yield '    let buf_size = std::cmp::max(2048, M::MAX_SIZE + 256);\n'
        yield '    let mut writer = (profile.new_writer)(buf_size);\n'
        yield '    let written = if profile.has_crc {\n'
        yield '        writer.write_crc(msg, 0)\n'
        yield '    } else {\n'
        yield '        writer.write_minimal(msg)\n'
        yield '    };\n'
        yield '    if written == 0 {\n'
        yield '        return Err("encode failed (writer returned 0)".to_string());\n'
        yield '    }\n'
        yield '    let encoded: Vec<u8> = writer.data().to_vec();\n'
        yield '    let mut reader = (profile.new_reader)(std::cmp::max(4096, buf_size * 2));\n'
        yield '    reader.add_data(&encoded);\n'
        yield '    let frame = match reader.next(&get_message_info) {\n'
        yield '        Some(f) if f.valid => f,\n'
        yield '        _ => return Err("parse failed".to_string()),\n'
        yield '    };\n'
        yield '    if frame.msg_id != M::MSG_ID {\n'
        yield '        return Err(format!("msg_id mismatch: expected {}, got {}", M::MSG_ID, frame.msg_id));\n'
        yield '    }\n'
        yield '    let decoded = match M::unpack_frame(&frame) {\n'
        yield '        Some(d) => d,\n'
        yield '        None => return Err("unpack returned None".to_string()),\n'
        yield '    };\n'
        yield '    let mut a = vec![0u8; M::MAX_SIZE];\n'
        yield '    let mut b = vec![0u8; M::MAX_SIZE];\n'
        yield '    let na = msg.pack_max_size(&mut a);\n'
        yield '    let nb = decoded.pack_max_size(&mut b);\n'
        yield '    if na != nb || a[..na] != b[..nb] {\n'
        yield '        return Err("decoded payload differs from original".to_string());\n'
        yield '    }\n'
        yield '    Ok(())\n'
        yield '}\n\n'

        yield f'const TEST_MESSAGE_COUNT: usize = {len(testable_messages)};\n\n'

        yield '// Runs all message tests for one profile. Skipped (profile-incompatible)\n'
        yield '// messages are tracked separately from passes (NOT counted as passes);\n'
        yield '// tested[i] is set true when message i round-trips under this profile.\n'
        yield '// Returns (passed, skipped).\n'
        yield 'fn run_profile(profile: &ProfileEntry, tested: &mut [bool], verbose: bool) -> (usize, usize) {\n'
        yield '    let mut passed: usize = 0;\n'
        yield '    let mut skipped: usize = 0;\n'
        for idx, (_, msg) in enumerate(testable_messages):
            struct_name = msg.name
            fn = camel_to_snake_case(msg.name)
            yield f'    {{\n'
            yield f'        let m = create_test_{fn}();\n'
            yield f'        if let Some(reason) = skip_reason::<{struct_name}>(profile) {{\n'
            yield f'            skipped += 1;\n'
            yield f'            if verbose {{ println!("[SKIP] {struct_name}: {{}}", reason); }}\n'
            yield f'        }} else {{\n'
            yield f'            match verify_roundtrip(&m, profile) {{\n'
            yield f'                Ok(()) => {{ passed += 1; tested[{idx}] = true; if verbose {{ println!("[PASS] {struct_name}"); }} }}\n'
            yield f'                Err(e)  => {{ if verbose {{ println!("[FAIL] {struct_name}: {{}}", e); }} }}\n'
            yield f'            }}\n'
            yield f'        }}\n'
            yield f'    }}\n'
        yield '    if verbose { println!("  -> {}/{} passed ({} skipped)", passed, TEST_MESSAGE_COUNT - skipped, skipped); }\n'
        yield '    (passed, skipped)\n'
        yield '}\n\n'

        yield 'fn main() {\n'
        yield '    let verbose = std::env::args().any(|a| a == "-v" || a == "--verbose");\n'
        yield f'    println!("Running round-trip tests for package \'{package.name}\' across 5 profiles...");\n'
        yield '    let mut all_ok = true;\n'
        yield '    let mut tested = vec![false; TEST_MESSAGE_COUNT];\n'
        yield '    for p in PROFILES {\n'
        yield '        if verbose { println!("\\n--- {} ---", p.name); }\n'
        yield '        let (passed, skipped) = run_profile(p, &mut tested, verbose);\n'
        yield '        let expected = TEST_MESSAGE_COUNT - skipped;\n'
        yield '        if passed != expected {\n'
        yield '            all_ok = false;\n'
        yield '            println!("[FAIL] {}: {}/{} passed ({} skipped)", p.name, passed, expected, skipped);\n'
        yield '        } else if verbose {\n'
        yield '            println!("[OK] {}: {}/{} passed ({} skipped)", p.name, passed, expected, skipped);\n'
        yield '        }\n'
        yield '    }\n'
        yield '    // Messages skipped under every profile are not exercised by this\n'
        yield '    // generated suite (e.g. cross-package messages the per-package registry\n'
        yield '    // cannot resolve). Reported loudly but non-fatally -- a profile that\n'
        yield '    // *attempts* a message and fails is already caught above.\n'
        yield '    let never: Vec<usize> = (0..TEST_MESSAGE_COUNT).filter(|&i| !tested[i]).collect();\n'
        yield '    if !never.is_empty() {\n'
        yield '        println!("[WARN] {} message(s) skipped under every profile, not exercised by this suite (indices {:?})", never.len(), never);\n'
        yield '    }\n'
        yield '    if all_ok {\n'
        yield f'        println!("[TEST PASSED] All round-trip tests for \'{package.name}\' succeeded.");\n'
        yield '        std::process::exit(0);\n'
        yield '    } else {\n'
        yield f'        println!("[TEST FAILED] Round-trip tests for \'{package.name}\' had failures.");\n'
        yield '        std::process::exit(1);\n'
        yield '    }\n'
        yield '}\n'
